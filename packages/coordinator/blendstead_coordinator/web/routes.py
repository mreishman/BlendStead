"""Dashboard pages and the HTML fragments the page script refreshes on events."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlmodel import Session, select

from blendstead_core.frames import frame_list
from blendstead_core.schemas import PRIORITY_PRESETS, JobInfo, JobScene, OutputInfo, TaskInfo, TaskKind, TaskPayload, TaskStatus

from .. import __version__
from ..api.workers import to_info as worker_info
from ..auth import COOKIE, token_ok
from ..copier import load_copy_settings
from ..db import get_session
from ..models import Job, Output, Project, Task, Worker
from ..api.webhooks import info as webhook_info
from ..models import Webhook
from ..scheduler import IN_QUEUE, _can_run, blocked_jobs, dependencies_ready, queue_order
from ..views import job_info, output_info, project_info, task_info

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
STRIP_CELLS = 120  # the job list's miniature strip groups frames beyond this


# --------------------------------------------------------------------------- filters


def _ago(value: datetime | None) -> str:
    if value is None:
        return "never"
    seconds = max(0, int(time.time() - value.timestamp()))
    if seconds < 5:
        return "just now"
    if seconds < 60:
        return f"{seconds} s ago"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} h ago"
    return value.astimezone().strftime("%d %b %H:%M")


def _duration(start: datetime | None, end: datetime | None) -> str:
    if start is None:
        return ""
    seconds = int(((end or datetime.now(UTC)) - start).total_seconds())
    h, rem = divmod(max(seconds, 0), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _size(n: int | float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


templates.env.filters["ago"] = _ago
templates.env.filters["size"] = _size
templates.env.globals["duration"] = _duration
templates.env.globals["version"] = __version__
templates.env.globals["priorities"] = PRIORITY_PRESETS


# --------------------------------------------------------------------------- frame states


@dataclass
class FrameCell:
    frame: int
    state: str  # queued | running | done | failed | cancelled | paused
    output: OutputInfo | None = None


def frame_cells(job: JobInfo, tasks: list[TaskInfo], outputs: list[OutputInfo],
                scene: JobScene | None = None) -> list[FrameCell]:
    name = scene.name if scene else None
    if job.scenes:  # outputs and tasks of this scene only
        outputs = [o for o in outputs if o.scene == name]
        tasks = [t for t in tasks if t.scene == name]
    by_frame = {o.frame: o for o in outputs if o.frame is not None and o.kind == "frame"}
    state_of: dict[int, str] = {}
    for t in tasks:
        if t.kind is TaskKind.RENDER:
            for f in t.frames:
                state_of[f] = t.status.value
    cells = []
    rng = (scene.frame_start, scene.frame_end, scene.frame_step) if scene else (job.frame_start, job.frame_end, job.frame_step)
    for f in frame_list(*rng):
        if f in by_frame:
            cells.append(FrameCell(f, "done", by_frame[f]))
            continue
        state = state_of.get(f, "queued")
        if state == "done":  # task done but frame missing: should not happen
            state = "failed"
        if state == "queued" and job.status.value == "paused":
            state = "paused"
        cells.append(FrameCell(f, state))
    return cells


def scene_cells(job: JobInfo, tasks: list[TaskInfo], outputs: list[OutputInfo]) -> list[tuple[JobScene | None, list[FrameCell]]]:
    """Frame cells grouped by scene (one group with no scene for single-scene jobs)."""
    if not job.scenes:
        return [(None, frame_cells(job, tasks, outputs))]
    return [(sc, frame_cells(job, tasks, outputs, sc)) for sc in job.scenes]


PRIORITY = {"failed": 5, "running": 4, "paused": 3, "cancelled": 2, "queued": 1, "done": 0}


def strip(cells: list[FrameCell], limit: int = STRIP_CELLS) -> list[dict]:
    """Group frames into at most ``limit`` segments for the job list."""
    if len(cells) <= limit:
        return [{"state": c.state, "title": f"Frame {c.frame}: {c.state}"} for c in cells]
    size = -(-len(cells) // limit)
    out = []
    for i in range(0, len(cells), size):
        group = cells[i : i + size]
        done = sum(c.state == "done" for c in group)
        state = "done" if done == len(group) else max((c.state for c in group), key=PRIORITY.get)
        out.append({"state": state, "title": f"Frames {group[0].frame}-{group[-1].frame}: {done}/{len(group)} done"})
    return out


# --------------------------------------------------------------------------- helpers


def _logged_in(request: Request) -> bool:
    return token_ok(request, request.cookies.get(COOKIE))


def _login_redirect(request: Request) -> RedirectResponse:
    return RedirectResponse(f"/login?next={quote(request.url.path)}", status.HTTP_303_SEE_OTHER)


def _fragment_guard(request: Request) -> None:
    if not _logged_in(request):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "log in again")


def _render(request: Request, name: str, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request, name, ctx)


def _workers(session: Session, request: Request):
    return [worker_info(w, request) for w in session.exec(select(Worker).order_by(Worker.name))]


def _jobs_ctx(session: Session) -> dict:
    """Unfinished jobs in the order they will render, then finished ones, newest first."""
    queue = queue_order(session)
    ended = session.exec(
        select(Job).where(Job.status.not_in(IN_QUEUE))  # type: ignore[attr-defined]
        .order_by(Job.finished_at.desc(), Job.created_at.desc())  # type: ignore[union-attr,attr-defined]
        .limit(200)
    ).all()
    rows = []
    for job in (*queue, *ended):
        info = job_info(session, job)
        tasks = [task_info(t) for t in session.exec(select(Task).where(Task.job_id == job.id).order_by(Task.index))]
        if info.mode == "tiled":
            segments = [{"state": t.status.value,
                         "title": ("Stitching" if t.kind is TaskKind.MERGE else f"Tile {t.index + 1}") + f": {t.status.value}"}
                        for t in tasks]
        else:
            outs = [output_info(o) for o in session.exec(select(Output).where(Output.job_id == job.id))]
            segments = strip([c for _sc, cells in scene_cells(info, tasks, outs) for c in cells])
        rows.append({"job": info, "strip": segments})
    return {"queue": rows[:len(queue)], "ended": rows[len(queue):]}


def _job_ctx(session: Session, request: Request, job_id: str) -> dict:
    job = session.get(Job, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "job not found")
    info = job_info(session, job)
    tasks = [task_info(t) for t in session.exec(select(Task).where(Task.job_id == job_id).order_by(Task.index))]
    outs = [output_info(o) for o in session.exec(select(Output).where(Output.job_id == job_id))]
    project = session.get(Project, job.project_id)
    insp = project_info(project).inspection if project else None
    aspect = "16 / 9"
    if insp and insp.resolution_x and insp.resolution_y:
        aspect = f"{insp.resolution_x} / {insp.resolution_y}"
    wait_reason = None
    if info.status.value in ("queued", "running"):
        # Consider every runnable queued task, including post-processing. A
        # pending merge/encode is not a worker mismatch while renders remain.
        raw_tasks = session.exec(select(Task).where(Task.job_id == job_id).order_by(Task.index)).all()
        unfinished = {job_id} if any(
            t.kind == TaskKind.RENDER.value and t.status != TaskStatus.DONE.value for t in raw_tasks
        ) else set()
        queued = [t for t in raw_tasks if t.status == TaskStatus.QUEUED.value]
        pending = [t for t in queued if dependencies_ready(t, unfinished)]
        if queued and not pending:
            wait_reason = "Stitching or video encoding is waiting for all render tasks to finish."
        elif pending:
            all_workers = _workers(session, request)
            workers = [w for w in all_workers
                       if w.status.value in ("online", "busy") and w.enabled and not w.draining]
            eligible = [w for w in workers if job_id not in blocked_jobs(session, w.id)]
            manifest = request.app.state.manifest
            if not workers:
                counts = {state: sum(w.status.value == state for w in all_workers)
                          for state in ("offline", "disabled", "draining")}
                detail = ", ".join(f"{count} {state}" for state, count in counts.items() if count)
                wait_reason = "No workers online and accepting work." + (f" ({detail})" if detail else "")
            elif not eligible:
                wait_reason = "All available workers are blocked after repeated failures on this job."
            elif info.settings.worker_os != "any" and not any(
                w.capabilities.os == info.settings.worker_os for w in eligible
            ):
                label = {"windows": "Windows", "macos": "macOS", "linux": "Linux"}[info.settings.worker_os]
                wait_reason = f"This job needs a {label} worker; none is available."
            elif not any(_can_run(task, w.capabilities, manifest) for task in pending for w in eligible):
                first = pending[0]
                wait_reason = (f"No available worker matches Blender {first.blender_version}, "
                               f"{first.engine or 'scene engine'} and the requested device. "
                               "GPU render requests require a successful worker probe.")
            if wait_reason and all(t.kind != TaskKind.RENDER.value for t in pending):
                stage = "Stitching" if pending[0].kind == TaskKind.MERGE.value else "Video encoding"
                wait_reason = f"{stage}: {wait_reason}"
    names = {w.id: w.name for w in session.exec(select(Worker))}
    tile_rows, final = [], None
    if info.mode == "tiled":
        by_task = {o.task_id: o for o in outs if o.kind == "tile"}
        final = next((o for o in outs if o.kind == "frame"), None)
        raw = session.exec(select(Task).where(Task.job_id == job_id, Task.kind == TaskKind.RENDER.value)).all()
        grid: dict[int, list] = {}
        for t in raw:
            tile = TaskPayload.model_validate_json(t.payload_json or "{}").tile
            if tile:
                grid.setdefault(tile.row, []).append({
                    "tile": tile, "state": TaskStatus(t.status), "output": by_task.get(t.id),
                    "w": tile.rect[2] - tile.rect[0], "h": tile.rect[3] - tile.rect[1],
                })
        # Row 0 is the bottom of the image; show the top row first.
        tile_rows = [sorted(grid[r], key=lambda c: c["tile"].col) for r in sorted(grid, reverse=True)]
    return {
        "wait_reason": wait_reason,
        "tile_rows": tile_rows,
        "final": final,
        "job": info,
        "tasks": tasks,
        "scene_groups": scene_cells(info, tasks, outs),
        "videos": [o for o in outs if o.kind == "video"],
        "copy": load_copy_settings(session, request.app.state.settings),
        "aspect": aspect,
        "worker_names": names,
        "can": {
            "pause": info.status.value in ("queued", "running"),
            "resume": info.status.value == "paused",
            "cancel": info.status.value in ("queued", "running", "paused"),
            "retry": any(t.status in (TaskStatus.FAILED, TaskStatus.CANCELLED) for t in tasks),
            "download": info.frames_done > 0,
        },
    }


def _nav_counts(session: Session, request: Request) -> dict:
    workers = _workers(session, request)
    online = sum(w.status.value not in ("offline", "disabled") for w in workers)
    return {"workers_online": online, "workers_total": len(workers)}


# --------------------------------------------------------------------------- login


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, next: str = "/", error: str | None = None) -> HTMLResponse:
    return _render(request, "login.html", next=next, error=error, plain_http=request.url.scheme == "http")


@router.post("/login")
def login(request: Request, token: str = Form(...), next: str = Form("/")) -> Response:
    if not next.startswith("/") or next.startswith("//"):
        next = "/"
    if not token_ok(request, token):
        return _render(request, "login.html", next=next, error="That token does not match this farm.",
                       plain_http=request.url.scheme == "http")
    resp = RedirectResponse(next, status.HTTP_303_SEE_OTHER)
    resp.set_cookie(
        COOKIE, token.strip(), max_age=30 * 86400, httponly=True, samesite="strict", path="/",
        secure=request.url.scheme == "https",
    )
    return resp


@router.post("/logout")
def logout() -> Response:
    resp = RedirectResponse("/login", status.HTTP_303_SEE_OTHER)
    resp.delete_cookie(COOKIE, path="/")
    return resp


# --------------------------------------------------------------------------- pages


@router.get("/", response_class=HTMLResponse)
def jobs_page(request: Request, session: Session = Depends(get_session)) -> Response:
    if not _logged_in(request):
        return _login_redirect(request)
    return _render(request, "jobs.html", page="jobs", **_nav_counts(session, request), **_jobs_ctx(session))


@router.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_page(job_id: str, request: Request, session: Session = Depends(get_session)) -> Response:
    if not _logged_in(request):
        return _login_redirect(request)
    return _render(request, "job.html", page="jobs", **_nav_counts(session, request),
                   **_job_ctx(session, request, job_id))


@router.get("/upload", response_class=HTMLResponse)
def upload_page(request: Request, session: Session = Depends(get_session)) -> Response:
    if not _logged_in(request):
        return _login_redirect(request)
    projects = [project_info(p) for p in session.exec(
        select(Project).order_by(Project.created_at.desc()).limit(12))]  # type: ignore[attr-defined]
    return _render(request, "upload.html", page="upload", projects=projects, **_nav_counts(session, request))


@router.get("/projects/{project_id}", response_class=HTMLResponse)
def project_page(project_id: str, request: Request, session: Session = Depends(get_session)) -> Response:
    if not _logged_in(request):
        return _login_redirect(request)
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found")
    return _render(request, "project.html", page="upload", project=project_info(project),
                   copy=load_copy_settings(session, request.app.state.settings), **_nav_counts(session, request))


@router.get("/workers", response_class=HTMLResponse)
def workers_page(request: Request, session: Session = Depends(get_session)) -> Response:
    if not _logged_in(request):
        return _login_redirect(request)
    return _render(request, "workers.html", page="workers", workers=_workers(session, request),
                   **_nav_counts(session, request))


# --------------------------------------------------------------------------- fragments


@router.get("/ui/jobs", response_class=HTMLResponse)
def jobs_fragment(request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    _fragment_guard(request)
    return _render(request, "_jobs.html", **_jobs_ctx(session))


@router.get("/ui/jobs/{job_id}", response_class=HTMLResponse)
def job_fragment(job_id: str, request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    _fragment_guard(request)
    return _render(request, "_job.html", **_job_ctx(session, request, job_id))


@router.get("/ui/workers", response_class=HTMLResponse)
def workers_fragment(request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    _fragment_guard(request)
    return _render(request, "_workers.html", workers=_workers(session, request))


@router.get("/ui/projects/{project_id}", response_class=HTMLResponse)
def project_fragment(project_id: str, request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    _fragment_guard(request)
    project = session.get(Project, project_id)
    if project is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "project not found")
    return _render(request, "_project.html", project=project_info(project),
                   copy=load_copy_settings(session, request.app.state.settings))


@router.get("/notifications", response_class=HTMLResponse)
def notifications_page(request: Request, session: Session = Depends(get_session)) -> Response:
    if not _logged_in(request):
        return _login_redirect(request)
    hooks = [webhook_info(h) for h in session.exec(select(Webhook).order_by(Webhook.created_at))]
    return _render(request, "notifications.html", page="notifications", hooks=hooks, **_nav_counts(session, request))


@router.get("/ui/webhooks", response_class=HTMLResponse)
def webhooks_fragment(request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    _fragment_guard(request)
    hooks = [webhook_info(h) for h in session.exec(select(Webhook).order_by(Webhook.created_at))]
    return _render(request, "_webhooks.html", hooks=hooks)


def _storage(request: Request, session: Session):
    from ..storage import storage_info

    return storage_info(session, request.app.state.settings, request.app.state.cleaner.last)


@router.get("/storage", response_class=HTMLResponse)
def storage_page(request: Request, session: Session = Depends(get_session)) -> Response:
    if not _logged_in(request):
        return _login_redirect(request)
    return _render(request, "storage.html", page="storage", info=_storage(request, session),
                   copy=load_copy_settings(session, request.app.state.settings), **_nav_counts(session, request))


@router.get("/ui/storage", response_class=HTMLResponse)
def storage_fragment(request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    _fragment_guard(request)
    return _render(request, "_storage.html", info=_storage(request, session))


@router.get("/ui/nav", response_class=HTMLResponse)
def nav_fragment(request: Request, session: Session = Depends(get_session)) -> HTMLResponse:
    _fragment_guard(request)
    return _render(request, "_nav_status.html", **_nav_counts(session, request))
