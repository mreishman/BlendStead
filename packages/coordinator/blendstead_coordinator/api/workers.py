"""Worker registration, heartbeats and management."""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from sqlmodel import Session, select

from blendstead_core.schemas import (
    WORKER_ID_PATTERN,
    ClaimResponse,
    HeartbeatRequest,
    HeartbeatResponse,
    RegisterRequest,
    RegisterResponse,
    RenderSettings,
    OutputRef,
    TaskAssignment,
    TaskKind,
    TaskPayload,
    TaskStatus,
    WorkerCapabilities,
    WorkerCommand,
    WorkerCommandRequest,
    WorkerInfo,
    WorkerStatus,
    WorkerUpdate,
)

from ..auth import require_token
from ..db import get_session
from ..models import Output, Project, Task, Worker
from ..scheduler import claim_next, fail_task, frames_present, next_off, prefetch_versions, task_scene
from ..views import assigned_project, task_info

router = APIRouter(prefix="/api/workers", tags=["workers"], dependencies=[Depends(require_token)])

WorkerId = Annotated[str, Path(pattern=WORKER_ID_PATTERN)]


def _now(request: Request) -> float:
    return request.app.state.clock()


def worker_status(w: Worker, now: float, offline_after_s: int) -> WorkerStatus:
    if not w.enabled:
        return WorkerStatus.DISABLED
    if now - w.last_seen > offline_after_s:
        return WorkerStatus.OFFLINE
    if w.draining:
        return WorkerStatus.DRAINING
    if w.reported_status == "busy":
        return WorkerStatus.BUSY
    return WorkerStatus.ONLINE


def to_info(w: Worker, request: Request) -> WorkerInfo:
    settings = request.app.state.settings
    return WorkerInfo(
        id=w.id,
        name=w.name,
        hostname=w.hostname,
        agent_version=w.agent_version,
        status=worker_status(w, _now(request), settings.offline_after_s),
        enabled=w.enabled,
        draining=w.draining,
        capabilities=WorkerCapabilities.model_validate_json(w.capabilities_json),
        current_task_id=w.current_task_id,
        progress=w.progress,
        last_seen=datetime.fromtimestamp(w.last_seen, UTC),
        registered_at=datetime.fromtimestamp(w.registered_at, UTC),
        off_at=w.off_at,
        off_stop_now=w.off_stop_now,
    )


def _get_or_404(session: Session, worker_id: str) -> Worker:
    worker = session.get(Worker, worker_id)
    if worker is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown worker")
    return worker


@router.post("/register", response_model=RegisterResponse)
def register(
    body: RegisterRequest, request: Request, session: Session = Depends(get_session)
) -> RegisterResponse:
    now = _now(request)
    worker_id = body.worker_id or uuid.uuid4().hex
    worker = session.get(Worker, worker_id)
    caps = body.capabilities.model_dump_json()
    if worker is None:
        worker = Worker(
            id=worker_id,
            name=body.name,
            hostname=body.hostname,
            agent_version=body.agent_version,
            capabilities_json=caps,
            last_seen=now,
            registered_at=now,
        )
    else:
        # A restart clears what the worker was doing; enabled/draining are kept.
        worker.name = body.name
        worker.hostname = body.hostname
        worker.agent_version = body.agent_version
        worker.capabilities_json = caps
        worker.reported_status = "idle"
        worker.current_task_id = None
        worker.progress = None
        worker.last_seen = now
        # Whatever it was rendering before the restart will not finish.
        for task in session.exec(
            select(Task).where(Task.worker_id == worker_id, Task.status == TaskStatus.RUNNING.value)
        ):
            fail_task(session, task, "worker restarted during the task", now, count_against_worker=False)
    session.add(worker)
    session.commit()
    return RegisterResponse(
        worker_id=worker_id,
        heartbeat_interval_s=request.app.state.settings.heartbeat_interval_s,
    )


@router.post("/{worker_id}/heartbeat", response_model=HeartbeatResponse)
def heartbeat(
    body: HeartbeatRequest,
    request: Request,
    worker_id: WorkerId,
    session: Session = Depends(get_session),
) -> HeartbeatResponse:
    worker = _get_or_404(session, worker_id)
    worker.last_seen = _now(request)
    worker.reported_status = body.status
    worker.current_task_id = body.task_id
    worker.progress = body.progress
    caps = WorkerCapabilities.model_validate_json(worker.capabilities_json)
    if (body.free_disk_gb is not None or body.blender_versions is not None or body.probe
            or body.projects is not None):
        if body.free_disk_gb is not None:
            caps.free_disk_gb = body.free_disk_gb
        if body.blender_versions is not None:
            caps.blender_versions = body.blender_versions
        if body.probe:
            caps.engines = body.probe.engines
            caps.backends = body.probe.backends
            caps.gpus = body.probe.gpus
            caps.probed = True
        if body.projects is not None:
            caps.projects = body.projects
        new_caps = caps.model_dump_json()
        if new_caps != worker.capabilities_json:
            worker.capabilities_json = new_caps
    commands = [WorkerCommand(c) for c in json.loads(worker.pending_commands_json)]
    if worker.draining and WorkerCommand.DRAIN not in commands:
        commands.append(WorkerCommand.DRAIN)
    if body.task_id:
        task = session.get(Task, body.task_id)
        if task and task.status == TaskStatus.RUNNING.value and task.worker_id == worker.id:
            task.lease_expires_at = worker.last_seen + request.app.state.settings.lease_s
            task.progress = body.progress
            session.add(task)
        elif WorkerCommand.CANCEL not in commands:
            # The task was reassigned or finished elsewhere: stop working on it.
            commands.append(WorkerCommand.CANCEL)
    worker.pending_commands_json = "[]"
    session.add(worker)
    session.commit()
    prefetch: list[str] = []
    if worker.enabled:
        prefetch = prefetch_versions(session, caps, request.app.state.manifest,
                                     request.app.state.prefetch)
    return HeartbeatResponse(
        commands=commands,
        heartbeat_interval_s=request.app.state.settings.heartbeat_interval_s,
        prefetch=prefetch,
    )


@router.get("", response_model=list[WorkerInfo])
def list_workers(request: Request, session: Session = Depends(get_session)) -> list[WorkerInfo]:
    workers = session.exec(select(Worker).order_by(Worker.name)).all()
    return [to_info(w, request) for w in workers]


@router.get("/{worker_id}", response_model=WorkerInfo)
def get_worker(
    request: Request, worker_id: WorkerId, session: Session = Depends(get_session)
) -> WorkerInfo:
    return to_info(_get_or_404(session, worker_id), request)


@router.patch("/{worker_id}", response_model=WorkerInfo)
def update_worker(
    body: WorkerUpdate,
    request: Request,
    worker_id: WorkerId,
    session: Session = Depends(get_session),
) -> WorkerInfo:
    worker = _get_or_404(session, worker_id)
    if body.enabled is not None:
        worker.enabled = body.enabled
    if body.draining is not None:
        worker.draining = body.draining
    if body.off_at is not None:
        worker.off_at = body.off_at or None
        worker.off_next = next_off(body.off_at, _now(request)) if body.off_at else None
    if body.off_stop_now is not None:
        worker.off_stop_now = body.off_stop_now
    session.add(worker)
    session.commit()
    session.refresh(worker)
    return to_info(worker, request)


@router.post("/{worker_id}/commands", status_code=status.HTTP_204_NO_CONTENT)
def queue_command(
    body: WorkerCommandRequest,
    worker_id: WorkerId,
    session: Session = Depends(get_session),
) -> None:
    worker = _get_or_404(session, worker_id)
    if body.command is WorkerCommand.DRAIN:
        # A state, not a one-off: heartbeats repeat it until draining is turned off.
        worker.draining = True
    else:
        pending = json.loads(worker.pending_commands_json)
        if body.command.value not in pending:
            pending.append(body.command.value)
        worker.pending_commands_json = json.dumps(pending)
    session.add(worker)
    session.commit()


@router.post("/{worker_id}/claim", response_model=ClaimResponse)
def claim(
    request: Request,
    worker_id: WorkerId,
    wait_s: float = Query(default=25.0, ge=0, le=60),
) -> ClaimResponse:
    """Long-poll for the next task this worker can run."""
    settings = request.app.state.settings
    deadline = time.monotonic() + min(wait_s, settings.claim_wait_max_s)
    while True:
        with Session(request.app.state.engine) as session:
            worker = _get_or_404(session, worker_id)
            now = _now(request)
            worker.last_seen = now
            session.add(worker)
            session.commit()
            task = claim_next(session, worker, now, request.app.state.manifest, settings.lease_s)
            if task is not None:
                project = session.get(Project, task.project_id)
                assert project is not None
                frames = json.loads(task.frames_json)
                skip = sorted(frames_present(session, task.job_id, frames, task_scene(task))) if task.job_id else []
                payload = _payload(session, task)
                return ClaimResponse(
                    assignment=TaskAssignment(
                        task=task_info(task),
                        project=assigned_project(project),
                        settings=RenderSettings.model_validate_json(task.settings_json),
                        skip_frames=skip,
                        lease_s=settings.lease_s,
                        payload=payload,
                    )
                )
        if time.monotonic() >= deadline:
            return ClaimResponse()
        time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))


def _payload(session: Session, task: Task) -> TaskPayload | None:
    """Tile rectangle for a tile task; for a merge task, every tile with its uploaded file."""
    if not task.payload_json:
        return None
    payload = TaskPayload.model_validate_json(task.payload_json)
    if task.kind == TaskKind.ENCODE.value:
        scene = task_scene(task)
        same_scene = Output.scene == scene if scene is not None else Output.scene.is_(None)  # type: ignore[union-attr]
        frames = session.exec(
            select(Output).where(Output.job_id == task.job_id, Output.kind == "frame", same_scene)
            .order_by(Output.frame)
        ).all()
        payload.frames = [OutputRef(output_id=o.id, filename=o.filename, frame=o.frame) for o in frames]
        return payload
    if task.kind != TaskKind.MERGE.value:
        return payload
    tiles = []
    for tile_task in session.exec(
        select(Task).where(Task.job_id == task.job_id, Task.kind == TaskKind.RENDER.value)
        .order_by(Task.index)
    ):
        spec = TaskPayload.model_validate_json(tile_task.payload_json or "{}").tile
        out = session.exec(
            select(Output).where(Output.task_id == tile_task.id, Output.kind == "tile")
        ).first()
        if spec is None or out is None:
            continue
        tiles.append(spec.model_copy(update={"output_id": out.id, "filename": out.filename}))
    payload.tiles = tiles
    return payload
