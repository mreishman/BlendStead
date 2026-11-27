"""Shared-token Bearer authentication."""

from __future__ import annotations

import hmac

from fastapi import Header, HTTPException, Request, status


def require_token(request: Request, authorization: str | None = Header(default=None)) -> None:
    expected: str = request.app.state.settings.token
    scheme, _, supplied = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        supplied.strip().encode(), expected.encode()
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing or invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        )
