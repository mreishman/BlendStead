"""Task queue rules: which worker gets which task, leases, retries and job status."""

from __future__ import annotations

import json
import logging
import uuid

from sqlalchemy import update
from sqlmodel import Session, select

from blendfarm_core.schemas import (
    JobStatus,
    ProjectStatus,
    RenderSettings,
    TaskKind,
    TaskStatus,
    WorkerCapabilities,
)

from .manifest import BlenderManifest, ManifestError
from .models import Job, Output, Project, Task, Worker

log = logging.getLogger("blendfarm.scheduler")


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
    if task.blender_version in caps.blender_versions:
        return True
    return manifest.has_build(task.blender_version, caps.os, caps.arch)


def claim_next(
    session: Session, worker: Worker, now: float, manifest: BlenderManifest, lease_s: int
) -> Task | None:
    if not worker.enabled or worker.draining:
        return None
    caps = WorkerCapabilities.model_validate_json(worker.capabilities_json)
    rows = session.exec(
        select(Task, Job).join(Job, Task.job_id == Job.id, isouter=True).where(
            Task.status == TaskStatus.QUEUED.value
        )
    ).all()
    # Inspect tasks first (they are quick and unblock submitting), then job
    # priority, then oldest job, then frame order.
    rows = sorted(
        rows,
        key=lambda r: (
            r[0].kind != TaskKind.INSPECT.value,
            -(r[1].priority if r[1] else 0),
            r[1].created_at if r[1] else r[0].created_at,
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
        session.commit()
        session.refresh(task)
        return task
    return None


# --------------------------------------------------------------------------- finishing


def refresh_job(session: Session, job: Job, now: float) -> None:
    statuses = [t.status for t in session.exec(select(Task).where(Task.job_id == job.id))]
    total = len(statuses)
    done = statuses.count(TaskStatus.DONE.value)
    failed = statuses.count(TaskStatus.FAILED.value)
    active = statuses.count(TaskStatus.QUEUED.value) + statuses.count(TaskStatus.RUNNING.value)
    if total and done == total:
        job.status, job.error = JobStatus.DONE.value, None
        job.finished_at = now
    elif failed and not active:
        job.status = JobStatus.FAILED.value
        job.error = f"{failed} of {total} tasks failed"
        job.finished_at = now
    elif done or failed or statuses.count(TaskStatus.RUNNING.value):
        job.status = JobStatus.RUNNING.value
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


def fail_task(session: Session, task: Task, error: str, now: float, log_tail: str | None = None) -> None:
    """Record a failed attempt: back in the queue, or failed for good after max_attempts."""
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


def complete_task(session: Session, task: Task, now: float, log_tail: str | None) -> None:
    task.status = TaskStatus.DONE.value
    task.finished_at = now
    task.progress = 1.0
    task.lease_expires_at = None
    task.log_tail = log_tail
    session.add(task)
    _after_task_change(session, task, now)


def frames_present(session: Session, job_id: str, frames: list[int]) -> set[int]:
    if not frames:
        return set()
    rows = session.exec(
        select(Output.frame).where(Output.job_id == job_id, Output.frame.in_(frames))  # type: ignore[union-attr]
    ).all()
    return {f for f in rows if f is not None}


def sweep(session: Session, now: float) -> int:
    """Requeue (or fail) tasks whose lease ran out. Returns how many were affected."""
    expired = session.exec(
        select(Task).where(
            Task.status == TaskStatus.RUNNING.value,
            Task.lease_expires_at < now,  # type: ignore[operator]
        )
    ).all()
    for task in expired:
        fail_task(session, task, "lease expired: worker stopped responding", now)
    if expired:
        session.commit()
    return len(expired)
