"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.concurrency import run_in_threadpool
from sqlmodel import Session

from blendfarm_core import __version__ as core_version

from . import __version__
from .api import blender, jobs, projects, tasks, uploads, workers
from .api import events as events_api
from .api import webhooks as webhooks_api
from .config import Settings
from .blender_cache import BlenderCache, HttpFactory, _default_http
from .db import make_engine
from .events import EventBus, attach
from .web import routes as web
from .manifest import BlenderManifest, Fetcher, default_fetch
from .scheduler import sweep

log = logging.getLogger("blendfarm.coordinator")


def create_app(
    settings: Settings,
    *,
    db_path: str | None = None,
    clock: Callable[[], float] = time.time,
    fetch: Fetcher = default_fetch,
    blender_sources: list[str] | None = None,
    cache_http: HttpFactory = _default_http,
    notify_http=None,
) -> FastAPI:
    """Build the app. ``db_path=":memory:"``, a fake ``clock`` and ``fetch`` are for tests."""

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async def sweeper() -> None:
            while True:
                await asyncio.sleep(settings.sweep_interval_s)
                try:
                    await run_in_threadpool(sweep_once)
                except Exception:  # keep sweeping even if one pass fails
                    log.exception("lease sweep failed")

        app.state.bus.bind(asyncio.get_running_loop())
        background = [asyncio.create_task(sweeper())]
        if settings.notifications:
            background.append(asyncio.create_task(app.state.notifier.run()))
        try:
            yield
        finally:
            for task in background:
                task.cancel()

    app = FastAPI(
        title="BlendFarm Coordinator",
        version=__version__,
        description="Local Blender render farm API.",
        lifespan=lifespan,
    )
    for d in (settings.uploads_dir, settings.projects_dir, settings.results_dir):
        d.mkdir(parents=True, exist_ok=True)
    app.state.settings = settings
    app.state.engine = make_engine(db_path or settings.db_path)
    app.state.clock = clock
    app.state.bus = EventBus()
    app.state.prefetch = set()  # versions someone asked every worker to download
    from .notify import Notifier

    app.state.notifier = Notifier(app, http_factory=notify_http) if notify_http else Notifier(app)
    app.state.blender_cache = BlenderCache(
        settings.blender_cache_dir, enabled=settings.blender_cache, http_factory=cache_http
    )
    attach(app.state.engine, app.state.bus)
    app.state.manifest = BlenderManifest(
        app.state.engine, sources=blender_sources, fetch=fetch, clock=clock
    )

    def sweep_once() -> int:
        with Session(app.state.engine) as session:
            return sweep(session, clock())

    app.state.sweep_once = sweep_once

    @app.get("/api/health", tags=["general"])
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "core_version": core_version}

    for module in (workers, uploads, projects, jobs, tasks, blender, events_api, webhooks_api, web):
        app.include_router(module.router)
    app.mount("/static", StaticFiles(directory=Path(web.__file__).parent / "static"), name="static")
    return app
