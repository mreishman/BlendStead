"""Several scenes per job, image format options, and copying finished frames to a folder (NAS)."""

import io
import zipfile

import pytest

from blendstead_core.client import FarmAPIError, FarmClient
from blendstead_core.schemas import ImageOptions, JobCreate, ProbeResult, WorkerCapabilities
from blendstead_worker.agent import WorkerAgent
from blendstead_worker.config import WorkerConfig
from conftest import TOKEN, capabilities, fake_blend

AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(http):
    return FarmClient("http://testserver", TOKEN, http=http)


@pytest.fixture
def agent(http, tmp_path, fake_blender_cmd):
    class StubBlender:
        def ensure(self, version):
            return fake_blender_cmd

        def installed(self, version):
            return fake_blender_cmd

    config = WorkerConfig(coordinator_url="http://testserver", token=TOKEN, name="w",
                          state_dir=tmp_path / "w", blender_dir=tmp_path / "w" / "blender")
    a = WorkerAgent(config, FarmClient("http://testserver", TOKEN, http=http),
                    capabilities=lambda: WorkerCapabilities.model_validate(capabilities()),
                    blender=StubBlender(), claim_wait_s=0,
                    prober=lambda cmd, v: (ProbeResult(blender_version=v, engines=["CYCLES", "EEVEE"]), True))
    a.register()
    return a


def run_all(client, agent):
    while (task := client.claim(agent.worker_id, wait_s=0)) is not None:
        agent.run_task(task)


@pytest.fixture
def project(client, agent, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_BLENDER_SCENES", "Day:1-4,Night:10-12,Empty:1-2:nocam")
    path = tmp_path / "multi.blend"
    path.write_bytes(fake_blend(body=b"multi"))
    p = client.upload_file(path)
    run_all(client, agent)
    return client.get_project(p.id)


# --------------------------------------------------------------------------- scenes


def test_inspection_lists_every_scene(project):
    insp = project.inspection
    assert insp.scenes == ["Day", "Night", "Empty"]
    assert [(d.name, d.frame_start, d.frame_end, d.camera) for d in insp.scene_details] == [
        ("Day", 1, 4, "Camera"), ("Night", 10, 12, "Camera"), ("Empty", 1, 2, None)]


def test_two_scenes_render_into_their_own_folders(client, agent, project, http):
    job = client.submit_job(JobCreate(project_id=project.id, scenes=["Day", "Night"], chunk_size=2, make_video=True))
    assert job.name == "multi.blend, 2 scenes" and job.frames_total == 4 + 3
    assert [(s.name, s.folder, s.frame_start, s.frame_end) for s in job.scenes] == [
        ("Day", "Day", 1, 4), ("Night", "Night", 10, 12)]
    run_all(client, agent)
    job = client.get_job(job.id)
    assert job.status.value == "done" and job.frames_done == 7
    assert [(s.name, s.frames_done) for s in job.scenes] == [("Day", 4), ("Night", 3)]
    assert len(job.video_output_ids) == 2

    outputs = client.list_outputs(job.id)
    frames = sorted(o.path for o in outputs if o.kind == "frame")
    assert frames == ["Day/frame_0001.png", "Day/frame_0002.png", "Day/frame_0003.png", "Day/frame_0004.png",
                      "Night/frame_0010.png", "Night/frame_0011.png", "Night/frame_0012.png"]
    # Each scene was really rendered as itself (the fake writes the scene name into the frame).
    night = next(o for o in outputs if o.path == "Night/frame_0011.png")
    body = http.get(f"/api/jobs/{job.id}/outputs/{night.id}", headers=AUTH).content
    assert body.endswith(b"of Night")
    videos = sorted(o.path for o in outputs if o.kind == "video")
    assert [v.split("/")[0] for v in videos] == ["Day", "Night"]

    zipped = zipfile.ZipFile(io.BytesIO(http.get(f"/api/jobs/{job.id}/download.zip", headers=AUTH).content))
    assert sorted(zipped.namelist()) == frames


def test_all_scenes_needs_cameras_and_one_scene_keeps_flat_names(client, agent, project):
    with pytest.raises(FarmAPIError, match="'Empty' has no camera"):
        client.submit_job(JobCreate(project_id=project.id, all_scenes=True))
    with pytest.raises(FarmAPIError, match="no scene named 'Dusk'"):
        client.submit_job(JobCreate(project_id=project.id, scenes=["Dusk"]))
    with pytest.raises(FarmAPIError, match="one scene"):
        client.submit_job(JobCreate(project_id=project.id, scenes=["Day", "Night"], tiles="2x2"))

    job = client.submit_job(JobCreate(project_id=project.id, scenes=["Night"], frame_start=11, frame_end=12))
    run_all(client, agent)
    outs = client.list_outputs(job.id)
    assert sorted(o.path for o in outs) == ["frame_0011.png", "frame_0012.png"]  # no folder for one scene
    assert all(o.scene == "Night" for o in outs)
    assert client.get_job(job.id).scenes[0].frames_done == 2


@pytest.mark.parametrize("worker_os", ["any", "windows"])
def test_adaptive_rechunk_keeps_scenes_apart(client, agent, project, clock, monkeypatch, worker_os):
    job = client.submit_job(JobCreate(project_id=project.id, scenes=["Day", "Night"], worker_os=worker_os))
    assert job.adaptive_chunks
    task = client.claim(agent.worker_id, wait_s=0)
    clock.advance(1)  # frames look fast: chunks grow, but never mix scenes
    agent.run_task(task)
    while (task := client.claim(agent.worker_id, wait_s=0)) is not None:
        assert task.settings.worker_os == worker_os
        agent.run_task(task)
    job = client.get_job(job.id)
    assert job.status.value == "done" and [s.frames_done for s in job.scenes] == [4, 3]
    for t in client.list_tasks(job.id):
        assert len(set(f >= 10 for f in t.frames)) == 1


# --------------------------------------------------------------------------- formats


def test_format_options_reach_the_worker_and_are_checked(client, agent, project):
    job = client.submit_job(JobCreate(project_id=project.id, scenes=["Day"], output_format="TIFF",
                                      image=ImageOptions(color_depth="16", color_mode="RGBA")))
    assert job.settings.output_format == "TIFF" and job.settings.image.color_depth == "16"
    run_all(client, agent)
    assert {o.filename.rsplit(".", 1)[1] for o in client.list_outputs(job.id)} == {"tif"}

    with pytest.raises(FarmAPIError, match="JPEG takes colour depth 8"):
        client.submit_job(JobCreate(project_id=project.id, output_format="JPEG", image=ImageOptions(color_depth="16")))
    with pytest.raises(FarmAPIError, match="EXR codec applies to OpenEXR only"):
        client.submit_job(JobCreate(project_id=project.id, image=ImageOptions(exr_codec="DWAA")))
    with pytest.raises(FarmAPIError, match="video needs PNG, JPEG, TIFF or WebP"):
        client.submit_job(JobCreate(project_id=project.id, output_format="OPEN_EXR", make_video=True))
    assert JobCreate(project_id="x").output_format == "PNG"  # the default
    # "Scene's format" is accepted (the scene saves PNG here, so a video is fine too).
    client.submit_job(JobCreate(project_id=project.id, scenes=["Day"], output_format="SCENE", make_video=True))


# --------------------------------------------------------------------------- copy to a folder


def test_copy_frames_to_folder(app, client, agent, project, http, tmp_path):
    nas = tmp_path / "nas"
    with pytest.raises(FarmAPIError, match="set a copy folder"):
        client.submit_job(JobCreate(project_id=project.id, copy_frames=True))
    r = http.put("/api/storage/copy", json={"folder": "relative/path"}, headers=AUTH)
    assert r.status_code == 422 and "full path" in r.json()["detail"]
    assert http.put("/api/storage/copy", json={"folder": str(nas), "by_default": True}, headers=AUTH).json() == {
        "folder": str(nas), "by_default": True}

    job = client.submit_job(JobCreate(project_id=project.id, scenes=["Day", "Night"], name="Shot 12",
                                      copy_subfolder="client/../shot 12"))
    assert job.copy_dir == str(nas / "client" / "shot 12")  # ".." dropped
    run_all(client, agent)
    app.state.copier.wait()
    copied = sorted(p.relative_to(nas).as_posix() for p in nas.rglob("*") if p.is_file())
    assert copied == [f"client/shot 12/Day/frame_000{i}.png" for i in range(1, 5)] + [
        f"client/shot 12/Night/frame_00{i}.png" for i in (10, 11, 12)]
    assert client.get_job(job.id).files_copied == 7

    # Opting out, then copying afterwards with "copy-again".
    job2 = client.submit_job(JobCreate(project_id=project.id, scenes=["Night"], copy_frames=False, name="later"))
    assert job2.copy_dir is None
    run_all(client, agent)
    after = http.post(f"/api/jobs/{job2.id}/copy-again", headers=AUTH).json()
    app.state.copier.wait()
    assert after["copy_dir"].startswith(str(nas / "later ("))
    assert client.get_job(job2.id).files_copied == 3


def test_copy_failure_is_reported(app, client, agent, project, http, tmp_path):
    nas = tmp_path / "nas2"
    http.put("/api/storage/copy", json={"folder": str(nas), "by_default": True}, headers=AUTH)
    job = client.submit_job(JobCreate(project_id=project.id, scenes=["Night"], name="blocked"))
    (nas / f"blocked ({job.id[:6]})").write_text("a file where the folder should be")
    run_all(client, agent)
    app.state.copier.wait()
    info = client.get_job(job.id)
    assert info.files_copied == 0 and info.copy_error.startswith("could not copy frame_00")
