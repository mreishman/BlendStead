"""Server-sent events: one message per changed job, task, worker or project."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from ..auth import require_token

router = APIRouter(prefix="/api", tags=["events"], dependencies=[Depends(require_token)])

KEEPALIVE_S = 15.0


@router.get("/events")
async def events(
    request: Request, max_events: int | None = Query(default=None, ge=1)
) -> StreamingResponse:
    """``text/event-stream``. Event name is the item type; data is ``{type, id, job_id}``.
    ``max_events`` ends the stream after that many events (handy for scripts and tests)."""
    bus = request.app.state.bus

    async def stream():
        async with bus.subscribe() as queue:
            yield "retry: 3000\n: connected\n\n"
            sent = 0
            while True:
                try:
                    ev = await asyncio.wait_for(queue.get(), KEEPALIVE_S)
                except TimeoutError:
                    if await request.is_disconnected():
                        return
                    yield ": keepalive\n\n"
                    continue
                yield f"event: {ev.type}\ndata: {ev.model_dump_json()}\n\n"
                sent += 1
                if max_events and sent >= max_events:
                    return

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
