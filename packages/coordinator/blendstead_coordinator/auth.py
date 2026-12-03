"""Shared-token authentication: Bearer header (API clients) or cookie (dashboard)."""

from __future__ import annotations

import hmac

from fastapi import Header, HTTPException, Request, status

COOKIE = "bf_token"


def token_ok(request: Request, supplied: str | None) -> bool:
    expected: str = request.app.state.settings.token
    return bool(supplied) and hmac.compare_digest(supplied.strip().encode(), expected.encode())


def require_token(request: Request, authorization: str | None = Header(default=None)) -> None:
    scheme, _, supplied = (authorization or "").partition(" ")
    if scheme.lower() == "bearer" and token_ok(request, supplied):
        return
    if token_ok(request, request.cookies.get(COOKIE)):
        return
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="missing or invalid token",
        headers={"WWW-Authenticate": "Bearer"},
    )
