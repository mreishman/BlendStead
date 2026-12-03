"""Uploaded projects."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from sqlmodel import Session, select

from blendstead_core.schemas import ProjectInfo, TaskKind, TaskStatus

from ..auth import require_token
from ..db import get_session
from ..models import Project, Task
from ..scheduler import start_inspection
from ..views import project_info
from .deps import get_or_404, manifest, now, settings

router = APIRouter(prefix="/api/projects", tags=["projects"], dependencies=[Depends(require_token)])


@router.get("", response_model=list[ProjectInfo])
def list_projects(session: Session = Depends(get_session)) -> list[ProjectInfo]:
    rows = session.exec(select(Project).order_by(Project.created_at.desc())).all()  # type: ignore[attr-defined]
    return [project_info(p) for p in rows]


@router.get("/{project_id}", response_model=ProjectInfo)
def get_project(project_id: str, session: Session = Depends(get_session)) -> ProjectInfo:
    return project_info(get_or_404(session, Project, project_id, "project"))


@router.post("/{project_id}/inspect", response_model=ProjectInfo)
def reinspect(
    project_id: str, request: Request, session: Session = Depends(get_session)
) -> ProjectInfo:
    project = get_or_404(session, Project, project_id, "project")
    active = session.exec(
        select(Task).where(
            Task.project_id == project_id,
            Task.kind == TaskKind.INSPECT.value,
            Task.status.in_([TaskStatus.QUEUED.value, TaskStatus.RUNNING.value]),  # type: ignore[attr-defined]
        )
    ).first()
    if active:
        raise HTTPException(status.HTTP_409_CONFLICT, "inspection already in progress")
    project.inspection_json = None
    start_inspection(session, project, manifest(request), now(request))
    session.commit()
    session.refresh(project)
    return project_info(project)


@router.get("/{project_id}/archive")
def download_archive(
    project_id: str, request: Request, session: Session = Depends(get_session)
) -> FileResponse:
    """The original upload (.blend or .zip). Supports HTTP Range for resuming."""
    project = get_or_404(session, Project, project_id, "project")
    path = settings(request).projects_dir / project.sha256 / project.stored_name
    if not path.exists():
        raise HTTPException(status.HTTP_410_GONE, "project file has been removed")
    return FileResponse(path, filename=project.filename, media_type="application/octet-stream")
