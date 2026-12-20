"""Upload → inspect → submit → render → download, with the real worker agent and a fake Blender."""

import io
import json
import zipfile

import pytest

from blendstead_core.client import FarmAPIError, FarmClient
from blendstead_core.schemas import (
    JobCreate,
    JobStatus,
    ProbeResult,
    ProjectStatus,
    WorkerCapabilities,
)
from blendstead_worker.agent import WorkerAgent
from blendstead_worker.config import WorkerConfig
from conftest import TOKEN, capabilities, fake_blend


class StubBlender:
    def __init__(self, cmd):
        self.cmd, self.versions = cmd, []

    def ensure(self, version):
        self.versions.append(version)
        return self.cmd


@pytest.fixture
def client(http):
    return FarmClient("http://testserver", TOKEN, http=http)


@pytest.fixture
def make_agent(http, tmp_path, fake_blender_cmd):
    def make(name="box-1", engines=("CYCLES", "EEVEE", "WORKBENCH"), **caps):
        config = WorkerConfig(
            coordinator_url="http://testserver", token=TOKEN, name=name,
            state_dir=tmp_path / name, blender_dir=tmp_path / name / "blender",
        )
        agent = WorkerAgent(
            config,
            FarmClient("http://testserver", TOKEN, http=http),
            capabilities=lambda: WorkerCapabilities.model_validate(capabilities(**caps)),
            blender=StubBlender(fake_blender_cmd),
            claim_wait_s=0,
            prober=lambda cmd, v: (ProbeResult(blender_version=v, engines=list(engines)), True),
        )
        agent.register()
        return agent

    return make


def run_one(agent) -> bool:
    assignment = agent.client.claim(agent.worker_id, wait_s=0)
    if assignment is None:
        return False
    agent.run_task(assignment)
    return True


def drain_queue(agent, limit=50):
    n = 0
    while run_one(agent):
        n += 1
        assert n < limit
    return n


def upload_blend(client, tmp_path, name="shot.blend", data=None):
    path = tmp_path / name
    path.write_bytes(data or fake_blend())
    return client.upload_file(path)


def test_full_pipeline(client, make_agent, tmp_path):
    project = upload_blend(client, tmp_path)
    assert project.status is ProjectStatus.INSPECTING
    assert (project.blender_series, project.blender_version) == ("4.5", "4.5.9")

    agent = make_agent()
    assert run_one(agent)  # the inspect task
    project = client.get_project(project.id)
    assert project.status is ProjectStatus.READY
    assert (project.inspection.frame_start, project.inspection.frame_end) == (1, 7)

    job = client.submit_job(JobCreate(project_id=project.id, chunk_size=3))
    assert job.status is JobStatus.QUEUED
    assert [t.frames for t in client.list_tasks(job.id)] == [[1, 2, 3], [4, 5, 6], [7]]

    assert drain_queue(agent) == 3
    job = client.get_job(job.id)
    assert job.status is JobStatus.DONE
    assert (job.frames_done, job.frames_total, job.progress) == (7, 7, 1.0)
    assert agent.blender.versions == ["4.5.9"] * 4

    dest = client.download_job_zip(job.id, tmp_path / "result.zip")
    with zipfile.ZipFile(dest) as zf:
        assert sorted(zf.namelist()) == [f"frame_{i:04d}.png" for i in range(1, 8)]
        assert zf.read("frame_0007.png") == b"\x89PNG fake frame 7"
    assert not any((tmp_path / "box-1" / "tasks").iterdir())  # work folders cleaned up


def test_same_file_uploaded_twice_is_one_project(client, tmp_path):
    a = upload_blend(client, tmp_path, "a.blend")
    b = upload_blend(client, tmp_path, "b.blend")
    assert a.id == b.id


def test_zip_project_with_main_blend(client, make_agent, tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("shots/a.blend", fake_blend())
        zf.writestr("shots/b.blend", fake_blend(body=b"other"))
        zf.writestr("textures/wood.png", b"png")
    path = tmp_path / "proj.zip"
    path.write_bytes(buf.getvalue())
    with pytest.raises(FarmAPIError, match="choose main_blend"):
        client.upload_file(path)
    project = client.upload_file(path, main_blend="shots/b.blend")
    assert (project.kind, project.main_blend) == ("zip", "shots/b.blend")
    agent = make_agent()
    run_one(agent)
    assert client.get_project(project.id).status is ProjectStatus.READY
    extracted = tmp_path / "box-1" / "projects" / project.sha256 / "files"
    assert (extracted / "textures" / "wood.png").read_bytes() == b"png"


def test_not_a_blend_is_rejected(client, tmp_path):
    path = tmp_path / "notes.blend"
    path.write_bytes(b"hello world" * 10)
    with pytest.raises(FarmAPIError, match="not a usable"):
        client.upload_file(path)


def test_chunk_size_is_checked(http, auth):
    up = http.post("/api/uploads", json={"filename": "x.blend", "size": 100}, headers=auth).json()
    r = http.put(f"/api/uploads/{up['id']}/chunks/0", content=b"short", headers=auth)
    assert r.status_code == 422
    r = http.post(f"/api/uploads/{up['id']}/complete", json={}, headers=auth)
    assert r.status_code == 409


def test_sha_mismatch_discards_upload(http, auth):
    data = fake_blend()
    up = http.post(
        "/api/uploads", json={"filename": "x.blend", "size": len(data), "sha256": "0" * 64}, headers=auth
    ).json()
    http.put(f"/api/uploads/{up['id']}/chunks/0", content=data, headers=auth)
    r = http.post(f"/api/uploads/{up['id']}/complete", json={}, headers=auth)
    assert r.status_code == 422 and "SHA-256" in r.text


def test_unknown_blender_series_marks_project_invalid(client, tmp_path):
    project = upload_blend(client, tmp_path, data=fake_blend(b"302"))
    assert project.status is ProjectStatus.INVALID
    assert "Blender 3.2" in project.error


def test_submit_needs_inspected_project(client, tmp_path):
    project = upload_blend(client, tmp_path)
    with pytest.raises(FarmAPIError, match="inspecting"):
        client.submit_job(JobCreate(project_id=project.id))


def test_failed_frame_is_retried_then_job_fails(client, make_agent, tmp_path, monkeypatch):
    project = upload_blend(client, tmp_path)
    agent = make_agent()
    run_one(agent)
    job = client.submit_job(JobCreate(project_id=project.id, frame_start=1, frame_end=4,
                                      chunk_size=4, max_attempts=2))
    monkeypatch.setenv("FAKE_BLENDER_FAIL_FRAME", "3")
    run_one(agent)
    task = client.list_tasks(job.id)[0]
    assert (task.status.value, task.attempts) == ("queued", 1)
    assert "exited with code 1" in task.error
    assert "simulated crash" in client.get_task_log(task.id)
    # Frames 1-2 were uploaded before the crash; the retry renders only 3-4.
    assignment = client.claim(agent.worker_id, wait_s=0)
    assert assignment.skip_frames == [1, 2]
    agent.run_task(assignment)
    job = client.get_job(job.id)
    assert job.status is JobStatus.FAILED
    assert job.frames_done == 2
    assert job.error == "1 of 1 tasks failed"


def test_retry_after_failure_completes(client, make_agent, tmp_path, monkeypatch):
    project = upload_blend(client, tmp_path)
    agent = make_agent()
    run_one(agent)
    job = client.submit_job(JobCreate(project_id=project.id, frame_start=1, frame_end=4, chunk_size=4))
    monkeypatch.setenv("FAKE_BLENDER_FAIL_FRAME", "3")
    run_one(agent)
    monkeypatch.delenv("FAKE_BLENDER_FAIL_FRAME")
    run_one(agent)
    assert client.get_job(job.id).status is JobStatus.DONE


def ready_job(client, make_agent, tmp_path, **job):
    project = upload_blend(client, tmp_path)
    agent = make_agent()
    run_one(agent)
    return agent, client.submit_job(JobCreate(project_id=project.id, **job))


def test_lease_expiry_requeues_then_fails(client, make_agent, tmp_path, app, clock):
    agent, job = ready_job(client, make_agent, tmp_path, frame_start=1, frame_end=2, max_attempts=2)
    for attempt in (1, 2):
        assert client.claim(agent.worker_id, wait_s=0) is not None  # claimed, then the worker vanishes
        clock.advance(61)
        assert app.state.sweep_once() == 1
    task = client.list_tasks(job.id)[0]
    assert (task.status.value, task.attempts) == ("failed", 2)
    assert "lease expired" in task.error
    assert client.get_job(job.id).status is JobStatus.FAILED


def test_lease_expiry_does_not_block_worker_from_job(client, make_agent, tmp_path, app, clock):
    # A worker that goes quiet twice (sleep, network) may still take the job's work.
    agent, job = ready_job(client, make_agent, tmp_path, frame_start=1, frame_end=2, max_attempts=3)
    for _ in range(2):
        assert client.claim(agent.worker_id, wait_s=0) is not None
        clock.advance(61)
        assert app.state.sweep_once() == 1
    a = client.claim(agent.worker_id, wait_s=0)
    assert a is not None and a.task.attempts == 3
    agent.run_task(a)
    assert client.get_job(job.id).status is JobStatus.DONE


def test_heartbeat_renews_lease_and_cancels_stale_task(http, auth, client, make_agent, tmp_path, app, clock):
    agent, job = ready_job(client, make_agent, tmp_path, frame_start=1, frame_end=1)
    a = client.claim(agent.worker_id, wait_s=0)
    for _ in range(3):
        clock.advance(40)
        hb = http.post(f"/api/workers/{agent.worker_id}/heartbeat",
                       json={"status": "busy", "task_id": a.task.id, "progress": 0.5}, headers=auth).json()
        assert hb["commands"] == []
        assert app.state.sweep_once() == 0
    assert client.list_tasks(job.id)[0].progress == 0.5
    # Another worker's heartbeat for a task it does not own gets "cancel".
    other = make_agent("box-2")
    hb = http.post(f"/api/workers/{other.worker_id}/heartbeat",
                   json={"status": "busy", "task_id": a.task.id}, headers=auth).json()
    assert hb["commands"] == ["cancel"]


def test_only_owner_can_report(client, make_agent, tmp_path):
    agent, job = ready_job(client, make_agent, tmp_path, frame_start=1, frame_end=1)
    a = client.claim(agent.worker_id, wait_s=0)
    other = make_agent("box-2")
    from blendstead_core.schemas import TaskFail

    with pytest.raises(FarmAPIError) as exc:
        client.fail_task(a.task.id, TaskFail(worker_id=other.worker_id, error="nope"))
    assert exc.value.status_code == 409


def test_restart_requeues_running_task(client, make_agent, tmp_path):
    agent, job = ready_job(client, make_agent, tmp_path, frame_start=1, frame_end=1)
    client.claim(agent.worker_id, wait_s=0)
    agent.register()  # the worker process restarted
    task = client.list_tasks(job.id)[0]
    assert task.status.value == "queued"
    assert "restarted" in task.error


def test_worker_without_matching_build_gets_nothing(client, make_agent, tmp_path):
    agent, job = ready_job(client, make_agent, tmp_path, frame_start=1, frame_end=1)
    intel_mac = make_agent("mac", os="macos", arch="x64")  # no 4.5.9 macos-x64 build listed
    assert client.claim(intel_mac.worker_id, wait_s=0) is None
    assert client.claim(agent.worker_id, wait_s=0) is not None


def test_drained_worker_gets_nothing(client, make_agent, tmp_path):
    from blendstead_core.schemas import WorkerUpdate

    agent, job = ready_job(client, make_agent, tmp_path, frame_start=1, frame_end=1)
    client.update_worker(agent.worker_id, WorkerUpdate(draining=True))
    assert client.claim(agent.worker_id, wait_s=0) is None


def test_inspect_tasks_go_before_render_tasks(client, make_agent, tmp_path):
    agent, job = ready_job(client, make_agent, tmp_path, frame_start=1, frame_end=3, chunk_size=1)
    second = upload_blend(client, tmp_path, "second.blend", fake_blend(body=b"2"))
    a = client.claim(agent.worker_id, wait_s=0)
    assert a.task.kind.value == "inspect" and a.project.id == second.id


def test_job_settings_reach_blender(client, make_agent, tmp_path):
    agent, job = ready_job(client, make_agent, tmp_path, frame_start=1, frame_end=1,
                           output_format="OPEN_EXR", samples=8, engine="CYCLES")
    a = client.claim(agent.worker_id, wait_s=0)
    assert a.settings.output_format == "OPEN_EXR" and a.settings.samples == 8
    agent.run_task(a)
    assert [o.filename for o in client.list_outputs(job.id)] == ["frame_0001.exr"]


def test_blender_resolve_endpoint(http, auth):
    r = http.get("/api/blender/resolve", params={"version": "4.5", "os": "windows", "arch": "x64"},
                 headers=auth)
    assert r.status_code == 200, r.text
    assert json.loads(r.text)["version"] == "4.5.9"
    r = http.get("/api/blender/resolve", params={"version": "4.5", "os": "macos", "arch": "x64"},
                 headers=auth)
    assert r.status_code == 404
