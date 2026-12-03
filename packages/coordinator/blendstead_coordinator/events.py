"""Change notifications for the live dashboard and other SSE clients.

Every database transaction records which jobs, tasks, workers and projects it
touched; after it commits, one FarmEvent per item goes to each subscriber.
Clients then re-read whatever they display. Events carry only ids, so a missed
event never leaves a client with wrong data, only briefly stale data.
"""

from __future__ import annotations

import asyncio
import contextlib
import weakref
from collections.abc import AsyncIterator

from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session as OrmSession

from blendstead_core.schemas import FarmEvent

_KEY = "blendstead_events"
_buses: weakref.WeakKeyDictionary[Engine, EventBus] = weakref.WeakKeyDictionary()


class EventBus:
    def __init__(self, queue_size: int = 1000):
        self._subscribers: set[asyncio.Queue[FarmEvent]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue_size = queue_size

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def publish(self, events: list[FarmEvent]) -> None:
        """Safe to call from any thread."""
        if self._loop is None or self._loop.is_closed() or not events:
            return
        try:
            self._loop.call_soon_threadsafe(self._fanout, events)
        except RuntimeError:  # loop shutting down
            pass

    def _fanout(self, events: list[FarmEvent]) -> None:
        for queue in list(self._subscribers):
            for ev in events:
                if queue.full():  # a stalled client loses old events, not new ones
                    queue.get_nowait()
                queue.put_nowait(ev)

    @contextlib.asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[FarmEvent]]:
        queue: asyncio.Queue[FarmEvent] = asyncio.Queue(self._queue_size)
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)


def attach(engine: Engine, bus: EventBus) -> None:
    _buses[engine] = bus


def mark(session: OrmSession, kind: str, item_id: str, job_id: str | None = None) -> None:
    """Record a change that does not go through the ORM (bulk UPDATE/DELETE)."""
    session.info.setdefault(_KEY, set()).add((kind, item_id, job_id))
    if job_id and kind != "job":
        session.info[_KEY].add(("job", job_id, job_id))


def _describe(obj: object) -> list[tuple[str, str, str | None]]:
    from .models import Job, Output, Project, Task, Worker

    if isinstance(obj, Worker):
        return [("worker", obj.id, None)]
    if isinstance(obj, Job):
        return [("job", obj.id, obj.id)]
    if isinstance(obj, Task):
        out = [("task", obj.id, obj.job_id)]
        if obj.job_id:
            out.append(("job", obj.job_id, obj.job_id))
        else:
            out.append(("project", obj.project_id, None))
        return out
    if isinstance(obj, Project):
        return [("project", obj.id, None)]
    if isinstance(obj, Output):
        return [("job", obj.job_id, obj.job_id)]
    return []


@event.listens_for(OrmSession, "after_flush")
def _collect(session: OrmSession, _flush_context: object) -> None:
    changed = session.info.setdefault(_KEY, set())
    for obj in (*session.new, *session.dirty, *session.deleted):
        changed.update(_describe(obj))


@event.listens_for(OrmSession, "after_commit")
def _publish(session: OrmSession) -> None:
    changed = session.info.pop(_KEY, None)
    if not changed:
        return
    bind = session.get_bind()
    bus = _buses.get(getattr(bind, "engine", bind))  # type: ignore[arg-type]
    if bus is not None:
        bus.publish([FarmEvent(type=k, id=i, job_id=j) for k, i, j in sorted(changed, key=str)])


@event.listens_for(OrmSession, "after_rollback")
def _discard(session: OrmSession) -> None:
    session.info.pop(_KEY, None)
