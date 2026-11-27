"""The worker loop: register, then heartbeat and act on commands.

Phase 2 adds task claiming and rendering to this loop.
"""

from __future__ import annotations

import logging
import socket
import time
from collections.abc import Callable

import httpx

from blendfarm_core.client import FarmAPIError, FarmClient
from blendfarm_core.schemas import (
    HeartbeatRequest,
    RegisterRequest,
    WorkerCapabilities,
    WorkerCommand,
)

from . import __version__
from .config import WorkerConfig
from .hardware import cached_blender_versions, collect_capabilities, free_disk_gb

log = logging.getLogger("blendfarm.worker")

MAX_BACKOFF_S = 30.0


class AuthError(RuntimeError):
    """The coordinator rejected our token; retrying will not help."""


class WorkerAgent:
    def __init__(
        self,
        config: WorkerConfig,
        client: FarmClient,
        *,
        capabilities: Callable[[], WorkerCapabilities] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.config = config
        self.client = client
        self._capabilities = capabilities or (
            lambda: collect_capabilities(config.state_dir, config.blender_dir)
        )
        self._sleep = sleep
        self.worker_id: str | None = config.load_worker_id()
        self.interval_s: float = 10.0
        self.draining = False
        self.stopped = False

    # --- protocol steps ---
    def register(self) -> str:
        resp = self.client.register(
            RegisterRequest(
                worker_id=self.worker_id,
                name=self.config.name,
                hostname=socket.gethostname(),
                agent_version=__version__,
                capabilities=self._capabilities(),
            )
        )
        if resp.worker_id != self.worker_id:
            self.config.save_worker_id(resp.worker_id)
        self.worker_id = resp.worker_id
        self.interval_s = resp.heartbeat_interval_s
        log.info("registered as %s (%s)", self.config.name, self.worker_id)
        return resp.worker_id

    def heartbeat(self) -> list[WorkerCommand]:
        assert self.worker_id is not None
        try:
            resp = self.client.heartbeat(
                self.worker_id,
                HeartbeatRequest(
                    status="idle",
                    free_disk_gb=free_disk_gb(self.config.state_dir),
                    blender_versions=cached_blender_versions(self.config.blender_dir),
                ),
            )
        except FarmAPIError as exc:
            if exc.status_code == 404:
                # The coordinator forgot us (e.g. database reset): register again.
                log.warning("coordinator does not know this worker; registering again")
                self.register()
                return []
            raise
        self.interval_s = resp.heartbeat_interval_s
        for command in resp.commands:
            self.handle(command)
        return resp.commands

    def handle(self, command: WorkerCommand) -> None:
        if command is WorkerCommand.SHUTDOWN:
            log.info("shutdown requested by coordinator")
            self.stopped = True
        elif command is WorkerCommand.DRAIN:
            if not self.draining:
                log.info("draining: will finish current work and take no new tasks")
            self.draining = True
        elif command is WorkerCommand.PURGE_CACHE:
            log.info("purge-cache requested (cache management arrives in phase 2)")
        elif command is WorkerCommand.CANCEL:
            log.info("cancel requested (no task running)")

    # --- main loop ---
    def _call(self, fn: Callable[[], object]) -> bool:
        """Run one protocol call; return False after a recoverable network/server error."""
        try:
            fn()
            return True
        except FarmAPIError as exc:
            if exc.status_code in (401, 403):
                raise AuthError("coordinator rejected the token; check BLENDFARM_TOKEN") from exc
            log.warning("coordinator error: %s", exc)
        except httpx.HTTPError as exc:
            log.warning("cannot reach coordinator at %s: %s", self.config.coordinator_url, exc)
        return False

    def run_forever(self) -> None:
        backoff = 1.0
        registered = False
        while not self.stopped:
            ok = self._call(self.heartbeat if registered else self.register)
            if ok:
                registered = True
                backoff = 1.0
                if not self.stopped:
                    self._sleep(self.interval_s)
            else:
                self._sleep(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF_S)
        log.info("worker stopped")
