"""Turn database changes into events people care about, and deliver them.

The event bus says *what changed* (job abc, worker xyz). The notifier keeps
the last status it saw for each job, task and worker, and when one moves to
a state worth announcing (a job finished or failed, a worker went offline) it:

* publishes a ``notice`` event on the bus (the dashboard shows a browser
  notification), and
* posts it to every enabled webhook subscribed to that event.

Webhook formats: ``json`` (signed with HMAC-SHA256 when a secret is set),
``ntfy`` (plain text with Title/Tags/Click headers), ``discord`` and ``slack``.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from sqlmodel import Session, select

from blendstead_core.net import USER_AGENT, ssl_context
from blendstead_core.schemas import FarmEvent, JobInfo, TaskStatus

from .api.workers import worker_status
from .models import Job, Task, Webhook, Worker
from .views import job_info

log = logging.getLogger("blendstead.notify")

RETRY_DELAYS_S = (1.0, 4.0, 15.0)
JOB_EVENTS = {"running": "job.started", "done": "job.done", "failed": "job.failed", "cancelled": "job.cancelled"}
NTFY_TAGS = {"job.done": "white_check_mark", "job.failed": "x", "task.failed": "warning",
             "job.cancelled": "no_entry_sign", "job.started": "arrow_forward",
             "worker.offline": "electric_plug", "worker.online": "computer", "test": "bell"}

HttpFactory = Callable[[], httpx.AsyncClient]


def _default_http() -> httpx.AsyncClient:
    return httpx.AsyncClient(verify=ssl_context(), timeout=15, headers={"User-Agent": USER_AGENT})


class Notice:
    def __init__(self, event: str, title: str, message: str, url: str,
                 job: JobInfo | None = None, extra: dict[str, Any] | None = None):
        self.event, self.title, self.message, self.url = event, title, message, url
        self.job = job
        self.extra = extra or {}
        self.time = datetime.now(UTC)

    def as_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "event": self.event, "time": self.time.isoformat(), "title": self.title,
            "message": self.message, "url": self.url, **self.extra,
        }
        if self.job:
            data["job"] = self.job.model_dump(mode="json")
        return data


def build_request(hook: Webhook, notice: Notice) -> tuple[dict[str, str], bytes]:
    """Headers and body for one webhook, in its own format."""
    if hook.kind == "ntfy":
        headers = {
            "Title": notice.title, "Tags": NTFY_TAGS.get(notice.event, "bell"), "Click": notice.url,
            "Priority": "high" if notice.event in ("job.failed", "worker.offline") else "default",
        }
        return headers, notice.message.encode()
    if hook.kind == "discord":
        return {"Content-Type": "application/json"}, json.dumps(
            {"content": f"**{notice.title}**\n{notice.message}\n<{notice.url}>"}).encode()
    if hook.kind == "slack":
        return {"Content-Type": "application/json"}, json.dumps(
            {"text": f"*{notice.title}*\n{notice.message}\n<{notice.url}|Open in BlendStead>"}).encode()
    body = json.dumps(notice.as_json(), separators=(",", ":")).encode()
    headers = {"Content-Type": "application/json", "X-BlendStead-Event": notice.event}
    if hook.secret:
        digest = hmac.new(hook.secret.encode(), body, hashlib.sha256).hexdigest()
        headers["X-BlendStead-Signature"] = f"sha256={digest}"
    return headers, body


class Notifier:
    def __init__(self, app: FastAPI, http_factory: HttpFactory = _default_http,
                 retry_delays: tuple[float, ...] = RETRY_DELAYS_S):
        self.app = app
        self._http_factory = http_factory
        self._retry_delays = retry_delays
        self._job_status: dict[str, str] = {}
        self._task_status: dict[str, str] = {}
        self._worker_status: dict[str, str] = {}
        self._tasks: set[asyncio.Task] = set()
        self.sent: list[Notice] = []  # recent notices, newest last (for tests and debugging)

    # ------------------------------------------------------------------ state
    def _session(self) -> Session:
        return Session(self.app.state.engine)

    def prime(self) -> None:
        """Remember current states so a restart does not re-announce old news."""
        with self._session() as s:
            self._job_status = {j.id: j.status for j in s.exec(select(Job))}
            self._task_status = {t.id: t.status for t in s.exec(select(Task))}
            now = self.app.state.clock()
            off = self.app.state.settings.offline_after_s
            self._worker_status = {w.id: _online(w, now, off) for w in s.exec(select(Worker))}

    # ------------------------------------------------------------------ detection
    def check_job(self, job_id: str) -> list[Notice]:
        with self._session() as s:
            job = s.get(Job, job_id)
            if job is None:
                self._job_status.pop(job_id, None)
                return []
            before, after = self._job_status.get(job_id), job.status
            self._job_status[job_id] = after
            if before == after or after not in JOB_EVENTS:
                return []
            if after == "running" and before not in (None, "queued"):
                return []  # resumed or retried, not a fresh start
            info = job_info(s, job)
        return [self._job_notice(JOB_EVENTS[after], info)]

    def check_task(self, task_id: str) -> list[Notice]:
        with self._session() as s:
            task = s.get(Task, task_id)
            if task is None:
                return []
            before, after = self._task_status.get(task_id), task.status
            self._task_status[task_id] = after
            if before == after or after != TaskStatus.FAILED.value or not task.job_id:
                return []
            job = s.get(Job, task.job_id)
            if job is None:
                return []
            info = job_info(s, job)
            frames = json.loads(task.frames_json)
        what = f"frames {frames[0]}-{frames[-1]}" if len(frames) > 1 else f"frame {frames[0]}" if frames else task.kind
        return [Notice("task.failed", f"A chunk of {info.name} failed",
                       f"{what} failed after {task.attempts} tries: {task.error}",
                       self._job_url(info.id), job=info, extra={"task_id": task.id})]

    def check_workers(self) -> list[Notice]:
        notices = []
        with self._session() as s:
            now = self.app.state.clock()
            off = self.app.state.settings.offline_after_s
            for w in s.exec(select(Worker)):
                after = _online(w, now, off)
                before = self._worker_status.get(w.id)
                self._worker_status[w.id] = after
                if before is None or before == after or not w.enabled:
                    continue
                event = f"worker.{after}"
                verb = "is back online" if after == "online" else "stopped responding"
                notices.append(Notice(event, f"Worker {w.name} {verb}",
                                      f"{w.name} ({w.hostname}) {verb}.",
                                      f"{self._base()}/workers", extra={"worker_id": w.id}))
        return notices

    # ------------------------------------------------------------------ messages
    def _base(self) -> str:
        return self.app.state.settings.dashboard_url

    def _job_url(self, job_id: str) -> str:
        return f"{self._base()}/jobs/{job_id}"

    def _job_notice(self, event: str, job: JobInfo) -> Notice:
        if event == "job.done":
            what = (f"Frame {job.frame_start} stitched from {job.tile_rows * job.tile_cols} tiles"
                    if job.mode == "tiled" else f"{job.frames_done} frames rendered")
            title, message = f"{job.name} finished", what + (", video ready" if job.video_output_id else "")
        elif event == "job.failed":
            title, message = f"{job.name} failed", job.error or "Some chunks failed."
        elif event == "job.cancelled":
            title, message = f"{job.name} was cancelled", f"{job.frames_done} of {job.frames_total} frames were rendered."
        else:
            title, message = f"{job.name} started", f"Rendering {job.frames_total} frames with Blender {job.blender_version}."
        return Notice(event, title, message, self._job_url(job.id), job=job)

    # ------------------------------------------------------------------ delivery
    def announce(self, notices: list[Notice]) -> None:
        for n in notices:
            self.sent.append(n)
            del self.sent[:-100]
            self.app.state.bus.publish([FarmEvent(
                type="notice", id=n.job.id if n.job else n.extra.get("worker_id", ""),
                job_id=n.job.id if n.job else None, event=n.event, title=n.title, message=n.message)])
            task = asyncio.get_running_loop().create_task(self.deliver(n))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    def _hooks_for(self, event: str) -> list[Webhook]:
        with self._session() as s:
            hooks = s.exec(select(Webhook).where(Webhook.enabled == True)).all()  # noqa: E712
            return [h for h in hooks if not json.loads(h.events_json) or event in json.loads(h.events_json)]

    async def deliver(self, notice: Notice, hooks: list[Webhook] | None = None) -> dict[str, str]:
        hooks = hooks if hooks is not None else await run_in_threadpool(self._hooks_for, notice.event)
        results = {}
        if not hooks:
            return results
        async with self._http_factory() as http:
            for hook in hooks:
                results[hook.id] = await self._send(http, hook, notice)
        await run_in_threadpool(self._record, results)
        return results

    async def _send(self, http: httpx.AsyncClient, hook: Webhook, notice: Notice) -> str:
        headers, body = build_request(hook, notice)
        status = "error: not sent"
        for attempt, delay in enumerate((0.0, *self._retry_delays)):
            if delay:
                await asyncio.sleep(delay)
            try:
                resp = await http.post(hook.url, content=body, headers=headers)
                status = str(resp.status_code)
                if resp.status_code < 500 and resp.status_code != 429:
                    break
            except httpx.HTTPError as exc:
                status = f"error: {type(exc).__name__}: {exc}"[:300]
            log.warning("webhook %s attempt %d: %s", hook.name, attempt + 1, status)
        return status

    def _record(self, results: dict[str, str]) -> None:
        with self._session() as s:
            for hook_id, status in results.items():
                hook = s.get(Webhook, hook_id)
                if hook:
                    hook.last_status, hook.last_sent_at = status, time.time()
                    s.add(hook)
            s.commit()

    # ------------------------------------------------------------------ loop
    async def run(self) -> None:
        await run_in_threadpool(self.prime)
        bus = self.app.state.bus
        async with bus.subscribe() as queue:
            while True:
                try:
                    ev = await asyncio.wait_for(queue.get(), 5.0)
                except TimeoutError:
                    self.announce(await run_in_threadpool(self.check_workers))
                    continue
                try:
                    if ev.type == "job":
                        self.announce(await run_in_threadpool(self.check_job, ev.id))
                    elif ev.type == "task":
                        self.announce(await run_in_threadpool(self.check_task, ev.id))
                    elif ev.type == "worker":
                        self.announce(await run_in_threadpool(self.check_workers))
                except Exception:
                    log.exception("notification check failed for %s %s", ev.type, ev.id)


def _online(w: Worker, now: float, offline_after_s: int) -> str:
    return "offline" if worker_status(w, now, offline_after_s).value == "offline" else "online"
