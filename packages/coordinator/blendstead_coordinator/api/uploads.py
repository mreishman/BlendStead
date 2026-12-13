"""Chunked, resumable project uploads."""

from __future__ import annotations

import math
import shutil
import uuid
import zipfile
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from sqlmodel import Session, delete, select

from blendstead_core.blendheader import BlendHeaderError, read_header, read_header_from
from blendstead_core.download import sha256_file
from blendstead_core.paths import replace_path
from blendstead_core.safezip import UnsafeArchiveError, check_members, pick_main_blend
from blendstead_core.schemas import ProjectInfo, UploadComplete, UploadCreate, UploadInfo

from ..auth import require_token
from ..db import get_session
from ..models import Project, Upload, UploadChunk
from ..scheduler import start_inspection
from ..views import project_info
from .deps import get_or_404, manifest, now, settings

router = APIRouter(prefix="/api/uploads", tags=["uploads"], dependencies=[Depends(require_token)])


def _part_path(request: Request, upload_id: str) -> Path:
    return settings(request).uploads_dir / upload_id / "data.part"


def _info(session: Session, up: Upload) -> UploadInfo:
    received = session.exec(
        select(UploadChunk.index).where(UploadChunk.upload_id == up.id).order_by(UploadChunk.index)
    ).all()
    return UploadInfo(
        id=up.id, filename=up.filename, size=up.size, chunk_size=up.chunk_size,
        chunk_count=math.ceil(up.size / up.chunk_size), received=list(received),
    )


@router.post("", response_model=UploadInfo)
def create_upload(
    body: UploadCreate, request: Request, session: Session = Depends(get_session)
) -> UploadInfo:
    cfg = settings(request)
    if body.size > cfg.max_upload_bytes:
        raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "upload too large")
    if Path(body.filename).name != body.filename:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "filename must not contain folders")
    up = Upload(
        id=uuid.uuid4().hex,
        filename=body.filename,
        size=body.size,
        chunk_size=cfg.upload_chunk_size,
        sha256=body.sha256.lower() if body.sha256 else None,
        created_at=now(request),
    )
    part = _part_path(request, up.id)
    part.parent.mkdir(parents=True, exist_ok=True)
    with open(part, "wb") as f:
        f.truncate(body.size)
    session.add(up)
    session.commit()
    return _info(session, up)


@router.get("/{upload_id}", response_model=UploadInfo)
def get_upload(upload_id: str, session: Session = Depends(get_session)) -> UploadInfo:
    return _info(session, get_or_404(session, Upload, upload_id, "upload"))


@router.put("/{upload_id}/chunks/{index}", status_code=status.HTTP_204_NO_CONTENT)
async def put_chunk(
    upload_id: str, index: int, request: Request, session: Session = Depends(get_session)
) -> None:
    up = get_or_404(session, Upload, upload_id, "upload")
    count = math.ceil(up.size / up.chunk_size)
    if not 0 <= index < count:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"chunk index must be 0..{count - 1}")
    expected = min(up.chunk_size, up.size - index * up.chunk_size)
    data = await request.body()
    if len(data) != expected:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"chunk {index} must be {expected} bytes, got {len(data)}"
        )

    def write() -> None:
        with open(_part_path(request, upload_id), "r+b") as f:
            f.seek(index * up.chunk_size)
            f.write(data)

    await run_in_threadpool(write)
    if session.get(UploadChunk, (upload_id, index)) is None:
        session.add(UploadChunk(upload_id=upload_id, index=index))
        session.commit()


def _discard(request: Request, session: Session, up: Upload) -> None:
    shutil.rmtree(_part_path(request, up.id).parent, ignore_errors=True)
    session.exec(delete(UploadChunk).where(UploadChunk.upload_id == up.id))  # type: ignore[call-overload]
    session.delete(up)
    session.commit()


@router.post("/{upload_id}/complete", response_model=ProjectInfo)
def complete_upload(
    upload_id: str,
    body: UploadComplete,
    request: Request,
    session: Session = Depends(get_session),
) -> ProjectInfo:
    up = get_or_404(session, Upload, upload_id, "upload")
    info = _info(session, up)
    missing = sorted(set(range(info.chunk_count)) - set(info.received))
    if missing:
        raise HTTPException(status.HTTP_409_CONFLICT, f"missing chunks: {missing[:20]}")
    part = _part_path(request, upload_id)
    sha = sha256_file(part)
    if up.sha256 and sha != up.sha256:
        _discard(request, session, up)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "SHA-256 does not match; upload discarded")

    existing = session.exec(select(Project).where(Project.sha256 == sha)).first()
    if existing:
        _discard(request, session, up)
        return project_info(existing)

    # Work out what was uploaded.
    try:
        if zipfile.is_zipfile(part):
            kind, stored = "zip", "original.zip"
            with zipfile.ZipFile(part) as zf:
                main = pick_main_blend(check_members(zf), body.main_blend)
                with zf.open(main) as f:
                    header = read_header_from(f)  # type: ignore[arg-type]
        else:
            kind, stored, main = "blend", "original.blend", up.filename
            header = read_header(part)
    except (BlendHeaderError, UnsafeArchiveError, ValueError, zipfile.BadZipFile) as exc:
        if body.main_blend is None and "choose main_blend" in str(exc):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        _discard(request, session, up)
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, f"not a usable .blend or .zip: {exc}"
        ) from exc

    dest = settings(request).projects_dir / sha / stored
    dest.parent.mkdir(parents=True, exist_ok=True)
    replace_path(part, dest)
    t = now(request)
    project = Project(
        id=uuid.uuid4().hex,
        sha256=sha,
        filename=up.filename,
        kind=kind,
        main_blend=main,
        stored_name=stored,
        size=up.size,
        blender_series=header.version,
        created_at=t,
    )
    session.add(project)
    _discard(request, session, up)
    start_inspection(session, project, manifest(request), t)
    session.commit()
    session.refresh(project)
    return project_info(project)
