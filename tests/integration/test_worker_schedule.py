"""Turning a worker off at a set time every day."""

from datetime import datetime

import pytest

from blendstead_core.client import FarmClient
from blendstead_core.schemas import (
    HeartbeatRequest,
    JobCreate,
    RegisterRequest,
    TaskComplete,
    WorkerCapabilities,
    WorkerCommand,
    WorkerUpdate,
)
from blendstead_coordinator.scheduler import next_off
from conftest import TOKEN, capabilities, fake_blend

DAY = 24 * 3600


@pytest.fixture
def client(http):
    return FarmClient("http://testserver", TOKEN, http=http)


@pytest.fixture
def worker_id(client, clock):
    clock.now = datetime(2026, 1, 15, 17, 0).timestamp()  # 17:00 local time
    return client.register(RegisterRequest(
        name="box-1", hostname="box-1", agent_version="0",
        capabilities=WorkerCapabilities.model_validate(capabilities()))).worker_id


@pytest.fixture
def rendering(client, worker_id, tmp_path):
    """A render task the worker is busy with."""
    path = tmp_path / "shot.blend"
    path.write_bytes(fake_blend())
    project = client.upload_file(path)
    inspect = client.claim(worker_id, wait_s=0)
    client.complete_task(inspect.task.id, TaskComplete(worker_id=worker_id, inspection={
        "blender_version": "4.5.9", "scene": "Scene", "scenes": ["Scene"], "engine": "CYCLES",
        "frame_start": 1, "frame_end": 3, "frame_step": 1, "fps": 24.0,
        "resolution_x": 64, "resolution_y": 64, "resolution_percentage": 100,
        "output_format": "PNG", "camera": "Camera"}))
    client.submit_job(JobCreate(project_id=project.id, chunk_size=3))
    return client.claim(worker_id, wait_s=0).task


def beat(client, worker_id, task_id=None):
    return client.heartbeat(worker_id, HeartbeatRequest(status="busy" if task_id else "idle", task_id=task_id))


def test_next_off_is_strictly_later():
    at = datetime(2026, 1, 15, 18, 0).timestamp()
    assert next_off("18:00", at - 1) == at
    assert next_off("18:00", at) == datetime(2026, 1, 16, 18, 0).timestamp()


def test_turns_off_daily_and_stays_on_after_manual_turn_on(app, client, clock, worker_id):
    assert client.update_worker(worker_id, WorkerUpdate(off_at="18:00")).off_at == "18:00"
    clock.advance(3599)
    app.state.sweep_once()
    assert client.get_worker(worker_id).enabled
    clock.advance(1)
    app.state.sweep_once()
    assert not client.get_worker(worker_id).enabled

    client.update_worker(worker_id, WorkerUpdate(enabled=True))
    clock.advance(DAY - 1)
    app.state.sweep_once()
    assert client.get_worker(worker_id).enabled
    clock.advance(1)
    app.state.sweep_once()
    assert not client.get_worker(worker_id).enabled


def test_time_missed_while_coordinator_was_down(app, client, clock, worker_id):
    client.update_worker(worker_id, WorkerUpdate(off_at="18:00"))
    clock.advance(5 * 3600)
    app.state.sweep_once()
    assert not client.get_worker(worker_id).enabled


def test_removed_schedule_does_nothing(app, client, clock, worker_id):
    client.update_worker(worker_id, WorkerUpdate(off_at="18:00"))
    client.update_worker(worker_id, WorkerUpdate(enabled=True))  # other updates keep it
    assert client.get_worker(worker_id).off_at == "18:00"
    assert client.update_worker(worker_id, WorkerUpdate(off_at="")).off_at is None
    clock.advance(DAY)
    app.state.sweep_once()
    assert client.get_worker(worker_id).enabled


@pytest.mark.parametrize("bad", ["24:00", "9:00", "18:60", "6pm", "18:00\n"])
def test_bad_time_rejected(http, auth, worker_id, bad):
    assert http.patch(f"/api/workers/{worker_id}", json={"off_at": bad}, headers=auth).status_code == 422


def near_off_time(client, clock, worker_id, task):
    """Move to 18:00 with the task's lease still valid."""
    clock.advance(3590)
    beat(client, worker_id, task.id)
    clock.advance(10)


def test_running_chunk_finishes_by_default(app, client, clock, worker_id, rendering):
    client.update_worker(worker_id, WorkerUpdate(off_at="18:00"))
    near_off_time(client, clock, worker_id, rendering)
    app.state.sweep_once()
    assert not client.get_worker(worker_id).enabled
    assert WorkerCommand.CANCEL not in beat(client, worker_id, rendering.id).commands
    assert client.list_tasks(rendering.job_id)[0].status.value == "running"


def test_stop_now_requeues_the_chunk_without_using_an_attempt(app, client, clock, worker_id, rendering):
    client.update_worker(worker_id, WorkerUpdate(off_at="18:00", off_stop_now=True))
    near_off_time(client, clock, worker_id, rendering)
    app.state.sweep_once()
    assert WorkerCommand.CANCEL in beat(client, worker_id, rendering.id).commands
    task = client.list_tasks(rendering.job_id)[0]
    assert (task.status.value, task.worker_id) == ("queued", None)
    assert task.max_attempts - task.attempts == rendering.max_attempts - rendering.attempts + 1
    assert client.claim(worker_id, wait_s=0) is None  # off: takes nothing

    client.update_worker(worker_id, WorkerUpdate(enabled=True))
    assert client.claim(worker_id, wait_s=0).task.id == rendering.id


def test_dashboard_shows_the_schedule(http, client, worker_id):
    client.update_worker(worker_id, WorkerUpdate(off_at="18:00"))
    http.post("/login", data={"token": TOKEN, "next": "/"})
    page = http.get("/workers").text
    assert "Turns off daily at 18:00" in page
    assert 'id="off-dialog"' in page
