"""Blender builds known to the farm."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from blendstead_core.schemas import VERSION_PATTERN, ArchName, BlenderBuild, OSName

from ..auth import require_token
from ..db import get_session
from ..manifest import ManifestError, version_key
from ..models import BlenderRelease
from .deps import manifest

router = APIRouter(prefix="/api/blender", tags=["blender"], dependencies=[Depends(require_token)])


@router.get("/resolve", response_model=BlenderBuild)
async def resolve(
    request: Request,
    version: str = Query(pattern=VERSION_PATTERN),
    os: OSName = Query(),
    arch: ArchName = Query(),
) -> BlenderBuild:
    """Exact build, checksum and download URLs for a version (``4.5`` → newest 4.5.x)."""
    try:
        build = await run_in_threadpool(manifest(request).resolve, version, os, arch)
    except ManifestError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return build.model_copy(update={"urls": request.app.state.blender_cache.urls_for(build)})


@router.get("/cache/{filename}")
def cached_build(filename: str, request: Request) -> FileResponse:
    """A Blender build the coordinator has already downloaded and verified (supports Range)."""
    cache = request.app.state.blender_cache
    try:
        path = cache.path(filename)
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    if not path.is_file() or not (path.parent / f"{filename}.sha256").is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not cached")
    from ..storage import touch

    touch(path)  # least recently used builds are trimmed first
    return FileResponse(path, media_type="application/octet-stream", filename=filename)


class PrefetchRequest(BaseModel):
    version: str = Field(pattern=VERSION_PATTERN)


@router.post("/prefetch")
async def prefetch(body: PrefetchRequest, request: Request) -> dict:
    """Ask every worker to download this Blender version now (``4.5`` = newest 4.5.x)."""
    try:
        exact = await run_in_threadpool(manifest(request).pick_version, body.version)
    except ManifestError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    request.app.state.prefetch.add(exact)
    return {"version": exact}


@router.get("/versions")
def known_versions(session: Session = Depends(get_session)) -> list[dict]:
    """Builds listed so far (the farm reads a series' folder when a project needs it)."""
    rows = session.exec(select(BlenderRelease)).all()
    by_version: dict[str, list[str]] = {}
    for r in rows:
        by_version.setdefault(r.version, []).append(f"{r.os}-{r.arch}")
    return [
        {"version": v, "platforms": sorted(p)}
        for v, p in sorted(by_version.items(), key=lambda kv: version_key(kv[0]), reverse=True)
    ]
