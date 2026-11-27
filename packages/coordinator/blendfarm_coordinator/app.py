"""FastAPI application factory."""

from __future__ import annotations

import time
from collections.abc import Callable

from fastapi import FastAPI

from blendfarm_core import __version__ as core_version

from . import __version__
from .api import workers
from .config import Settings
from .db import make_engine


def create_app(
    settings: Settings,
    *,
    db_path: str | None = None,
    clock: Callable[[], float] = time.time,
) -> FastAPI:
    """Build the app. ``db_path=":memory:"`` and a fake ``clock`` are for tests."""
    app = FastAPI(
        title="BlendFarm Coordinator",
        version=__version__,
        description="Local Blender render farm API.",
    )
    app.state.settings = settings
    app.state.engine = make_engine(db_path or settings.db_path)
    app.state.clock = clock

    @app.get("/api/health", tags=["general"])
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__, "core_version": core_version}

    app.include_router(workers.router)
    return app
