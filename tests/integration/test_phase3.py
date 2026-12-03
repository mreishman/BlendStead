"""Job control, worker blocking, engine routing, probe reporting, events, dashboard."""

import asyncio
import json

import pytest
from sqlmodel import Session

from blendstead_coordinator.db import make_engine
from blendstead_coordinator.events import EventBus, attach
from blendstead_coordinator.models import Worker
from blendstead_coordinator.web.routes import FrameCell, strip
from blendstead_core.client import FarmAPIError, FarmClient
from blendstead_core.schemas import (
    JobCreate,
    JobStatus,
    ProbeResult,
    TaskComplete,
    TaskFail,
    WorkerCapabilities,
)
from blendstead_worker.agent import WorkerAgent
from blendstead_worker.config import WorkerConfig
from conftest import TOKEN, capabilities, fake_blend


@pytest.fixture
def client(http):
    return FarmClient("http://testserver", TOKEN, http=http)


@pytest.fixture
def make_agent(http, tmp_path, fake_blender_cmd):
    class StubBlender:
        def ensure(self, version):
            return fake_blender_cmd

    def make(name="box-1", engines=("CYCLES", "EEVEE", "WORKBENCH"), probed=False, **caps):
        config = WorkerConfig(
            coordinator_url="http://testserver", token=TOKEN, name=name,
            state_dir=tmp_path / name, blender_dir=tmp_path / name / "blender",
        )
        c = capabilities(**caps)
        if probed:
            c.update(engines=list(engines), probed=True)
        agent = WorkerAgent(
            config, FarmClient("http://testserver", TOKEN, http=http),
            capabilities=lambda: WorkerCapabilities.model_validate(c),
            blender=StubBlender(), claim_wait_s=0,
            prober=lambda cmd, v: (ProbeResult(blender_version=v, engines=list(engines)), True),
        )
        agent.register()
        return agent

    return make


def inspected_project(client, make_agent, tmp_path, engine="CYCLES"):
    path = tmp_path / "shot.blend"
    path.write_bytes(fake_blend())
    project = client.upload_file(path)
    a = client.claim(make_agent("inspector").worker_id, wait_s=0)
    client.complete_task(a.task.id, TaskComplete(worker_id=a.task.worker_id, inspection={
        "blender_version": "4.5.9", "scene": "Scene", "engine": engine, "frame_start": 1,
        "frame_end": 6, "fps": 24, "resolution_x": 64, "resolution_y": 36,
        "resolution_percentage": 100, "output_format": "PNG"}))
    return project


# --------------------------------------------------------------------------- job control
def test_pause_and_resume(client, make_agent, tmp_path):
    project = inspected_project(client, make_agent, tmp_path)
    job = client.submit_job(JobCreate(project_id=project.id, chunk_size=2))
    agent = make_agent()
    running = client.claim(agent.worker_id, wait_s=0)
    job = client._request("POST", f"/api/jobs/{job.id}/pause")
    assert job["status"] == "paused"
    assert client.claim(agent.worker_id, wait_s=0) is None  # nothing new starts
    agent.run_task(running)  # the running chunk still finishes
    assert client.get_job(job["id"]).status is JobStatus.PAUSED
    client._request("POST", f"/api/jobs/{job['id']}/resume")
    assert client.claim(agent.worker_id, wait_s=0) is not None
    assert client.get_job(job["id"]).status is JobStatus.RUNNING


def test_cancel_stops_running_and_queued(http, auth, client, make_agent, tmp_path):
    project = inspected_project(client, make_agent, tmp_path)
    job = client.submit_job(JobCreate(project_id=project.id, chunk_size=2))
    agent = make_agent()
    a = client.claim(agent.worker_id, wait_s=0)
    client._request("POST", f"/api/jobs/{job.id}/cancel")
    statuses = [t.status.value for t in client.list_tasks(job.id)]
    assert statuses == ["cancelled"] * 3
    hb = http.post(f"/api/workers/{agent.worker_id}/heartbeat",
                   json={"status": "busy", "task_id": a.task.id}, headers=auth).json()
    assert hb["commands"] == ["cancel"]
    with pytest.raises(FarmAPIError) as exc:
        client.complete_task(a.task.id, TaskComplete(worker_id=agent.worker_id))
    assert exc.value.status_code == 409
    assert client.get_job(job.id).status is JobStatus.CANCELLED
    assert client.claim(agent.worker_id, wait_s=0) is None


def test_retry_failed_requeues_with_fresh_attempts(client, make_agent, tmp_path):
    project = inspected_project(client, make_agent, tmp_path)
    job = client.submit_job(JobCreate(project_id=project.id, frame_start=1, frame_end=1, max_attempts=1))
    agent = make_agent()
    a = client.claim(agent.worker_id, wait_s=0)
    client.fail_task(a.task.id, TaskFail(worker_id=agent.worker_id, error="boom"))
    assert client.get_job(job.id).status is JobStatus.FAILED
    info = client._request("POST", f"/api/jobs/{job.id}/retry-failed")
    assert info["status"] == "queued" and info["error"] is None
    task = client.list_tasks(job.id)[0]
    assert (task.status.value, task.attempts, task.error) == ("queued", 0, None)


def test_delete_job_removes_files(client, make_agent, tmp_path, settings):
    project = inspected_project(client, make_agent, tmp_path)
    job = client.submit_job(JobCreate(project_id=project.id, frame_start=1, frame_end=2))
    agent = make_agent()
    agent.run_task(client.claim(agent.worker_id, wait_s=0))
    assert (settings.results_dir / job.id / "frames" / "frame_0001.png").exists()
    assert (settings.results_dir / job.id / "thumbs").exists() is False  # fake PNGs: no thumbnail
    client._request("DELETE", f"/api/jobs/{job.id}")
    assert not (settings.results_dir / job.id).exists()
    with pytest.raises(FarmAPIError):
        client.get_job(job.id)


def test_worker_blocked_after_two_failures(client, make_agent, tmp_path):
    project = inspected_project(client, make_agent, tmp_path)
    job = client.submit_job(JobCreate(project_id=project.id, chunk_size=1, max_attempts=5))
    bad, good = make_agent("bad"), make_agent("good")
    for _ in range(2):
        a = client.claim(bad.worker_id, wait_s=0)
        client.fail_task(a.task.id, TaskFail(worker_id=bad.worker_id, error="GPU out of memory"))
    assert client.claim(bad.worker_id, wait_s=0) is None
    assert client.claim(good.worker_id, wait_s=0) is not None
    client._request("POST", f"/api/jobs/{job.id}/retry-failed")  # nothing failed for good,
    assert client.claim(bad.worker_id, wait_s=0) is not None    # but retry clears blocks


def test_thumbnail_for_real_png(client, make_agent, tmp_path, settings, http):
    from PIL import Image

    project = inspected_project(client, make_agent, tmp_path)
    job = client.submit_job(JobCreate(project_id=project.id, frame_start=1, frame_end=1))
    agent = make_agent()
    a = client.claim(agent.worker_id, wait_s=0)
    png = tmp_path / "frame_0001.png"
    Image.new("RGBA", (1920, 1080), (200, 80, 40, 255)).save(png)
    out = client.upload_output(a.task.id, agent.worker_id, png)
    assert out.has_thumb
    r = http.get(f"/api/jobs/{job.id}/outputs/{out.id}/thumb", headers={"Authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    with Image.open(settings.results_dir / job.id / "thumbs" / "frame_0001.png.jpg") as thumb:
        assert max(thumb.size) == 480


# --------------------------------------------------------------------------- engines and probe
def test_probed_worker_without_eevee_gets_no_eevee_task(client, make_agent, tmp_path):
    project = inspected_project(client, make_agent, tmp_path, engine="BLENDER_EEVEE_NEXT")
    job = client.submit_job(JobCreate(project_id=project.id))
    assert job.engine == "EEVEE"
    cycles_only = make_agent("cycles-only", engines=("CYCLES", "WORKBENCH"), probed=True)
    assert client.claim(cycles_only.worker_id, wait_s=0) is None
    eevee = make_agent("eevee", probed=True)
    assert client.claim(eevee.worker_id, wait_s=0) is not None


def test_unprobed_worker_fails_fast_and_reports_probe(client, make_agent, tmp_path):
    project = inspected_project(client, make_agent, tmp_path)
    job = client.submit_job(JobCreate(project_id=project.id, frame_start=1, frame_end=1, engine="EEVEE"))
    agent = make_agent("no-gpu", engines=("CYCLES", "WORKBENCH"))  # not probed yet
    agent.run_task(client.claim(agent.worker_id, wait_s=0))
    task = client.list_tasks(job.id)[0]
    assert "EEVEE does not work on this worker" in task.error
    agent.heartbeat()  # carries the probe result
    caps = client.get_worker(agent.worker_id).capabilities
    assert caps.probed and caps.engines == ["CYCLES", "WORKBENCH"]
    assert client.claim(agent.worker_id, wait_s=0) is None  # now kept away from EEVEE


def test_job_engine_override(client, make_agent, tmp_path):
    project = inspected_project(client, make_agent, tmp_path, engine="BLENDER_EEVEE_NEXT")
    job = client.submit_job(JobCreate(project_id=project.id, engine="CYCLES"))
    assert job.engine == "CYCLES"
    assert {t.engine for t in client.list_tasks(job.id)} == {"CYCLES"}


# --------------------------------------------------------------------------- events
def test_event_bus_publishes_after_commit(tmp_path):
    async def scenario():
        engine = make_engine(tmp_path / "e.db")
        bus = EventBus()
        bus.bind(asyncio.get_running_loop())
        attach(engine, bus)
        async with bus.subscribe() as queue:
            with Session(engine) as s:
                s.add(Worker(id="w1", name="w", hostname="h", agent_version="0",
                             capabilities_json="{}", last_seen=0, registered_at=0))
                s.commit()
            with Session(engine) as s:  # rolled back: nothing published
                s.add(Worker(id="w2", name="w", hostname="h", agent_version="0",
                             capabilities_json="{}", last_seen=0, registered_at=0))
                s.flush()
                s.rollback()
            ev = await asyncio.wait_for(queue.get(), 2)
            await asyncio.sleep(0.05)
            return ev, queue.qsize()

    ev, remaining = asyncio.run(scenario())
    assert (ev.type, ev.id) == ("worker", "w1")
    assert remaining == 0


def test_sse_endpoint_streams_events(http, auth):
    import threading

    lines = []

    def read():
        with http.stream("GET", "/api/events?max_events=1", headers=auth) as resp:
            assert resp.headers["content-type"].startswith("text/event-stream")
            for line in resp.iter_lines():
                lines.append(line)

    t = threading.Thread(target=read)
    t.start()
    for _ in range(50):  # wait until subscribed
        if http.app.state.bus.subscriber_count:
            break
        __import__("time").sleep(0.05)
    http.post("/api/workers/register", json={
        "name": "sse", "hostname": "sse", "agent_version": "0", "capabilities": capabilities()}, headers=auth)
    t.join(timeout=10)
    assert "event: worker" in lines
    data = json.loads(next(line for line in lines if line.startswith("data:"))[5:])
    assert data["type"] == "worker"


# --------------------------------------------------------------------------- dashboard
def test_dashboard_requires_login(http):
    r = http.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/"
    assert http.get("/ui/jobs").status_code == 401


def test_login_sets_cookie_that_also_authorises_api(http):
    r = http.post("/login", data={"token": TOKEN, "next": "//evil.example"}, follow_redirects=False)
    assert r.headers["location"] == "/"  # no open redirect
    assert "httponly" in r.headers["set-cookie"].lower()
    assert "samesite=strict" in r.headers["set-cookie"].lower()
    assert http.get("/api/workers").status_code == 200  # cookie kept by the client
    assert http.get("/").status_code == 200


def test_wrong_token_shows_error(http):
    r = http.post("/login", data={"token": "nope"})
    assert "does not match" in r.text
    assert http.get("/api/workers").status_code == 401


def test_strip_groups_large_jobs():
    cells = [FrameCell(f, "done") for f in range(1, 301)] + [FrameCell(301, "failed")]
    segments = strip(cells, limit=100)
    assert len(segments) <= 100
    assert segments[0]["state"] == "done"
    assert segments[-1]["state"] == "failed"
