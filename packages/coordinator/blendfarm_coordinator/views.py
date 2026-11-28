"""Convert database rows to API models."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlmodel import Session, func, select

from blendfarm_core.frames import frame_list
from blendfarm_core.schemas import (
    AssignedProject,
    Inspection,
    JobInfo,
    JobStatus,
    OutputInfo,
    ProjectInfo,
    ProjectStatus,
    RenderSettings,
    TaskInfo,
    TaskKind,
    TaskStatus,
)

from .models import Job, Output, Project, Task


def ts(value: float | None) -> datetime | None:
    return datetime.fromtimestamp(value, UTC) if value is not None else None


def project_info(p: Project) -> ProjectInfo:
    return ProjectInfo(
        id=p.id,
        sha256=p.sha256,
        filename=p.filename,
        kind=p.kind,  # type: ignore[arg-type]
        main_blend=p.main_blend,
        size=p.size,
        blender_series=p.blender_series,
        blender_version=p.blender_version,
        status=ProjectStatus(p.status),
        error=p.error,
        inspection=Inspection.model_validate_json(p.inspection_json) if p.inspection_json else None,
        created_at=ts(p.created_at),  # type: ignore[arg-type]
    )


def assigned_project(p: Project) -> AssignedProject:
    return AssignedProject(
        id=p.id, sha256=p.sha256, filename=p.filename, kind=p.kind,  # type: ignore[arg-type]
        main_blend=p.main_blend, size=p.size,
    )


def task_info(t: Task) -> TaskInfo:
    return TaskInfo(
        id=t.id,
        kind=TaskKind(t.kind),
        job_id=t.job_id,
        project_id=t.project_id,
        index=t.index,
        frames=json.loads(t.frames_json),
        blender_version=t.blender_version,
        engine=t.engine,  # type: ignore[arg-type]
        status=TaskStatus(t.status),
        worker_id=t.worker_id,
        attempts=t.attempts,
        max_attempts=t.max_attempts,
        progress=t.progress,
        error=t.error,
        started_at=ts(t.started_at),
        finished_at=ts(t.finished_at),
    )


def job_info(session: Session, j: Job) -> JobInfo:
    project = session.get(Project, j.project_id)
    counts = {s.value: 0 for s in TaskStatus}
    for status, n in session.exec(
        select(Task.status, func.count()).where(Task.job_id == j.id).group_by(Task.status)
    ):
        counts[status] = n
    frames_total = len(frame_list(j.frame_start, j.frame_end, j.frame_step))
    frames_done = session.exec(
        select(func.count(func.distinct(Output.frame))).where(Output.job_id == j.id, Output.kind == "frame")
    ).one()
    tiles_done = 0
    if j.mode == "tiled":
        tiles_done = session.exec(
            select(func.count()).where(Output.job_id == j.id, Output.kind == "tile")
        ).one()
        tiles_total = j.tile_rows * j.tile_cols
        progress = (tiles_done + frames_done) / (tiles_total + 1)
    else:
        progress = frames_done / frames_total if frames_total else 0.0
    return JobInfo(
        id=j.id,
        project_id=j.project_id,
        project_filename=project.filename if project else "?",
        name=j.name,
        status=JobStatus(j.status),
        priority=j.priority,
        blender_version=j.blender_version,
        engine=j.engine,  # type: ignore[arg-type]
        mode=j.mode,  # type: ignore[arg-type]
        adaptive_chunks=j.adaptive_chunks,
        make_video=j.make_video,
        video_output_id=session.exec(
            select(Output.id).where(Output.job_id == j.id, Output.kind == "video")
        ).first(),
        tile_rows=j.tile_rows,
        tile_cols=j.tile_cols,
        tiles_done=tiles_done,
        frame_start=j.frame_start,
        frame_end=j.frame_end,
        frame_step=j.frame_step,
        chunk_size=j.chunk_size,
        settings=RenderSettings.model_validate_json(j.settings_json),
        tasks=counts,
        frames_total=frames_total,
        frames_done=frames_done,
        progress=round(progress, 4),
        error=j.error,
        keep=j.keep,
        created_at=ts(j.created_at),  # type: ignore[arg-type]
        started_at=ts(j.started_at),
        finished_at=ts(j.finished_at),
    )


def output_info(o: Output) -> OutputInfo:
    return OutputInfo(
        id=o.id, task_id=o.task_id, frame=o.frame, filename=o.filename, size=o.size,
        kind=o.kind,  # type: ignore[arg-type]
        has_thumb=o.thumb_path is not None,
        created_at=ts(o.created_at),  # type: ignore[arg-type]
    )
