"""Shared request helpers for the API routers."""

from __future__ import annotations

from fastapi import HTTPException, Request, status
from sqlmodel import Session, SQLModel

from ..config import Settings
from ..manifest import BlenderManifest


def now(request: Request) -> float:
    return request.app.state.clock()


def settings(request: Request) -> Settings:
    return request.app.state.settings


def manifest(request: Request) -> BlenderManifest:
    return request.app.state.manifest


def get_or_404[T: SQLModel](session: Session, model: type[T], key: str, what: str) -> T:
    row = session.get(model, key)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"unknown {what}")
    return row
