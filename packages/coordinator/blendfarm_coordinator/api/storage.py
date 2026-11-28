"""Disk usage, the retention policy, and running cleanup by hand."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.concurrency import run_in_threadpool
from sqlmodel import Session

from blendfarm_core.schemas import CleanupReport, StorageInfo, StoragePolicy

from ..auth import require_token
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
