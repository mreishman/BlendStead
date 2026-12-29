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
from typing import TypeVar

import httpx

from blendstead_core.client import FarmAPIError, FarmClient
from blendstead_core.schemas import (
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

log = logging.getLogger("blendstead.worker")

MAX_BACKOFF_S = 30.0
# How long to keep retrying an upload or report through a coordinator outage
# (a restart, a network blip) before giving the work up.
RETRY_FOR_S = 300.0


class AuthError(RuntimeError):
    """The coordinator rejected our token; retrying will not help."""


class EngineUnavailable(RuntimeError):
    """The task needs an engine that failed this worker's capability probe."""


Prober = Callable[[list[str], str], tuple[ProbeResult, bool]]
T = TypeVar("T")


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
        self._prefetching: set[str] = set()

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
                    projects=self.projects.cached() if hasattr(self.projects, "cached") else None,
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
        for version in resp.prefetch:
            self.start_prefetch(version)
        # The coordinator repeats DRAIN with every heartbeat while it applies.
        if self.draining and WorkerCommand.DRAIN not in resp.commands:
            log.info("taking new tasks again")
            self.draining = False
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

    def start_prefetch(self, version: str) -> None:
        """Download (and probe) a Blender version in the background, ahead of the task."""
        installed = getattr(self.blender, "installed", None)
        if installed is None or version in self._prefetching or installed(version):
            return
        self._prefetching.add(version)

        def work() -> None:
            try:
                log.info("pre-fetching Blender %s", version)
                self.probe(version, self.blender.ensure(version))
            except Exception:
                log.exception("pre-fetching Blender %s failed", version)
            finally:
                self._prefetching.discard(version)

        threading.Thread(target=work, name=f"prefetch {version}", daemon=True).start()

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
            if task.kind in (TaskKind.MERGE, TaskKind.ENCODE):
                log_tail = (self._merge if task.kind is TaskKind.MERGE else self._encode)(a, blender_cmd, workdir)
                self._report(task.id, TaskComplete(worker_id=self.worker_id, log_tail=log_tail))
                log.info("task %s done", task.id[:8])
                return
            blend = self.projects.ensure(a.project)
            if task.kind is TaskKind.INSPECT:
                result, log_tail = self.executor.inspect(
                    blender_cmd, blend, workdir,
                    allow_scripts=a.settings.allow_scripts, cancel=self.cancel_event,
                )
                self._report(task.id, TaskComplete(
                    worker_id=self.worker_id, log_tail=log_tail, inspection=result))
            else:
                if task.engine == "CYCLES":
                    device = a.settings.resolve_cycles_device(probe.backends)
                    if device is None:
                        raise EngineUnavailable(f"No working Cycles device for {a.settings.cycles_device}")
                    a.settings.cycles_device = device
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
        tile = a.payload.tile if a.payload else None
        skip = set() if tile else set(a.skip_frames)
        frames = [f for f in a.task.frames if f not in skip]
        if not frames:
            log.info("all frames already rendered")
            return None
        extra = {"tile": tile.model_dump()} if tile else None
        output_name = f"tile_r{tile.row}_c{tile.col}_####" if tile else "frame_####"
        uploaded: set[str] = set()

        def upload(path: Path) -> None:
            # Uploaded as soon as Blender saves it, so a crash later keeps this frame.
            if path.name not in uploaded and path.is_file():
                self._retry(f"uploading {path.name}",
                            lambda: self.client.upload_output(a.task.id, self.worker_id, path))  # type: ignore[arg-type]
                uploaded.add(path.name)

        def progress(value: float) -> None:
            self.progress = round(value, 4)

        out_dir, tail = self.executor.render(
            blender_cmd, blend, workdir, frames, a.settings,
            cancel=self.cancel_event, on_progress=progress, on_saved=upload, wrapper=wrapper,
            extra=extra, output_name=output_name,
        )
        for path in sorted(out_dir.iterdir()):  # anything saved without a "Saved:" line
            upload(path)
        return tail

    def _merge(self, a: TaskAssignment, blender_cmd: list[str], workdir: Path) -> str:
        assert self.worker_id is not None and a.payload is not None and a.task.job_id
        tiles = a.payload.tiles
        if not tiles:
            raise RuntimeError("merge task without tiles")
        tile_dir = workdir / "tiles"
        tile_dir.mkdir(parents=True, exist_ok=True)
        spec_tiles = []
        for i, tile in enumerate(tiles):
            assert tile.output_id and tile.filename
            path = self._retry(
                f"downloading {tile.filename}",
                lambda tile=tile: self.client.download_output(a.task.job_id, tile.output_id, tile_dir / tile.filename),
            )
            spec_tiles.append({"path": str(path), "rect": tile.rect, "render_rect": tile.render_rect})
            self.progress = round(0.5 * (i + 1) / len(tiles), 4)
        ext = Path(tiles[0].filename).suffix
        frame = a.payload.frame if a.payload.frame is not None else a.task.frames[0]
        out_path = workdir / "out" / f"frame_{frame:04d}{ext}"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tail = self.executor.merge(
            blender_cmd, workdir,
            {"width": tiles[0].width, "height": tiles[0].height, "tiles": spec_tiles},
            out_path, cancel=self.cancel_event,
        )
        self._retry(f"uploading {out_path.name}",
                    lambda: self.client.upload_output(a.task.id, self.worker_id, out_path))  # type: ignore[arg-type]
        return tail

    def _retry(self, what: str, fn: Callable[[], T]) -> T:
        """Run ``fn``, retrying connection errors, timeouts and 5xx answers for a while.

        A finished render is worth waiting for: giving up would throw it away.
        """
        delay, deadline = 1.0, time.monotonic() + RETRY_FOR_S
        while True:
            try:
                return fn()
            except FarmAPIError as exc:
                if exc.status_code < 500:
                    raise
                error: Exception = exc
            except httpx.TransportError as exc:
                error = exc
            if self.cancel_event.is_set() or time.monotonic() + delay > deadline:
                raise error
            log.warning("%s: %s; retrying in %.0f s", what, error, delay)
            self._sleep(delay)
            delay = min(delay * 2, MAX_BACKOFF_S)

    def _encode(self, a: TaskAssignment, blender_cmd: list[str], workdir: Path) -> str:
        """Download the job's frames and turn them into an MP4 with Blender's sequencer."""
        assert self.worker_id is not None and a.payload is not None and a.task.job_id
        refs = a.payload.frames
        if len(refs) < 2:
            raise RuntimeError("encode task needs at least 2 frames")
        frame_dir = workdir / "frames"
        frame_dir.mkdir(parents=True, exist_ok=True)
        paths = []
        for i, ref in enumerate(refs):
            paths.append(str(self._retry(
                f"downloading {ref.filename}",
                lambda ref=ref: self.client.download_output(a.task.job_id, ref.output_id, frame_dir / ref.filename),
            )))
            self.progress = round(0.5 * (i + 1) / len(refs), 4)
        out_path = workdir / "out" / "video.mp4"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tail = self.executor.encode(blender_cmd, workdir, paths, a.payload.fps or 24.0, out_path,
                                    cancel=self.cancel_event)
        self._retry("uploading the video",
                    lambda: self.client.upload_output(a.task.id, self.worker_id, out_path))  # type: ignore[arg-type]
        return tail

    def _report(self, task_id: str, body: TaskComplete) -> None:
        info = self._retry("reporting the task done", lambda: self.client.complete_task(task_id, body))
        if info.status.value != "done":
            log.warning("coordinator did not accept task %s as done: %s", task_id[:8], info.error)

    def _report_failure(self, task_id: str, error: str, log_tail: str | None) -> None:
        log.error("task %s failed: %s", task_id[:8], error)
        body = TaskFail(worker_id=self.worker_id or "", error=error[:4000], log_tail=log_tail)
        try:
            self._retry("reporting the failure", lambda: self.client.fail_task(task_id, body))
        except (FarmAPIError, httpx.HTTPError) as exc:
            log.warning("could not report the failure: %s", exc)

    # ------------------------------------------------------------------ loops
    def _call(self, fn: Callable[[], object]) -> tuple[bool, object]:
        """Run one protocol call; (False, None) after a recoverable network/server error."""
        try:
            return True, fn()
        except FarmAPIError as exc:
            if exc.status_code in (401, 403):
                raise AuthError("coordinator rejected the token; check BLENDSTEAD_TOKEN") from exc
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
