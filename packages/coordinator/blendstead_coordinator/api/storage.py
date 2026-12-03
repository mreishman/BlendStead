"""Disk usage, the retention policy, and running cleanup by hand."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from sqlmodel import Session

from blendstead_core.schemas import CleanupReport, CopySettings, StorageInfo, StoragePolicy

from ..auth import require_token
from ..copier import check_folder, load_copy_settings, save_copy_settings
from ..db import get_session
from ..storage import save_policy, storage_info
from .deps import now, settings

router = APIRouter(prefix="/api/storage", tags=["storage"], dependencies=[Depends(require_token)])


@router.get("", response_model=StorageInfo)
def get_storage(request: Request, session: Session = Depends(get_session)) -> StorageInfo:
    return storage_info(session, settings(request), request.app.state.cleaner.last)


@router.put("/policy", response_model=StorageInfo)
def set_policy(body: StoragePolicy, request: Request, session: Session = Depends(get_session)) -> StorageInfo:
    """Replace the policy. A missing or null field turns that limit off."""
    save_policy(session, body)
    session.commit()
    return storage_info(session, settings(request), request.app.state.cleaner.last)


@router.post("/cleanup", response_model=CleanupReport)
async def cleanup(request: Request, dry_run: bool = Query(default=False)) -> CleanupReport:
    """Apply the policy now. ``dry_run=true`` lists what would be removed and removes nothing."""
    return await run_in_threadpool(request.app.state.cleaner.run, now(request), dry_run=dry_run)


@router.get("/copy", response_model=CopySettings)
def get_copy(request: Request, session: Session = Depends(get_session)) -> CopySettings:
    """Where finished frames are copied (e.g. a NAS share), and whether new jobs copy by default."""
    return load_copy_settings(session, settings(request))


@router.put("/copy", response_model=CopySettings)
async def set_copy(body: CopySettings, request: Request) -> CopySettings:
    """Set the copy folder. The coordinator checks that it can write there before saving."""
    folder = (body.folder or "").strip() or None
    if folder and (problem := await run_in_threadpool(check_folder, folder)):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, problem)
    value = CopySettings(folder=folder, by_default=body.by_default and bool(folder))
    with Session(request.app.state.engine) as session:
        save_copy_settings(session, value)
        session.commit()
    return value
