"""Worker registration, heartbeats and management."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request, status
from sqlmodel import Session, select

from blendfarm_core.schemas import (
    WORKER_ID_PATTERN,
    HeartbeatRequest,
    HeartbeatResponse,
    RegisterRequest,
    RegisterResponse,
    WorkerCapabilities,
    WorkerCommand,
    WorkerCommandRequest,
    WorkerInfo,
    WorkerStatus,
    WorkerUpdate,
)

from ..auth import require_token
from ..db import get_session
from ..models import Worker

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
        last_seen=datetime.fromtimestamp(w.last_seen, UTC),
        registered_at=datetime.fromtimestamp(w.registered_at, UTC),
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
    if body.free_disk_gb is not None or body.blender_versions is not None:
        caps = WorkerCapabilities.model_validate_json(worker.capabilities_json)
        if body.free_disk_gb is not None:
            caps.free_disk_gb = body.free_disk_gb
        if body.blender_versions is not None:
            caps.blender_versions = body.blender_versions
        worker.capabilities_json = caps.model_dump_json()
    commands = [WorkerCommand(c) for c in json.loads(worker.pending_commands_json)]
    if worker.draining and WorkerCommand.DRAIN not in commands:
        commands.append(WorkerCommand.DRAIN)
    worker.pending_commands_json = "[]"
    session.add(worker)
    session.commit()
    return HeartbeatResponse(
        commands=commands,
        heartbeat_interval_s=request.app.state.settings.heartbeat_interval_s,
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
    pending = json.loads(worker.pending_commands_json)
    if body.command.value not in pending:
        pending.append(body.command.value)
    worker.pending_commands_json = json.dumps(pending)
    session.add(worker)
    session.commit()
