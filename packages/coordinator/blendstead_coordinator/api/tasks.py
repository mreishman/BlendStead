"""Task detail and the worker side of a task: outputs, complete, fail."""

from __future__ import annotations

import json
import re
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse
from pydantic import ValidationError
from sqlmodel import Session, select

from blendstead_core.paths import replace_path
from blendstead_core.schemas import (
    Inspection,
    OutputInfo,
    ProjectStatus,
    TaskComplete,
    TaskFail,
    TaskInfo,
    TaskKind,
    TaskPayload,
    TaskStatus,
)

from ..auth import require_token
from ..db import get_session
from ..models import Job, Output, Project, Task
from ..thumbs import make_thumbnail
from ..scheduler import complete_task, fail_task, frames_present, task_scene
from ..views import job_scenes, output_info, task_info
from .deps import get_or_404, now, settings

router = APIRouter(prefix="/api/tasks", tags=["tasks"], dependencies=[Depends(require_token)])

OUTPUT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,199}$")
FRAME_RE = re.compile(r"(\d+)\.[A-Za-z0-9]+$")
LOG_TAIL_MAX = 64 * 1024


def _owned_running(session: Session, task_id: str, worker_id: str) -> Task:
    task = get_or_404(session, Task, task_id, "task")
    if task.status != TaskStatus.RUNNING.value or task.worker_id != worker_id:
        raise HTTPException(status.HTTP_409_CONFLICT, "task is not running on this worker")
    return task


def _tail(text: str | None) -> str | None:
    return text[-LOG_TAIL_MAX:] if text else text


@router.get("/{task_id}", response_model=TaskInfo)
def get_task(task_id: str, session: Session = Depends(get_session)) -> TaskInfo:
    return task_info(get_or_404(session, Task, task_id, "task"))


@router.get("/{task_id}/log", response_class=PlainTextResponse)
def get_task_log(task_id: str, session: Session = Depends(get_session)) -> str:
    return get_or_404(session, Task, task_id, "task").log_tail or ""


@router.put("/{task_id}/outputs/{filename}", response_model=OutputInfo)
async def upload_output(
    task_id: str,
    filename: str,
    request: Request,
    worker_id: str = Query(),
    session: Session = Depends(get_session),
) -> OutputInfo:
    def load_task():
        task = _owned_running(session, task_id, worker_id)
        if task.kind == TaskKind.INSPECT.value or not task.job_id:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "inspect tasks have no outputs")
        return task, session.get(Job, task.job_id)

    task, job = await run_in_threadpool(load_task)
    if not OUTPUT_NAME_RE.match(filename):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid output file name")
    payload = TaskPayload.model_validate_json(task.payload_json) if task.payload_json else None
    is_tile = bool(payload and payload.tile)
    is_video = task.kind == TaskKind.ENCODE.value
    m = FRAME_RE.search(filename)
    frame = None if (is_tile or is_video) else (int(m.group(1)) if m else None)
    out_kind = "tile" if is_tile else "video" if is_video else "frame"

    scene = task_scene(task)
    folder = next((s.folder for s in job_scenes(job) if s.name == scene), None) if job else None
    rel = f"{task.job_id}/frames/{folder}/{filename}" if folder else f"{task.job_id}/frames/{filename}"
    dest = settings(request).results_dir / rel
    await run_in_threadpool(dest.parent.mkdir, parents=True, exist_ok=True)
    tmp = dest.with_name(f".{filename}.{uuid.uuid4().hex}.tmp")
    size = 0
    f = await run_in_threadpool(open, tmp, "wb")
    try:
        async for block in request.stream():
            size += len(block)
            await run_in_threadpool(f.write, block)
    finally:
        await run_in_threadpool(f.close)
    await run_in_threadpool(replace_path, tmp, dest)
    thumb_rel = f"{task.job_id}/thumbs/{folder}/{filename}.jpg" if folder else f"{task.job_id}/thumbs/{filename}.jpg"
    has_thumb = await run_in_threadpool(make_thumbnail, dest, settings(request).results_dir / thumb_rel)

    def record_output() -> OutputInfo:
        # Re-uploading a frame (e.g. after a retry) replaces the earlier record.
        out = session.exec(
            select(Output).where(Output.job_id == task.job_id, Output.path == rel)
        ).first()
        if out is None:
            out = Output(
                id=uuid.uuid4().hex, job_id=task.job_id, task_id=task.id, frame=frame,
                filename=filename, path=rel, size=size, kind=out_kind, scene=scene,
                created_at=now(request),
            )
        else:
            out.task_id, out.size, out.created_at = task.id, size, now(request)
        out.thumb_path = thumb_rel if has_thumb else None
        out.copied_at = None
        session.add(out)
        session.commit()
        session.refresh(out)
        if job and job.copy_dir and out_kind in ("frame", "video"):
            request.app.state.copier.submit(out.id)
        return output_info(out)

    return await run_in_threadpool(record_output)


@router.post("/{task_id}/complete", response_model=TaskInfo)
def complete(
    task_id: str, body: TaskComplete, request: Request, session: Session = Depends(get_session)
) -> TaskInfo:
    task = _owned_running(session, task_id, body.worker_id)
    t = now(request)
    log_tail = _tail(body.log_tail)

    if task.kind == TaskKind.INSPECT.value:
        try:
            inspection = Inspection.model_validate(body.inspection or {})
        except ValidationError as exc:
            fail_task(session, task, f"invalid inspection result: {exc.errors()[:3]}", t, log_tail)
        else:
            project = get_or_404(session, Project, task.project_id, "project")
            project.inspection_json = inspection.model_dump_json()
            project.status = ProjectStatus.READY.value
            project.error = None
            session.add(project)
            complete_task(session, task, t, log_tail)
    elif task.kind == TaskKind.ENCODE.value:
        video = session.exec(select(Output).where(Output.task_id == task.id, Output.kind == "video")).first()
        if video is None:
            fail_task(session, task, "finished without uploading the video", t, log_tail)
        else:
            complete_task(session, task, t, log_tail, settings(request).target_task_s)
    elif task.payload_json and TaskPayload.model_validate_json(task.payload_json).tile:
        has_tile = session.exec(
            select(Output).where(Output.task_id == task.id, Output.kind == "tile")
        ).first()
        if has_tile is None:
            fail_task(session, task, "finished without uploading its tile", t, log_tail)
        else:
            complete_task(session, task, t, log_tail, settings(request).target_task_s)
    else:
        frames = json.loads(task.frames_json)
        missing = sorted(set(frames) - frames_present(session, task.job_id or "", frames, task_scene(task)))
        if missing:
            fail_task(session, task, f"finished without frames {missing[:20]}", t, log_tail)
        else:
            complete_task(session, task, t, log_tail, settings(request).target_task_s)
    session.commit()
    session.refresh(task)
    return task_info(task)


@router.post("/{task_id}/fail", response_model=TaskInfo)
def fail(task_id: str, body: TaskFail, request: Request, session: Session = Depends(get_session)) -> TaskInfo:
    task = _owned_running(session, task_id, body.worker_id)
    fail_task(session, task, body.error, now(request), _tail(body.log_tail))
    session.commit()
    session.refresh(task)
    return task_info(task)
