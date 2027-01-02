"""Tiled stills, adaptive chunks, pre-fetch, affinity and the LAN Blender cache."""

import hashlib
import io
import zipfile

import httpx
import pytest
from PIL import Image

from blendstead_coordinator.app import create_app
from blendstead_coordinator.blender_cache import BlenderCache
from blendstead_coordinator.tiles import render_size, split
from blendstead_core.client import FarmAPIError, FarmClient
from blendstead_core.schemas import (
    BlenderBuild,
    JobCreate,
    JobStatus,
    ProbeResult,
    TaskComplete,
    WorkerCapabilities,
)
from blendstead_worker.agent import WorkerAgent
from blendstead_worker.config import WorkerConfig
from conftest import PRIMARY, TOKEN, FakeWeb, capabilities, fake_blend


# --------------------------------------------------------------------------- tiles unit
@pytest.mark.parametrize(("w", "h", "rows", "cols"), [(101, 77, 4, 4), (1920, 1080, 3, 5), (7, 5, 5, 7)])
def test_split_covers_every_pixel_once(w, h, rows, cols):
    tiles = split(w, h, rows, cols, margin=16)
    seen = set()
    for t in tiles:
        x0, y0, x1, y1 = t.rect
        assert x1 > x0 and y1 > y0
        for x in range(x0, x1):
            for y in range(y0, y1):
                assert (x, y) not in seen
                seen.add((x, y))
        rx0, ry0, rx1, ry1 = t.render_rect
        assert rx0 <= x0 and ry0 <= y0 and rx1 >= x1 and ry1 >= y1
        assert rx0 >= 0 and ry0 >= 0 and rx1 <= w and ry1 <= h
    assert len(seen) == w * h


def test_split_margin_and_size():
    t = split(100, 100, 2, 2, margin=10)[0]
    assert t.rect == (0, 0, 50, 50) and t.render_rect == (0, 0, 60, 60)
    assert render_size(1920, 1080, 50) == (960, 540)
    assert render_size(101, 77, 33) == (33, 25)
    with pytest.raises(ValueError):
        split(3, 3, 4, 4, 0)


# --------------------------------------------------------------------------- fixtures
@pytest.fixture
def client(http):
    return FarmClient("http://testserver", TOKEN, http=http)


@pytest.fixture
def make_agent(http, tmp_path, fake_blender_cmd):
    class StubBlender:
        def ensure(self, version):
            return fake_blender_cmd

        def installed(self, version):
            return fake_blender_cmd

    def make(name="box-1", **caps):
        config = WorkerConfig(
            coordinator_url="http://testserver", token=TOKEN, name=name,
            state_dir=tmp_path / name, blender_dir=tmp_path / name / "blender",
        )
        agent = WorkerAgent(
            config, FarmClient("http://testserver", TOKEN, http=http),
            capabilities=lambda: WorkerCapabilities.model_validate(capabilities(**caps)),
            blender=StubBlender(), claim_wait_s=0,
            prober=lambda cmd, v: (ProbeResult(blender_version=v, engines=["CYCLES", "EEVEE", "WORKBENCH"]), True),
        )
        agent.register()
        return agent

    return make


def run_all(client, agent, limit=100):
    n = 0
    while (a := client.claim(agent.worker_id, wait_s=0)) is not None:
        agent.run_task(a)
        n += 1
        assert n < limit
    return n


def ready_project(client, make_agent, tmp_path, monkeypatch, res="101x77", frames="1-7", name="shot.blend", body=b""):
    monkeypatch.setenv("FAKE_BLENDER_RES", res)
    monkeypatch.setenv("FAKE_BLENDER_FRAMES", frames)
    path = tmp_path / name
    path.write_bytes(fake_blend(body=body))
    project = client.upload_file(path)
    agent = make_agent("inspector")
    agent.run_task(client.claim(agent.worker_id, wait_s=0))
    return client.get_project(project.id)


# --------------------------------------------------------------------------- tiled stills
@pytest.mark.parametrize("worker_os", ["any", "windows"])
def test_tiled_still_end_to_end(client, make_agent, tmp_path, monkeypatch, worker_os):
    project = ready_project(client, make_agent, tmp_path, monkeypatch)
    job = client.submit_job(JobCreate(project_id=project.id, tiles="3x4", tile_margin_px=8, worker_os=worker_os))
    assert (job.mode, job.tile_rows, job.tile_cols, job.frames_total) == ("tiled", 3, 4, 1)
    tasks = client.list_tasks(job.id)
    assert [t.kind.value for t in tasks] == ["render"] * 12 + ["merge"]

    a, b = make_agent("a"), make_agent("b")
    wrong = make_agent("wrong-os", os="linux") if worker_os != "any" else None
    if wrong:
        assert client.claim(wrong.worker_id, wait_s=0) is None
    # The merge task is not handed out while tiles are unfinished.
    claimed = [client.claim(a.worker_id, wait_s=0) for _ in range(12)]
    assert all(c.task.kind.value == "render" and c.payload.tile for c in claimed)
    assert client.claim(b.worker_id, wait_s=0) is None
    for c in claimed:
        a.run_task(c)
    info = client.get_job(job.id)
    assert info.tiles_done == 12 and info.frames_done == 0 and info.status is JobStatus.RUNNING

    if wrong:
        assert client.claim(wrong.worker_id, wait_s=0) is None
    merge = client.claim(b.worker_id, wait_s=0)
    assert merge.settings.worker_os == worker_os
    assert merge.task.kind.value == "merge" and len(merge.payload.tiles) == 12
    b.run_task(merge)
    info = client.get_job(job.id)
    assert info.status is JobStatus.DONE and info.frames_done == 1 and info.progress == 1.0

    # Only the stitched frame is in the download, and every pixel is where it belongs.
    with zipfile.ZipFile(client.download_job_zip(job.id, tmp_path / "out.zip")) as zf:
        assert zf.namelist() == ["frame_0001.png"]
        img = Image.open(io.BytesIO(zf.read("frame_0001.png"))).convert("RGB")
    assert img.size == (101, 77)
    bad = [(x, y) for y in range(77) for x in range(101)
           if img.getpixel((x, y)) != (x % 256, y % 256, 77)]
    assert bad == []
    kinds = sorted({o.kind for o in client.list_outputs(job.id)})
    assert kinds == ["frame", "tile"]


def test_tiles_need_cycles(client, make_agent, tmp_path, monkeypatch):
    project = ready_project(client, make_agent, tmp_path, monkeypatch)
    with pytest.raises(FarmAPIError) as exc:
        client.submit_job(JobCreate(project_id=project.id, tiles="2x2", engine="EEVEE"))
    assert "tiles need Cycles" in str(exc.value)


def test_tiles_respect_resolution_override(client, make_agent, tmp_path, monkeypatch):
    project = ready_project(client, make_agent, tmp_path, monkeypatch, res="200x100")
    job = client.submit_job(JobCreate(project_id=project.id, tiles="2x2", resolution_pct=50, frame=3))
    first = client.claim(make_agent().worker_id, wait_s=0)
    assert first.payload.tile.width == 100 and first.payload.tile.height == 50
    assert first.task.frames == [3] and job.frame_start == 3


# --------------------------------------------------------------------------- adaptive chunks
def finish_by_hand(client, agent, assignment, clock, seconds, tmp_path):
    for f in assignment.task.frames:
        p = tmp_path / f"frame_{f:04d}.png"
        p.write_bytes(b"x")
        client.upload_output(assignment.task.id, agent.worker_id, p)
    clock.advance(seconds)
    client.complete_task(assignment.task.id, TaskComplete(worker_id=agent.worker_id))


def test_adaptive_chunks_grow_for_fast_frames(client, make_agent, tmp_path, monkeypatch, clock):
    project = ready_project(client, make_agent, tmp_path, monkeypatch, frames="1-100")
    job = client.submit_job(JobCreate(project_id=project.id))  # no chunk size: adaptive
    assert job.adaptive_chunks and job.chunk_size == 5 and len(client.list_tasks(job.id)) == 20
    agent = make_agent()
    finish_by_hand(client, agent, client.claim(agent.worker_id, wait_s=0), clock, 10, tmp_path)  # 2 s/frame
    job = client.get_job(job.id)
    assert job.chunk_size == 150  # 300 s target / 2 s per frame
    queued = [t for t in client.list_tasks(job.id) if t.status.value == "queued"]
    assert [t.frames for t in queued] == [list(range(6, 101))]


def test_adaptive_chunks_shrink_for_slow_frames(client, make_agent, tmp_path, monkeypatch, clock):
    project = ready_project(client, make_agent, tmp_path, monkeypatch, frames="1-30")
    job = client.submit_job(JobCreate(project_id=project.id))
    agent = make_agent()
    finish_by_hand(client, agent, client.claim(agent.worker_id, wait_s=0), clock, 5 * 150, tmp_path)
    job = client.get_job(job.id)
    assert job.chunk_size == 2
    queued = [t.frames for t in client.list_tasks(job.id) if t.status.value == "queued"]
    assert queued[0] == [6, 7] and sum(len(q) for q in queued) == 25


def test_fixed_chunk_size_is_left_alone(client, make_agent, tmp_path, monkeypatch, clock):
    project = ready_project(client, make_agent, tmp_path, monkeypatch, frames="1-20")
    job = client.submit_job(JobCreate(project_id=project.id, chunk_size=5))
    assert not job.adaptive_chunks
    agent = make_agent()
    finish_by_hand(client, agent, client.claim(agent.worker_id, wait_s=0), clock, 5, tmp_path)
    assert client.get_job(job.id).chunk_size == 5


# --------------------------------------------------------------------------- prefetch, affinity
def test_heartbeat_asks_for_needed_blender(http, auth, client, make_agent, tmp_path, monkeypatch):
    project = ready_project(client, make_agent, tmp_path, monkeypatch)
    client.submit_job(JobCreate(project_id=project.id))
    fresh = make_agent("fresh")
    hb = http.post(f"/api/workers/{fresh.worker_id}/heartbeat", json={"blender_versions": []}, headers=auth).json()
    assert hb["prefetch"] == ["4.5.9"]
    hb = http.post(f"/api/workers/{fresh.worker_id}/heartbeat", json={"blender_versions": ["4.5.9"]}, headers=auth).json()
    assert hb["prefetch"] == []
    mac = make_agent("mac", os="macos", arch="x64")  # no 4.5.9 build for Intel Macs
    assert http.post(f"/api/workers/{mac.worker_id}/heartbeat", json={}, headers=auth).json()["prefetch"] == []


def test_manual_prefetch(http, auth, client, make_agent):
    assert client.prefetch_blender("4.5") == "4.5.9"
    agent = make_agent()
    hb = http.post(f"/api/workers/{agent.worker_id}/heartbeat", json={"blender_versions": []}, headers=auth).json()
    assert hb["prefetch"] == ["4.5.9"]


def test_affinity_prefers_cached_project(http, auth, client, make_agent, tmp_path, monkeypatch):
    old = ready_project(client, make_agent, tmp_path, monkeypatch, name="old.blend", body=b"old")
    new = ready_project(client, make_agent, tmp_path, monkeypatch, name="new.blend", body=b"new")
    client.submit_job(JobCreate(project_id=old.id, frame_start=1, frame_end=1))
    client.submit_job(JobCreate(project_id=new.id, frame_start=1, frame_end=1))
    worker = make_agent("has-new")
    http.post(f"/api/workers/{worker.worker_id}/heartbeat", json={"projects": [new.sha256]}, headers=auth)
    assert client.claim(worker.worker_id, wait_s=0).project.id == new.id
    other = make_agent("has-nothing")
    assert client.claim(other.worker_id, wait_s=0).project.id == old.id  # oldest first otherwise


def test_worker_reports_cached_projects(client, make_agent, tmp_path, monkeypatch):
    project = ready_project(client, make_agent, tmp_path, monkeypatch)
    inspector = client.list_workers()[0]
    assert inspector.capabilities.projects == []
    agent = make_agent("inspector")  # same state dir as the inspector
    agent.heartbeat()
    assert project.sha256 in client.get_worker(agent.worker_id).capabilities.projects


# --------------------------------------------------------------------------- LAN cache
BUILD_BYTES = b"pretend this is blender" * 1000
BUILD = BlenderBuild(
    version="4.5.9", os="windows", arch="x64", filename="blender-4.5.9-windows-x64.zip",
    sha256=hashlib.sha256(BUILD_BYTES).hexdigest(), size=len(BUILD_BYTES),
    urls=[PRIMARY + "Blender4.5/blender-4.5.9-windows-x64.zip"],
)


def mirror_http():
    return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=BUILD_BYTES)))


def test_blender_cache_fills_and_serves(tmp_path, settings, clock):
    import time

    from fastapi.testclient import TestClient

    settings.blender_cache = True
    app = create_app(settings, clock=clock, fetch=FakeWeb([PRIMARY]), blender_sources=[PRIMARY],
                     cache_http=mirror_http)
    cache: BlenderCache = app.state.blender_cache
    assert cache.urls_for(BUILD) == BUILD.urls  # not cached yet: starts filling
    for _ in range(100):
        if cache.ready(BUILD):
            break
        time.sleep(0.02)
    assert cache.urls_for(BUILD)[0] == "/api/blender/cache/blender-4.5.9-windows-x64.zip"
    with TestClient(app) as http:
        client = FarmClient("http://testserver", TOKEN, http=http)
        dest = client.download(cache.urls_for(BUILD)[0], tmp_path / "got.zip", sha256=BUILD.sha256)
        assert dest.read_bytes() == BUILD_BYTES
        assert http.get("/api/blender/cache/../../token.txt", headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 404
        assert http.get(cache.urls_for(BUILD)[0]).status_code == 401  # token still required


def test_blender_cache_rejects_bad_checksum(tmp_path):
    bad = BUILD.model_copy(update={"sha256": "0" * 64})
    cache = BlenderCache(tmp_path, http_factory=mirror_http)
    cache._fill(bad)
    assert not cache.ready(bad)
    assert not (tmp_path / bad.filename).exists()


# --------------------------------------------------------------------------- outages
def test_upload_and_report_survive_a_coordinator_outage(client, make_agent, tmp_path, monkeypatch):
    project = ready_project(client, make_agent, tmp_path, monkeypatch)
    job = client.submit_job(JobCreate(project_id=project.id, frame_start=1, frame_end=2, chunk_size=2))
    agent = make_agent()
    sleeps = []
    agent._sleep = sleeps.append
    calls = {"upload": 0, "complete": 0}
    real_upload, real_complete = agent.client.upload_output, agent.client.complete_task

    def flaky_upload(*args, **kwargs):
        calls["upload"] += 1
        if calls["upload"] <= 2:  # the coordinator is restarting
            raise httpx.ConnectError("refused")
        return real_upload(*args, **kwargs)

    def flaky_complete(*args, **kwargs):
        calls["complete"] += 1
        if calls["complete"] == 1:
            raise FarmAPIError(503, "starting up")
        return real_complete(*args, **kwargs)

    monkeypatch.setattr(agent.client, "upload_output", flaky_upload)
    monkeypatch.setattr(agent.client, "complete_task", flaky_complete)
    agent.run_task(client.claim(agent.worker_id, wait_s=0))
    assert client.get_job(job.id).status is JobStatus.DONE
    assert sleeps == [1.0, 2.0, 1.0]  # two upload retries, one report retry


def test_client_errors_are_not_retried(client, make_agent, tmp_path, monkeypatch):
    agent = make_agent()
    agent._sleep = lambda s: pytest.fail("should not retry a 409")
    with pytest.raises(FarmAPIError):
        agent._retry("x", lambda: (_ for _ in ()).throw(FarmAPIError(409, "not yours")))
