"""The worker loop.

Main thread: register → claim a task (long-poll) → prepare Blender and the
project → run Blender → upload frames → report. A heartbeat thread runs the
whole time, renewing the task lease and picking up commands (cancel, drain,
shutdown) from the coordinator.
"""

from __future__ import annotations

import logging
import shutil
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path

import httpx

from blendfarm_core.client import FarmAPIError, FarmClient
from blendfarm_core.schemas import (
    HeartbeatRequest,
    ProbeResult,
    RegisterRequest,
    TaskAssignment,
    TaskComplete,
    TaskFail,
    TaskKind,
    WorkerCapabilities,
    WorkerCommand,
)

from . import __version__
from .blender_manager import BlenderManager, installed_versions
from .probe import ENGINES, ensure_probe
from .config import WorkerConfig
from .hardware import arch_name, collect_capabilities, free_disk_gb, os_name
from .project_cache import ProjectCache
from .runner import BlenderExecutor, BlenderFailed, TaskCancelled

log = logging.getLogger("blendfarm.worker")

MAX_BACKOFF_S = 30.0


class AuthError(RuntimeError):
    """The coordinator rejected our token; retrying will not help."""


class EngineUnavailable(RuntimeError):
    """The task needs an engine that failed this worker's capability probe."""


Prober = Callable[[list[str], str], tuple[ProbeResult, bool]]


class WorkerAgent:
    def __init__(
        self,
        config: WorkerConfig,
        client: FarmClient,
        *,
        capabilities: Callable[[], WorkerCapabilities] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        blender: BlenderManager | None = None,
        projects: ProjectCache | None = None,
        executor: BlenderExecutor | None = None,
        claim_wait_s: float = 25.0,
        prober: Prober | None = None,
    ):
        self.config = config
        self.client = client
        self._capabilities = capabilities or (
            lambda: collect_capabilities(config.state_dir, config.blender_dir)
        )
        self._sleep = sleep
        self.blender = blender or BlenderManager(config.blender_dir, client, os_name(), arch_name())
        self.projects = projects or ProjectCache(config.state_dir / "projects", client)
        self.executor = executor or BlenderExecutor()
        self.claim_wait_s = claim_wait_s
        self._prober: Prober = prober or (
            lambda cmd, version: ensure_probe(cmd, config.blender_dir, version, os_name())
        )
        self.probes: dict[str, ProbeResult] = {}
        self._pending_probe: ProbeResult | None = None  # sent with the next heartbeat

        self.worker_id: str | None = config.load_worker_id()
        self.interval_s: float = 10.0
        self.draining = False
        self.stopped = False
        self.current_task_id: str | None = None
        self.progress: float | None = None
        self.cancel_event = threading.Event()
        self._wake = threading.Event()  # interrupts the heartbeat wait on shutdown

    # ------------------------------------------------------------------ protocol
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
        task_id = self.current_task_id
        try:
            resp = self.client.heartbeat(
                self.worker_id,
                HeartbeatRequest(
                    status="busy" if task_id else "idle",
                    task_id=task_id,
                    progress=self.progress if task_id else None,
                    free_disk_gb=free_disk_gb(self.config.state_dir),
                    blender_versions=installed_versions(self.config.blender_dir),
                    probe=self._pending_probe,
                ),
            )
        except FarmAPIError as exc:
            if exc.status_code == 404:
                log.warning("coordinator does not know this worker; registering again")
                self.register()
                return []
            raise
        self.interval_s = resp.heartbeat_interval_s
        self._pending_probe = None
        for command in resp.commands:
            self.handle(command)
        return resp.commands

    def handle(self, command: WorkerCommand) -> None:
        if command is WorkerCommand.SHUTDOWN:
            log.info("shutdown requested by coordinator")
            self.stopped = True
            self.cancel_event.set()
            self._wake.set()
        elif command is WorkerCommand.DRAIN:
            if not self.draining:
                log.info("draining: will finish current work and take no new tasks")
            self.draining = True
        elif command is WorkerCommand.PURGE_CACHE:
            log.info("purge-cache requested (not implemented yet)")
        elif command is WorkerCommand.CANCEL:
            if self.current_task_id:
                log.info("coordinator cancelled task %s", self.current_task_id)
                self.cancel_event.set()

    # ------------------------------------------------------------------ probe
    def probe(self, version: str, blender_cmd: list[str]) -> ProbeResult:
        if version not in self.probes:
            try:
                result, fresh = self._prober(blender_cmd, version)
            except Exception as exc:
                # Not knowing is no reason to refuse work: try every engine, report nothing.
                log.exception("capability probe failed")
                return ProbeResult(
                    blender_version=version, engines=list(ENGINES), errors={"probe": str(exc)}
                )
            self.probes[version] = result
            if fresh or self._pending_probe is None:
                self._pending_probe = result
        return self.probes[version]

    def probe_installed(self) -> None:
        """At startup: probe the newest installed Blender so the coordinator knows our engines."""
        versions = installed_versions(self.config.blender_dir)
        installed = getattr(self.blender, "installed", None)
        if not versions or installed is None:
            return
        newest = max(versions, key=lambda v: tuple(int(p) for p in v.split(".")))
        if cmd := installed(newest):
            try:
                self.probe(newest, cmd)
            except Exception:
                log.exception("capability probe failed")

    # ------------------------------------------------------------------ tasks
    def run_task(self, a: TaskAssignment) -> None:
        task = a.task
        workdir = self.config.state_dir / "tasks" / task.id
        workdir.mkdir(parents=True, exist_ok=True)
        self.cancel_event.clear()
        self.current_task_id, self.progress = task.id, 0.0
        log.info("task %s: %s %s (Blender %s)", task.id[:8], task.kind.value,
                 f"frames {task.frames[0]}-{task.frames[-1]}" if task.frames else a.project.filename,
                 task.blender_version)
        log_tail: str | None = None
        try:
            blender_cmd = self.blender.ensure(task.blender_version)
            if self.cancel_event.is_set():
                raise TaskCancelled()
            probe = self.probe(task.blender_version, blender_cmd)
            if task.engine and task.engine not in probe.engines:
                reason = probe.errors.get(task.engine, "failed the capability probe")
                raise EngineUnavailable(f"{task.engine} does not work on this worker: {reason}")
            blend = self.projects.ensure(a.project)
            if task.kind is TaskKind.INSPECT:
                result, log_tail = self.executor.inspect(
                    blender_cmd, blend, workdir,
                    allow_scripts=a.settings.allow_scripts, cancel=self.cancel_event,
                )
                self._report(task.id, TaskComplete(
                    worker_id=self.worker_id, log_tail=log_tail, inspection=result))
            else:
                wrapper = ["xvfb-run", "-a"] if (
                    task.engine and task.engine == "EEVEE" and probe.eevee_needs_xvfb
                ) else None
                log_tail = self._render(a, blender_cmd, blend, workdir, wrapper)
                self._report(task.id, TaskComplete(worker_id=self.worker_id, log_tail=log_tail))
            log.info("task %s done", task.id[:8])
        except TaskCancelled:
            log.info("task %s stopped", task.id[:8])
        except BlenderFailed as exc:
            self._report_failure(task.id, str(exc), exc.log_tail)
        except FarmAPIError as exc:
            if exc.status_code == 409:
                log.info("task %s is no longer assigned to this worker", task.id[:8])
            else:
                self._report_failure(task.id, f"coordinator error: {exc}", log_tail)
        except Exception as exc:
            log.exception("task %s failed", task.id[:8])
            self._report_failure(task.id, f"{type(exc).__name__}: {exc}", log_tail)
        finally:
            self.current_task_id, self.progress = None, None
            shutil.rmtree(workdir, ignore_errors=True)

    def _render(
        self, a: TaskAssignment, blender_cmd: list[str], blend: Path, workdir: Path,
        wrapper: list[str] | None = None,
    ) -> str | None:
        assert self.worker_id is not None
        skip = set(a.skip_frames)
        frames = [f for f in a.task.frames if f not in skip]
        if not frames:
            log.info("all frames already rendered")
            return None
        uploaded: set[str] = set()

        def upload(path: Path) -> None:
            # Uploaded as soon as Blender saves it, so a crash later keeps this frame.
            if path.name not in uploaded and path.is_file():
                self.client.upload_output(a.task.id, self.worker_id, path)  # type: ignore[arg-type]
                uploaded.add(path.name)

        def progress(value: float) -> None:
            self.progress = round(value, 4)

        out_dir, tail = self.executor.render(
            blender_cmd, blend, workdir, frames, a.settings,
            cancel=self.cancel_event, on_progress=progress, on_saved=upload, wrapper=wrapper,
        )
        for path in sorted(out_dir.glob("frame_*")):  # anything saved without a "Saved:" line
            upload(path)
        return tail

    def _report(self, task_id: str, body: TaskComplete) -> None:
        info = self.client.complete_task(task_id, body)
        if info.status.value != "done":
            log.warning("coordinator did not accept task %s as done: %s", task_id[:8], info.error)

    def _report_failure(self, task_id: str, error: str, log_tail: str | None) -> None:
        log.error("task %s failed: %s", task_id[:8], error)
        try:
            self.client.fail_task(
                task_id, TaskFail(worker_id=self.worker_id or "", error=error[:4000], log_tail=log_tail)
            )
        except (FarmAPIError, httpx.HTTPError) as exc:
            log.warning("could not report the failure: %s", exc)

    # ------------------------------------------------------------------ loops
    def _call(self, fn: Callable[[], object]) -> tuple[bool, object]:
        """Run one protocol call; (False, None) after a recoverable network/server error."""
        try:
            return True, fn()
        except FarmAPIError as exc:
            if exc.status_code in (401, 403):
                raise AuthError("coordinator rejected the token; check BLENDFARM_TOKEN") from exc
            log.warning("coordinator error: %s", exc)
        except httpx.HTTPError as exc:
            log.warning("cannot reach coordinator at %s: %s", self.config.coordinator_url, exc)
        return False, None

    def _heartbeat_loop(self) -> None:
        while not self.stopped:
            try:
                self._call(self.heartbeat)
            except AuthError as exc:
                log.error("%s", exc)
                self.stopped = True
                self.cancel_event.set()
                return
            self._wake.wait(self.interval_s)

    def run_forever(self) -> None:
        backoff = 1.0
        while not self.stopped:  # register, retrying while the coordinator is down
            ok, _ = self._call(self.register)
            if ok:
                break
            self._sleep(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF_S)
        if self.stopped:
            return
        self.probe_installed()

        beat = threading.Thread(target=self._heartbeat_loop, name="heartbeat", daemon=True)
        beat.start()
        backoff = 1.0
        try:
            while not self.stopped:
                if self.draining:
                    self._sleep(self.interval_s)
                    continue
                assert self.worker_id is not None
                ok, assignment = self._call(lambda: self.client.claim(self.worker_id, self.claim_wait_s))
                if not ok:
                    self._sleep(backoff)
                    backoff = min(backoff * 2, MAX_BACKOFF_S)
                    continue
                backoff = 1.0
                if assignment is None:
                    if self.claim_wait_s == 0:
                        self._sleep(1.0)
                    continue
                self.run_task(assignment)  # type: ignore[arg-type]
        finally:
            self.stopped = True
            self._wake.set()
            beat.join(timeout=5)
        log.info("worker stopped")
