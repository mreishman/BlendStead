"""Render jobs: submit, inspect progress, download results."""

from __future__ import annotations

import json
import re
import uuid
import zipfile
from collections.abc import Iterator
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, StreamingResponse
from sqlmodel import Session, select

from blendstead_core.frames import chunk, frame_list
from blendstead_core.schemas import (
    VIDEO_SOURCE_FORMATS,
    Inspection,
    JobScene,
    SceneDetails,
    scene_folder,
    JobAction,
    JobCreate,
    JobInfo,
    JobStatus,
    JobUpdate,
    OutputInfo,
    ProjectStatus,
    RenderSettings,
    TaskInfo,
    TaskKind,
    TaskPayload,
    engine_family,
)

from ..auth import require_token
from ..copier import load_copy_settings, relative_name, subfolder
from ..db import get_session
from ..manifest import ManifestError
from ..models import Job, Output, Project, Task
from ..scheduler import (
    IN_QUEUE,
    cancel_job,
    delete_job,
    move_job,
    new_task,
    pause_job,
    resume_job,
    retry_failed,
    set_keep,
    set_priority,
)
from ..tiles import parse_grid, render_size, split
from ..views import job_info, output_info, task_info
from .deps import get_or_404, manifest, now, settings

router = APIRouter(prefix="/api/jobs", tags=["jobs"], dependencies=[Depends(require_token)])


def _unprocessable(message: str) -> HTTPException:
    return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, message)


def plan_scenes(body: JobCreate, insp: Inspection) -> tuple[list[tuple[SceneDetails, JobScene]], bool]:
    """The scenes to render with their frame ranges, and whether scenes were named at all."""
    if body.all_scenes:
        names = [d.name for d in insp.scene_details] or [insp.scene]
    elif body.scenes:
        names = list(dict.fromkeys(body.scenes))
    else:
        names = [insp.scene]
    named = bool(body.all_scenes or body.scenes)
    available = insp.scenes or [insp.scene]
    unknown = [n for n in names if n not in available]
    if unknown:
        raise _unprocessable(f"no scene named {unknown[0]!r} in this file; it has {', '.join(available)}")
    plans, folders = [], set()
    for name in names:
        d = insp.details(name)
        if d is None:
            if name != insp.scene:
                raise _unprocessable(
                    f"this project was checked before scenes were listed; check it again to render {name!r}")
            d = SceneDetails(name=insp.scene, engine=insp.engine, frame_start=insp.frame_start,
                             frame_end=insp.frame_end, frame_step=insp.frame_step, frame_current=insp.frame_current,
                             fps=insp.fps, resolution_x=insp.resolution_x, resolution_y=insp.resolution_y,
                             resolution_percentage=insp.resolution_percentage, samples=insp.samples,
                             output_format=insp.output_format, camera=insp.camera, uses_compositor=insp.uses_compositor)
        if named and d.camera is None:
            raise _unprocessable(f"scene {name!r} has no camera, so Blender cannot render it")
        start = body.frame_start if body.frame_start is not None else d.frame_start
        end = body.frame_end if body.frame_end is not None else d.frame_end
        folder = None
        if len(names) > 1:
            folder = base = scene_folder(name)
            n = 2
            while folder.lower() in folders:
                folder, n = f"{base} {n}", n + 1
            folders.add(folder.lower())
        try:
            total = len(frame_list(start, end, body.frame_step))
        except ValueError as exc:
            raise _unprocessable(f"scene {name!r}: {exc}") from exc
        plans.append((d, JobScene(name=name, folder=folder, frame_start=start, frame_end=end,
                                  frame_step=body.frame_step, engine=body.engine or engine_family(d.engine),
                                  fps=d.fps, frames_total=total)))
    return plans, named


def effective_format(fmt: str, scene_format: str) -> str:
    """What a scene's frames are saved as: the job's format, or the scene's own for SCENE."""
    if fmt != "SCENE":
        return fmt
    return scene_format if scene_format in ("PNG", "JPEG", "TIFF", "WEBP", "OPEN_EXR", "OPEN_EXR_MULTILAYER") else "PNG"


@router.post("", response_model=JobInfo, status_code=status.HTTP_201_CREATED)
def create_job(body: JobCreate, request: Request, session: Session = Depends(get_session)) -> JobInfo:
    project = get_or_404(session, Project, body.project_id, "project")
    if project.status != ProjectStatus.READY.value or not project.inspection_json:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"project is {project.status}" + (f": {project.error}" if project.error else ""),
        )
    insp = Inspection.model_validate_json(project.inspection_json)
    plans, named = plan_scenes(body, insp)
    if body.image and (problems := body.image.problems(body.output_format)):
        raise _unprocessable("; ".join(problems))

    tiles = []
    if body.tiles:
        if len(plans) > 1:
            raise _unprocessable("a tiled still renders one scene; choose a single scene")
        d, plan = plans[0]
        frame = body.frame if body.frame is not None else (
            d.frame_current if d.frame_current is not None else d.frame_start)
        plan.frame_start = plan.frame_end = frame
        plan.frame_step, plan.frames_total = 1, 1
        pct = body.resolution_pct or d.resolution_percentage
        try:
            rows, cols = parse_grid(body.tiles)
            tiles = split(*render_size(d.resolution_x, d.resolution_y, pct), rows, cols, body.tile_margin_px)
        except ValueError as exc:
            raise _unprocessable(str(exc)) from exc
        if plan.engine != "CYCLES":
            raise _unprocessable(
                f"tiles need Cycles; this job renders with {plan.engine or d.engine}. "
                "EEVEE effects such as bloom and reflections would show seams between tiles.")

    if body.blender_version:
        try:
            version = manifest(request).pick_version(body.blender_version)
        except ManifestError as exc:
            raise _unprocessable(str(exc)) from exc
    else:
        version = project.blender_version or ""

    if body.make_video:
        if tiles or any(p.frames_total < 2 for _, p in plans):
            raise _unprocessable("a video needs an animation of 2 or more frames in every scene")
        for d, p in plans:
            fmt = effective_format(body.output_format, d.output_format)
            if fmt not in VIDEO_SOURCE_FORMATS:
                raise _unprocessable(
                    f"a video needs PNG, JPEG, TIFF or WebP frames; scene {p.name!r} would save {fmt} "
                    "(EXR is linear light, not display-ready)")

    t = now(request)
    job_id = uuid.uuid4().hex
    first = plans[0][1]
    multi = len(plans) > 1
    if body.name:
        name = body.name
    elif tiles:
        name = f"{project.filename} frame {first.frame_start}, {body.tiles} tiles"
    elif multi:
        name = f"{project.filename}, {len(plans)} scenes"
    else:
        name = f"{project.filename} {first.frame_start}-{first.frame_end}"

    copy_dir = None
    copy = load_copy_settings(session, settings(request))
    if body.copy_frames if body.copy_frames is not None else copy.by_default:
        if not copy.folder:
            raise _unprocessable("set a copy folder on the Storage page (or BLENDSTEAD_COPY_DIR) before copying frames")
        copy_dir = str(Path(copy.folder) / subfolder(body.copy_subfolder, name, job_id))

    adaptive = body.chunk_size is None and not tiles
    chunk_size = 1 if tiles else (body.chunk_size or 5)
    job = Job(
        id=job_id,
        project_id=project.id,
        name=name,
        priority=body.priority,
        blender_version=version,
        frame_start=min(p.frame_start for _, p in plans),
        frame_end=max(p.frame_end for _, p in plans),
        frame_step=1 if tiles else body.frame_step,
        chunk_size=chunk_size,
        settings_json=RenderSettings(cycles_device=body.cycles_device, worker_os=body.worker_os, engine=body.engine, output_format=body.output_format, image=body.image,
                                     samples=body.samples, resolution_pct=body.resolution_pct,
                                     allow_scripts=body.allow_scripts).model_dump_json(),
        engine=first.engine,
        mode="tiled" if tiles else "animation",
        adaptive_chunks=adaptive,
        make_video=body.make_video,
        tile_rows=len({tl.row for tl in tiles}),
        tile_cols=len({tl.col for tl in tiles}),
        max_attempts=body.max_attempts,
        scenes_json=json.dumps([p.model_dump() for _, p in plans]) if named else "[]",
        copy_dir=copy_dir,
        created_at=t,
    )
    session.add(job)

    index = 0
    encodes = []
    for _d, plan in plans:
        render_settings = RenderSettings(
            cycles_device=body.cycles_device, worker_os=body.worker_os, engine=body.engine, output_format=body.output_format, image=body.image, samples=body.samples,
            resolution_pct=body.resolution_pct, allow_scripts=body.allow_scripts,
            scene=plan.name if named else None,
        )
        common = dict(project_id=project.id, job_id=job.id, blender_version=version, settings=render_settings,
                      max_attempts=body.max_attempts, engine=plan.engine, now=t)
        frames = frame_list(plan.frame_start, plan.frame_end, plan.frame_step)
        if tiles:
            for i, tile in enumerate(tiles):
                session.add(new_task(kind=TaskKind.RENDER, index=i, frames=frames,
                                     payload_json=TaskPayload(tile=tile, frame=plan.frame_start).model_dump_json(),
                                     **common))
            session.add(new_task(kind=TaskKind.MERGE, index=len(tiles), frames=frames,
                                 payload_json=TaskPayload(frame=plan.frame_start).model_dump_json(), **common))
            break
        for frames_chunk in chunk(frames, chunk_size):
            session.add(new_task(kind=TaskKind.RENDER, index=index, frames=frames_chunk, **common))
            index += 1
        if body.make_video:
            encodes.append((frames, common, TaskPayload(fps=plan.fps, folder=plan.folder)))
    for frames, common, payload in encodes:  # after every render task
        session.add(new_task(kind=TaskKind.ENCODE, index=index, frames=frames,
                             payload_json=payload.model_dump_json(), **common))
        index += 1
    session.commit()
    session.refresh(job)
    return job_info(session, job)


@router.get("", response_model=list[JobInfo])
def list_jobs(
    session: Session = Depends(get_session),
    status_: JobStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=500),
) -> list[JobInfo]:
    query = select(Job).order_by(Job.created_at.desc()).limit(limit)  # type: ignore[attr-defined]
    if status_:
        query = query.where(Job.status == status_.value)
    return [job_info(session, j) for j in session.exec(query)]


@router.get("/{job_id}", response_model=JobInfo)
def get_job(job_id: str, session: Session = Depends(get_session)) -> JobInfo:
    return job_info(session, get_or_404(session, Job, job_id, "job"))


def _in_queue(session: Session, job_id: str) -> Job:
    job = get_or_404(session, Job, job_id, "job")
    if job.status not in IN_QUEUE:
        raise HTTPException(status.HTTP_409_CONFLICT, f"{job.name!r} is {job.status}, so it is no longer in the queue")
    return job


@router.patch("/{job_id}", response_model=JobInfo)
def update_job(job_id: str, body: JobUpdate, session: Session = Depends(get_session)) -> JobInfo:
    """Change an unfinished job's priority, or move it right before or after another job."""
    job = _in_queue(session, job_id)
    if body.priority is not None:
        set_priority(session, job, body.priority)
    else:
        anchor = _in_queue(session, body.before or body.after or "")
        if anchor.id == job.id:
            raise _unprocessable("a job cannot be moved next to itself")
        move_job(session, job, anchor, after=body.after is not None)
    session.commit()
    session.refresh(job)
    return job_info(session, job)


@router.post("/{job_id}/{action}", response_model=JobInfo)
def control_job(
    job_id: str, action: JobAction, request: Request, session: Session = Depends(get_session)
) -> JobInfo:
    job = get_or_404(session, Job, job_id, "job")
    t = now(request)
    if action is JobAction.COPY_AGAIN:
        copy = load_copy_settings(session, settings(request))
        if not job.copy_dir:
            if not copy.folder:
                raise _unprocessable("set a copy folder on the Storage page first")
            job.copy_dir = str(Path(copy.folder) / subfolder(None, job.name, job.id))
        job.copy_error = None
        session.add(job)
        session.commit()
        request.app.state.copier.copy_all(job.id)
        session.refresh(job)
        return job_info(session, job)
    {
        JobAction.PAUSE: pause_job,
        JobAction.RESUME: resume_job,
        JobAction.CANCEL: cancel_job,
        JobAction.RETRY_FAILED: retry_failed,
        JobAction.KEEP: set_keep(True),
        JobAction.UNKEEP: set_keep(False),
    }[action](session, job, t)
    session.commit()
    session.refresh(job)
    return job_info(session, job)


@router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_job(job_id: str, request: Request, session: Session = Depends(get_session)) -> None:
    """Delete the job, its tasks and its result files. Running tasks are told to stop."""
    job = get_or_404(session, Job, job_id, "job")
    delete_job(session, job, settings(request).results_dir)
    session.commit()


@router.get("/{job_id}/tasks", response_model=list[TaskInfo])
def list_job_tasks(job_id: str, session: Session = Depends(get_session)) -> list[TaskInfo]:
    get_or_404(session, Job, job_id, "job")
    rows = session.exec(select(Task).where(Task.job_id == job_id).order_by(Task.index))
    return [task_info(t) for t in rows]


def _outputs(session: Session, job_id: str, kind: str | None = None) -> list[Output]:
    query = select(Output).where(Output.job_id == job_id)
    if kind:  # frame | tile | video
        query = query.where(Output.kind == kind)
    return list(session.exec(query.order_by(Output.frame, Output.filename)))


@router.get("/{job_id}/outputs", response_model=list[OutputInfo])
def list_outputs(job_id: str, session: Session = Depends(get_session)) -> list[OutputInfo]:
    get_or_404(session, Job, job_id, "job")
    return [output_info(o) for o in _outputs(session, job_id)]


@router.get("/{job_id}/outputs/{output_id}")
def download_output(
    job_id: str, output_id: str, request: Request, session: Session = Depends(get_session)
) -> FileResponse:
    out = get_or_404(session, Output, output_id, "output")
    if out.job_id != job_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown output")
    return FileResponse(settings(request).results_dir / out.path, filename=out.filename)


@router.get("/{job_id}/outputs/{output_id}/thumb")
def output_thumb(
    job_id: str, output_id: str, request: Request, session: Session = Depends(get_session)
) -> FileResponse:
    out = get_or_404(session, Output, output_id, "output")
    if out.job_id != job_id or not out.thumb_path:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no thumbnail")
    return FileResponse(
        settings(request).results_dir / out.thumb_path,
        media_type="image/jpeg",
        headers={"Cache-Control": "private, max-age=3600"},
    )


class _ZipSink:
    """Write-only, unseekable buffer so zipfile streams with data descriptors."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.pos = 0

    def write(self, data: bytes) -> int:
        self.buf += data
        self.pos += len(data)
        return len(data)

    def tell(self) -> int:
        return self.pos

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        data = bytes(self.buf)
        self.buf.clear()
        return data


def iter_zip(files: list[tuple[Path, str]]) -> Iterator[bytes]:
    sink = _ZipSink()
    with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:  # type: ignore[arg-type]
        for path, arcname in files:
            info = zipfile.ZipInfo.from_file(path, arcname)
            with open(path, "rb") as src, zf.open(info, "w", force_zip64=True) as dst:
                while block := src.read(1024 * 1024):
                    dst.write(block)
                    if len(sink.buf) >= 1024 * 1024:
                        yield sink.take()
            if sink.buf:
                yield sink.take()
    if sink.buf:
        yield sink.take()


@router.get("/{job_id}/download.zip")
def download_zip(job_id: str, request: Request, session: Session = Depends(get_session)) -> StreamingResponse:
    job = get_or_404(session, Job, job_id, "job")
    outputs = _outputs(session, job_id, kind="frame")  # tiles are an intermediate
    if not outputs:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no outputs yet")
    root = settings(request).results_dir
    files = [(root / o.path, relative_name(o)) for o in outputs]
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", job.name).strip("_") or job.id
    return StreamingResponse(
        iter_zip(files),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{safe_name}.zip"'},
    )
