"""Task queue rules: which worker gets which task, leases, retries and job status."""

from __future__ import annotations

import json
import logging
import shutil
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, update
from sqlmodel import Session, select

from blendstead_core.frames import chunk as chunk_frames
from blendstead_core.schemas import (
    JobStatus,
    ProjectStatus,
    RenderSettings,
    TaskKind,
    TaskStatus,
    WorkerCapabilities,
)

from .events import mark
from .manifest import BlenderManifest, ManifestError
from .models import Job, JobWorkerFailure, Output, Project, Task, Worker

log = logging.getLogger("blendstead.scheduler")

# A worker that fails this many tasks of one job gets no more tasks from it.
BLOCK_AFTER_FAILURES = 2
ACTIVE_JOB = (JobStatus.QUEUED.value, JobStatus.RUNNING.value)
IN_QUEUE = (*ACTIVE_JOB, JobStatus.PAUSED.value)


def new_task(
    *,
    kind: TaskKind,
    project_id: str,
    blender_version: str,
    settings: RenderSettings,
    now: float,
    job_id: str | None = None,
    index: int = 0,
    frames: list[int] | None = None,
    max_attempts: int = 3,
    engine: str | None = None,
    payload_json: str | None = None,
) -> Task:
    return Task(
        id=uuid.uuid4().hex,
        kind=kind.value,
        job_id=job_id,
        project_id=project_id,
        index=index,
        frames_json=json.dumps(frames or []),
        blender_version=blender_version,
        settings_json=settings.model_dump_json(),
        engine=engine,
        payload_json=payload_json,
        max_attempts=max_attempts,
        created_at=now,
    )


def start_inspection(session: Session, project: Project, manifest: BlenderManifest, now: float) -> None:
    """Pick the Blender build for the project's series and queue an inspect task."""
    try:
        project.blender_version = manifest.pick_version(project.blender_series)
    except ManifestError as exc:
        project.status = ProjectStatus.INVALID.value
        project.error = f"could not find Blender {project.blender_series}: {exc}"
        session.add(project)
        return
    project.status = ProjectStatus.INSPECTING.value
    project.error = None
    session.add(project)
    session.add(
        new_task(
            kind=TaskKind.INSPECT,
            project_id=project.id,
            blender_version=project.blender_version,
            settings=RenderSettings(),
            now=now,
        )
    )


# --------------------------------------------------------------------------- claiming


def _can_run(task: Task, caps: WorkerCapabilities, manifest: BlenderManifest) -> bool:
    settings = RenderSettings.model_validate_json(task.settings_json)
    if settings.worker_os != "any" and settings.worker_os != caps.os:
        return False
    # Until a worker has been probed it may try any engine; a worker that cannot
    # render it fails fast and the probe result keeps such tasks away afterwards.
    if task.engine and caps.probed and task.engine not in caps.engines:
        return False
    if task.kind == TaskKind.RENDER.value and task.engine in (None, "CYCLES"):
        if settings.resolve_cycles_device(caps.backends if caps.probed else []) is None:
            return False
    if task.blender_version in caps.blender_versions:
        return True
    return manifest.has_build(task.blender_version, caps.os, caps.arch)


def blocked_jobs(session: Session, worker_id: str) -> set[str]:
    rows = session.exec(
        select(JobWorkerFailure.job_id).where(
            JobWorkerFailure.worker_id == worker_id,
            JobWorkerFailure.failures >= BLOCK_AFTER_FAILURES,
        )
    ).all()
    return set(rows)


def dependencies_ready(task: Task, unfinished_render_jobs: set[str | None]) -> bool:
    """Merge and encode may start only after all render tasks in their job finish."""
    return not (task.kind in (TaskKind.MERGE.value, TaskKind.ENCODE.value)
                and task.job_id in unfinished_render_jobs)


def claim_next(
    session: Session, worker: Worker, now: float, manifest: BlenderManifest, lease_s: int
) -> Task | None:
    if not worker.enabled or worker.draining:
        return None
    caps = WorkerCapabilities.model_validate_json(worker.capabilities_json)
    blocked = blocked_jobs(session, worker.id)
    # Merge and encode tasks wait until every render task of their job is done.
    unfinished = {
        job_id
        for job_id in session.exec(
            select(Task.job_id).where(
                Task.kind == TaskKind.RENDER.value, Task.status != TaskStatus.DONE.value
            )
        )
    }
    rows = [
        (task, job)
        for task, job in session.exec(
            select(Task, Job).join(Job, Task.job_id == Job.id, isouter=True).where(
                Task.status == TaskStatus.QUEUED.value
            )
        ).all()
        if (job is None or (job.status in ACTIVE_JOB and job.id not in blocked))
        and dependencies_ready(task, unfinished)
    ]
    projects = {p.id: p.sha256 for p in session.exec(select(Project))}

    def affinity(task: Task) -> int:
        """Prefer work this worker can start without downloading anything."""
        return (task.blender_version in caps.blender_versions) + (
            projects.get(task.project_id) in caps.projects
        )

    # Inspect tasks first (they are quick and unblock submitting), then job
    # priority, then the order set by hand, then work this worker is ready for,
    # then oldest job, then frame order. queue_order() lists jobs the same way.
    rows = sorted(
        rows,
        key=lambda r: (
            r[0].kind != TaskKind.INSPECT.value,
            -(r[1].priority if r[1] else 0),
            r[1].queue_rank if r[1] else 0,
            -affinity(r[0]),
            r[1].created_at if r[1] else r[0].created_at,
            r[0].job_id or "",
            r[0].index,
        ),
    )
    for task, job in rows:
        if not _can_run(task, caps, manifest):
            continue
        result = session.exec(  # type: ignore[call-overload]
            update(Task)
            .where(Task.id == task.id, Task.status == TaskStatus.QUEUED.value)
            .values(
                status=TaskStatus.RUNNING.value,
                worker_id=worker.id,
                lease_expires_at=now + lease_s,
                attempts=Task.attempts + 1,
                started_at=now,
                progress=0.0,
                error=None,
            )
        )
        if result.rowcount != 1:
            continue  # another worker took it first
        if job and job.status == JobStatus.QUEUED.value:
            job.status = JobStatus.RUNNING.value
            job.started_at = job.started_at or now
            session.add(job)
        mark(session, "task", task.id, task.job_id)
        session.commit()
        session.refresh(task)
        return task
    return None


# --------------------------------------------------------------------------- finishing


def refresh_job(session: Session, job: Job, now: float) -> None:
    """Derive the job's status from its tasks. Paused and cancelled jobs keep their
    status (a paused job whose last running tasks finish still becomes done)."""
    session.flush()
    statuses = [t.status for t in session.exec(select(Task).where(Task.job_id == job.id))]
    total = len(statuses)
    done = statuses.count(TaskStatus.DONE.value)
    failed = statuses.count(TaskStatus.FAILED.value)
    active = statuses.count(TaskStatus.QUEUED.value) + statuses.count(TaskStatus.RUNNING.value)
    if job.status == JobStatus.CANCELLED.value:
        return
    if job.status == JobStatus.PAUSED.value and not (total and done == total):
        return
    if total and done == total:
        job.status, job.error = JobStatus.DONE.value, None
        job.finished_at = now
    elif failed and not active:
        job.status = JobStatus.FAILED.value
        job.error = f"{failed} of {total} tasks failed"
        job.finished_at = now
    elif done or failed or statuses.count(TaskStatus.RUNNING.value):
        job.status = JobStatus.RUNNING.value
    else:
        job.status = JobStatus.QUEUED.value
    session.add(job)


def _after_task_change(session: Session, task: Task, now: float) -> None:
    if task.job_id:
        job = session.get(Job, task.job_id)
        if job:
            refresh_job(session, job, now)
    elif task.kind == TaskKind.INSPECT.value and task.status == TaskStatus.FAILED.value:
        project = session.get(Project, task.project_id)
        if project:
            project.status = ProjectStatus.INVALID.value
            project.error = f"inspection failed: {task.error}"
            session.add(project)


def fail_task(
    session: Session,
    task: Task,
    error: str,
    now: float,
    log_tail: str | None = None,
    *,
    count_against_worker: bool = True,
) -> None:
    """Record a failed attempt: back in the queue, or failed for good after max_attempts."""
    if count_against_worker and task.job_id and task.worker_id:
        record = session.get(JobWorkerFailure, (task.job_id, task.worker_id)) or JobWorkerFailure(
            job_id=task.job_id, worker_id=task.worker_id
        )
        record.failures += 1
        session.add(record)
    task.error = error
    task.log_tail = log_tail if log_tail is not None else task.log_tail
    task.worker_id = None
    task.lease_expires_at = None
    task.progress = None
    if task.attempts >= task.max_attempts:
        task.status = TaskStatus.FAILED.value
        task.finished_at = now
    else:
        task.status = TaskStatus.QUEUED.value
    session.add(task)
    _after_task_change(session, task, now)
    log.info("task %s attempt %d failed: %s", task.id, task.attempts, error)


def complete_task(
    session: Session, task: Task, now: float, log_tail: str | None, target_task_s: float = 300.0
) -> None:
    task.status = TaskStatus.DONE.value
    task.finished_at = now
    task.progress = 1.0
    task.lease_expires_at = None
    task.log_tail = log_tail
    session.add(task)
    if task.job_id and task.kind == TaskKind.RENDER.value:
        job = session.get(Job, task.job_id)
        if job and job.adaptive_chunks:
            rechunk(session, job, now, target_task_s)
    _after_task_change(session, task, now)


ADAPTIVE_MAX_CHUNK = 200


def rechunk(session: Session, job: Job, now: float, target_task_s: float) -> bool:
    """Resize the job's untouched queued tasks so each takes about ``target_task_s``.

    Seconds per frame come from finished tasks (including Blender start-up and
    scene loading, which is the overhead chunking exists to spread). Only acts
    on a change of at least 2x, so chunk sizes do not flap.
    """
    session.flush()
    done = session.exec(
        select(Task).where(Task.job_id == job.id, Task.status == TaskStatus.DONE.value,
                           Task.kind == TaskKind.RENDER.value)
    ).all()
    frames_done = sum(len(json.loads(t.frames_json)) for t in done)
    seconds = sum((t.finished_at or now) - (t.started_at or now) for t in done)
    if not frames_done or seconds <= 0:
        return False
    per_frame = seconds / frames_done
    size = max(1, min(ADAPTIVE_MAX_CHUNK, round(target_task_s / per_frame)))
    if job.chunk_size / 2 < size < job.chunk_size * 2:
        return False
    untouched = session.exec(
        select(Task).where(Task.job_id == job.id, Task.status == TaskStatus.QUEUED.value,
                           Task.attempts == 0, Task.kind == TaskKind.RENDER.value)
        .order_by(Task.index)
    ).all()
    if not untouched:
        return False
    # One group per scene: tasks of a scene share their settings.
    groups: dict[str, list[Task]] = {}
    for t in untouched:
        groups.setdefault(t.settings_json, []).append(t)
    index = max(t.index for t in session.exec(select(Task).where(Task.job_id == job.id))) + 1
    encodes = session.exec(
        select(Task).where(Task.job_id == job.id, Task.kind == TaskKind.ENCODE.value).order_by(Task.index)
    ).all()
    for tasks in groups.values():
        frames = sorted(f for t in tasks for f in json.loads(t.frames_json))
        template = tasks[0]
        for t in tasks:
            session.delete(t)
        for part in chunk_frames(frames, size):
            session.add(new_task(
                kind=TaskKind.RENDER, project_id=job.project_id, job_id=job.id, index=index,
                frames=part, blender_version=template.blender_version,
                settings=RenderSettings.model_validate_json(template.settings_json),
                max_attempts=template.max_attempts, engine=template.engine, now=now,
            ))
            index += 1
    for encode in encodes:  # keep encode tasks last
        encode.index = index
        index += 1
        session.add(encode)
    log.info("job %s: %.1f s/frame, chunks %d -> %d frames", job.id[:8], per_frame, job.chunk_size, size)
    job.chunk_size = size
    session.add(job)
    return True


def prefetch_versions(session: Session, caps: WorkerCapabilities, manifest: BlenderManifest,
                      extra: set[str] | None = None) -> list[str]:
    """Blender versions this worker should download now: those queued work needs."""
    wanted = set(extra or ())
    wanted.update(
        v for v in session.exec(
            select(Task.blender_version).where(
                Task.status.in_([TaskStatus.QUEUED.value, TaskStatus.RUNNING.value])  # type: ignore[attr-defined]
            ).distinct()
        )
    )
    return sorted(
        v for v in wanted
        if v not in caps.blender_versions and manifest.has_build(v, caps.os, caps.arch)
    )


def task_scene(task: Task) -> str | None:
    return RenderSettings.model_validate_json(task.settings_json).scene


def frames_present(session: Session, job_id: str, frames: list[int], scene: str | None = None) -> set[int]:
    """Frames of this job (and scene) already on the coordinator."""
    if not frames:
        return set()
    same_scene = Output.scene == scene if scene is not None else Output.scene.is_(None)  # type: ignore[union-attr]
    rows = session.exec(
        select(Output.frame).where(
            Output.job_id == job_id, Output.kind == "frame", same_scene,
            Output.frame.in_(frames),  # type: ignore[union-attr]
        )
    ).all()
    return {f for f in rows if f is not None}


def sweep(session: Session, now: float) -> int:
    """Requeue (or fail) tasks whose lease ran out. Returns how many were affected.

    A lapsed lease means the worker went quiet (asleep, off the network, agent
    killed), not that the job broke it, so it does not count towards blocking the
    worker from the job; the task's attempt limit still stops a chunk that keeps
    taking machines down.
    """
    expired = session.exec(
        select(Task).where(
            Task.status == TaskStatus.RUNNING.value,
            Task.lease_expires_at < now,  # type: ignore[operator]
        )
    ).all()
    for task in expired:
        fail_task(session, task, "lease expired: worker stopped responding", now,
                  count_against_worker=False)
    if expired:
        session.commit()
    return len(expired)


# --------------------------------------------------------------------------- daily turn-off


def next_off(off_at: str, now: float) -> float:
    """The next time the coordinator's local clock shows ``off_at`` ("HH:MM"), after ``now``."""
    hour, minute = map(int, off_at.split(":"))
    due = datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0, microsecond=0)
    # Adding a day to local time keeps the wall-clock time across daylight-saving changes.
    while due.timestamp() <= now:
        due += timedelta(days=1)
    return due.timestamp()


def release_task(session: Session, task: Task, now: float) -> None:
    """Put a running task back in the queue without using up one of its attempts.

    Its worker is told to stop at the next heartbeat; frames already uploaded are kept.
    """
    # Raise the limit rather than lower ``attempts``: 0 attempts means "never started"
    # to rechunk(), which deletes such tasks, and this one may have outputs.
    task.max_attempts += 1
    task.status = TaskStatus.QUEUED.value
    task.worker_id = None
    task.lease_expires_at = None
    task.progress = None
    session.add(task)
    _after_task_change(session, task, now)


def turn_off_due(session: Session, now: float) -> int:
    """Turn off workers whose daily time has come. Returns how many were due.

    A time missed while the coordinator was down is applied when it is back up.
    """
    due = session.exec(select(Worker).where(Worker.off_next <= now)).all()  # type: ignore[operator]
    for worker in due:
        worker.enabled = False
        worker.off_next = next_off(worker.off_at, now) if worker.off_at else None
        session.add(worker)
        if worker.off_stop_now:
            for task in session.exec(
                select(Task).where(Task.worker_id == worker.id, Task.status == TaskStatus.RUNNING.value)
            ).all():
                release_task(session, task, now)
        log.info("worker %s turned off by its daily schedule (%s)", worker.name, worker.off_at)
    if due:
        session.commit()
    return len(due)


# --------------------------------------------------------------------------- queue order


def queue_order(session: Session) -> list[Job]:
    """Unfinished jobs, next to render first (paused jobs keep their place)."""
    return list(session.exec(
        select(Job).where(Job.status.in_(IN_QUEUE))  # type: ignore[attr-defined]
        .order_by(Job.priority.desc(), Job.queue_rank, Job.created_at, Job.id)  # type: ignore[attr-defined]
    ))


def set_priority(session: Session, job: Job, priority: int) -> None:
    """Running chunks are not interrupted; the next assignment follows the new order."""
    if job.priority != priority:
        job.priority = priority
        job.queue_rank = 0  # its place by hand was among jobs of the old priority
        session.add(job)


def move_job(session: Session, job: Job, anchor: Job, *, after: bool) -> None:
    """Put ``job`` right before or after ``anchor``, at the anchor's priority.

    Only jobs down to the lowest hand-placed one get a rank. The rest, and jobs
    submitted later, stay behind them in the usual order.
    """
    group = [j for j in queue_order(session) if j.priority == anchor.priority and j.id != job.id]
    placed = [j.id for j in group if j.queue_rank < 0]
    at = [j.id for j in group].index(anchor.id) + after
    group.insert(at, job)
    job.priority = anchor.priority
    count = 1 + max(i for i, j in enumerate(group) if j is job or j.id in placed)
    for i, j in enumerate(group[:count]):
        j.queue_rank = i - count
        session.add(j)


# --------------------------------------------------------------------------- job control


def pause_job(session: Session, job: Job, now: float) -> None:
    """No new tasks start; running ones finish."""
    if job.status in ACTIVE_JOB:
        job.status = JobStatus.PAUSED.value
        session.add(job)


def resume_job(session: Session, job: Job, now: float) -> None:
    if job.status == JobStatus.PAUSED.value:
        job.status = JobStatus.QUEUED.value
        refresh_job(session, job, now)


def cancel_job(session: Session, job: Job, now: float) -> None:
    """Stop everything: queued tasks are dropped, running ones are told to stop."""
    if job.status in (JobStatus.DONE.value, JobStatus.CANCELLED.value):
        return
    for task in session.exec(
        select(Task).where(
            Task.job_id == job.id,
            Task.status.in_([TaskStatus.QUEUED.value, TaskStatus.RUNNING.value]),  # type: ignore[attr-defined]
        )
    ):
        task.status = TaskStatus.CANCELLED.value
        task.lease_expires_at = None
        task.finished_at = now
        session.add(task)
    job.status = JobStatus.CANCELLED.value
    job.finished_at = now
    session.add(job)


def set_keep(keep: bool):
    def action(session: Session, job: Job, now: float) -> None:
        job.keep = keep
        session.add(job)

    return action


def retry_failed(session: Session, job: Job, now: float) -> int:
    """Queue failed and cancelled tasks again with fresh attempts; unblock workers."""
    tasks = session.exec(
        select(Task).where(
            Task.job_id == job.id,
            Task.status.in_([TaskStatus.FAILED.value, TaskStatus.CANCELLED.value]),  # type: ignore[attr-defined]
        )
    ).all()
    for task in tasks:
        task.status = TaskStatus.QUEUED.value
        task.attempts = 0
        task.error = None
        task.worker_id = None
        task.finished_at = None
        session.add(task)
    session.exec(delete(JobWorkerFailure).where(JobWorkerFailure.job_id == job.id))  # type: ignore[call-overload]
    if tasks:
        if job.status not in IN_QUEUE:
            job.queue_rank = 0  # back in the queue: its old place by hand is out of date
        job.status = JobStatus.QUEUED.value
        job.error = None
        job.finished_at = None
        refresh_job(session, job, now)
    return len(tasks)


def delete_job(session: Session, job: Job, results_dir: Path) -> None:
    for model in (Output, JobWorkerFailure, Task):
        session.exec(delete(model).where(model.job_id == job.id))  # type: ignore[call-overload]
    mark(session, "job", job.id, job.id)
    session.delete(job)
    shutil.rmtree(results_dir / job.id, ignore_errors=True)
