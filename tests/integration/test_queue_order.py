"""Job priority and queue order: presets, moving jobs, and what workers get next."""

import re
from pathlib import Path

import pytest
from sqlmodel import Session, delete

from blendstead_coordinator.models import Project, Task
from blendstead_core.client import FarmAPIError, FarmClient
from blendstead_core.schemas import PRIORITY_PRESETS, Inspection, JobCreate, JobStatus, JobUpdate, RegisterRequest
from conftest import TOKEN, capabilities, fake_blend

URGENT, HIGH, LOW = PRIORITY_PRESETS["Urgent"], PRIORITY_PRESETS["High"], PRIORITY_PRESETS["Low"]


@pytest.fixture
def client(http):
    return FarmClient("http://testserver", TOKEN, http=http)


def worker(client, **caps):
    return client.register(RegisterRequest(
        name="box", hostname="box", agent_version="0", capabilities=capabilities(**caps))).worker_id


@pytest.fixture
def submit(app, client, tmp_path, clock):
    """Submit jobs of two one-frame chunks, one second apart; each has its own project."""
    def make(name, priority=0, **options):
        clock.advance(1)
        path = tmp_path / f"{name}.blend"
        path.write_bytes(fake_blend(body=name.encode()))
        project = client.upload_file(path)
        insp = Inspection(blender_version="4.5.9", scene="Scene", engine="CYCLES", frame_start=1, frame_end=2,
                          frame_step=1, fps=24, resolution_x=64, resolution_y=64, resolution_percentage=100, output_format="PNG")
        with Session(app.state.engine) as s:
            row = s.get(Project, project.id)
            row.status, row.inspection_json = "ready", insp.model_dump_json()
            s.add(row)
            s.exec(delete(Task).where(Task.project_id == project.id))
            s.commit()
        return client.submit_job(JobCreate(project_id=project.id, name=name, chunk_size=1, priority=priority, **options))

    return make


@pytest.mark.parametrize("policy,backends,expected", [
    ("AUTO", [], True), ("CPU", ["OPTIX"], True), ("GPU", [], False),
    ("GPU", ["CUDA"], True), ("hip", ["CUDA"], False), ("hip, cuda", ["CUDA"], True),
])
def test_device_matching(client, submit, http, policy, backends, expected):
    wid = worker(client, probed=True, engines=["CYCLES"], backends=backends)
    job = submit("devices", cycles_device=policy)
    http.cookies.set("bf_token", TOKEN)
    page = http.get(f"/ui/jobs/{job.id}")
    assert page.status_code == 200
    assert ("No available worker matches" in page.text) == (not expected)
    task = client.claim(wid, wait_s=0)
    assert (task is not None) == expected
    if task:
        assert task.settings.cycles_device == policy.upper().replace(" ", "")


def queue(http):
    """Job names in the dashboard's queue, top first."""
    http.cookies.set("bf_token", TOKEN)
    page = http.get("/ui/jobs", headers={"Authorization": f"Bearer {TOKEN}"})
    assert page.status_code == 200
    html = page.text.split(">Ended<")[0]
    return re.findall(r'class="job-name"[^>]*>([^<]+)<', html)


def test_ended_jobs_show_latest_finish_first(http, submit, clock):
    first, second = submit("first"), submit("second")
    auth = {"Authorization": f"Bearer {TOKEN}"}
    for job in (second, first):
        http.post(f"/api/jobs/{job.id}/cancel", headers=auth).raise_for_status()
        clock.advance(1)
    http.cookies.set("bf_token", TOKEN)
    html = http.get("/ui/jobs", headers=auth).text.split(">Ended<")[1]
    assert re.findall(r'class="job-name"[^>]*>([^<]+)<', html) == ["first", "second"]


def claimed(client, wid):
    task = client.claim(wid, wait_s=0)
    return Path(task.project.filename).stem if task else None


def test_raising_to_urgent_gets_the_next_assignment(client, http, submit):
    a, b, c = submit("a"), submit("b"), submit("c", LOW)
    wid = worker(client)
    assert queue(http) == ["a", "b", "c"]
    assert claimed(client, wid) == "a"
    assert client.update_job(c.id, JobUpdate(priority=URGENT)).priority == URGENT
    assert queue(http) == ["c", "a", "b"]
    assert client.get_job(a.id).tasks["running"] == 1  # not interrupted
    assert [claimed(client, wid) for _ in range(5)] == ["c", "c", "a", "b", "b"]


def test_moved_to_top_beats_cached_projects(client, http, submit):
    a, b, c = submit("a"), submit("b"), submit("c")
    cached = client.get_project(a.project_id).sha256
    wid = worker(client, projects=[cached], blender_versions=["4.5.9"])
    client.update_job(c.id, JobUpdate(before=a.id))
    assert queue(http) == ["c", "a", "b"]
    assert [claimed(client, wid) for _ in range(6)] == ["c", "c", "a", "a", "b", "b"]


def test_moves_keep_earlier_moves_and_new_jobs_go_last(client, http, submit):
    a, b, c, d = (submit(n) for n in "abcd")
    client.update_job(d.id, JobUpdate(before=a.id))
    client.update_job(c.id, JobUpdate(after=d.id))
    assert queue(http) == ["d", "c", "a", "b"]
    client.update_job(d.id, JobUpdate(after=b.id))
    assert queue(http) == ["c", "a", "b", "d"]
    submit("e")
    assert queue(http) == ["c", "a", "b", "d", "e"]
    client.update_job(a.id, JobUpdate(before=c.id))
    assert queue(http) == ["a", "c", "b", "d", "e"]


def test_moving_across_priorities_takes_the_neighbours_priority(client, http, submit):
    submit("low", LOW)
    n, h, u = submit("normal"), submit("high", HIGH), submit("urgent", URGENT)
    assert queue(http) == ["urgent", "high", "normal", "low"]
    assert client.update_job(n.id, JobUpdate(before=u.id)).priority == URGENT
    assert queue(http) == ["normal", "urgent", "high", "low"]
    assert client.update_job(u.id, JobUpdate(after=h.id)).priority == HIGH
    assert queue(http) == ["normal", "high", "urgent", "low"]


def test_paused_jobs_can_change_and_keep_their_place(client, http, submit, auth):
    a, b = submit("a"), submit("b")
    http.post(f"/api/jobs/{b.id}/pause", headers=auth)
    assert client.update_job(b.id, JobUpdate(before=a.id)).status is JobStatus.PAUSED
    assert queue(http) == ["b", "a"]
    wid = worker(client)
    assert claimed(client, wid) == "a"
    http.post(f"/api/jobs/{b.id}/resume", headers=auth)
    assert claimed(client, wid) == "b"


def test_retried_job_loses_its_old_place(client, http, submit, auth):
    a, b = submit("a"), submit("b")
    client.update_job(b.id, JobUpdate(before=a.id))
    http.post(f"/api/jobs/{b.id}/cancel", headers=auth)
    assert queue(http) == ["a"]
    http.post(f"/api/jobs/{b.id}/retry-failed", headers=auth)
    assert queue(http) == ["a", "b"]


def test_refused_changes(client, http, submit, auth):
    a, b = submit("a"), submit("b")
    url = f"/api/jobs/{a.id}"
    for body in ({}, {"priority": 0, "before": b.id}, {"priority": 101}, {"before": a.id}):
        assert http.patch(url, json=body, headers=auth).status_code == 422, body
    assert http.patch(url, json={"before": "nope"}, headers=auth).status_code == 404
    assert http.patch(url, json={"priority": 50}).status_code == 401
    http.post(f"/api/jobs/{b.id}/cancel", headers=auth)
    with pytest.raises(FarmAPIError, match="no longer in the queue"):
        client.update_job(b.id, JobUpdate(priority=HIGH))
    with pytest.raises(FarmAPIError, match="no longer in the queue"):
        client.update_job(a.id, JobUpdate(after=b.id))
