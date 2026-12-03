"""Manage webhooks; send a test notification."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlmodel import Session, select

from blendstead_core.schemas import NOTICE_EVENTS, WebhookCreate, WebhookInfo, WebhookUpdate

from ..auth import require_token
from ..db import get_session
from ..models import Webhook
from .deps import get_or_404, now

router = APIRouter(prefix="/api/webhooks", tags=["notifications"], dependencies=[Depends(require_token)])


def info(h: Webhook) -> WebhookInfo:
    return WebhookInfo(
        id=h.id, name=h.name, url=h.url, kind=h.kind,  # type: ignore[arg-type]
        events=json.loads(h.events_json), has_secret=bool(h.secret), enabled=h.enabled,
        last_status=h.last_status,
        last_sent_at=datetime.fromtimestamp(h.last_sent_at, UTC) if h.last_sent_at else None,
    )


def _check_events(events: list[str]) -> None:
    unknown = sorted(set(events) - set(NOTICE_EVENTS))
    if unknown:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            f"unknown events {unknown}; choose from {list(NOTICE_EVENTS)}")


@router.get("", response_model=list[WebhookInfo])
def list_webhooks(session: Session = Depends(get_session)) -> list[WebhookInfo]:
    return [info(h) for h in session.exec(select(Webhook).order_by(Webhook.created_at))]


@router.post("", response_model=WebhookInfo, status_code=status.HTTP_201_CREATED)
def create_webhook(body: WebhookCreate, request: Request, session: Session = Depends(get_session)) -> WebhookInfo:
    _check_events(body.events)
    hook = Webhook(id=uuid.uuid4().hex, name=body.name, url=body.url, kind=body.kind,
                   events_json=json.dumps(body.events), secret=body.secret or None,
                   enabled=body.enabled, created_at=now(request))
    session.add(hook)
    session.commit()
    return info(hook)


@router.patch("/{hook_id}", response_model=WebhookInfo)
def update_webhook(hook_id: str, body: WebhookUpdate, session: Session = Depends(get_session)) -> WebhookInfo:
    hook = get_or_404(session, Webhook, hook_id, "webhook")
    if body.events is not None:
        _check_events(body.events)
        hook.events_json = json.dumps(body.events)
    for field in ("name", "url", "enabled"):
        if (value := getattr(body, field)) is not None:
            setattr(hook, field, value)
    if body.secret is not None:
        hook.secret = body.secret or None
    session.add(hook)
    session.commit()
    return info(hook)


@router.delete("/{hook_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_webhook(hook_id: str, session: Session = Depends(get_session)) -> None:
    session.delete(get_or_404(session, Webhook, hook_id, "webhook"))
    session.commit()


@router.post("/{hook_id}/test", response_model=WebhookInfo)
async def test_webhook(hook_id: str, request: Request) -> WebhookInfo:
    """Send a test notification right away and report what the receiver answered."""
    from ..notify import Notice

    with Session(request.app.state.engine) as session:
        hook = get_or_404(session, Webhook, hook_id, "webhook")
        session.expunge(hook)
    notifier = request.app.state.notifier
    url = request.app.state.settings.dashboard_url
    await notifier.deliver(Notice("test", "BlendStead test notification",
                                  f"Notifications from {url} reach this webhook.", url), hooks=[hook])
    with Session(request.app.state.engine) as session:
        return info(get_or_404(session, Webhook, hook_id, "webhook"))
