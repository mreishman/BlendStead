"""Background work: submitting, following and downloading jobs (no bpy here).

Operators capture what they need from bpy on the main thread, then hand a plain
spec to a thread. Threads only write to ``STATE``; a timer on the main thread
reads it, stores the new job id in the scene and redraws the panel.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass, field

from . import packing
from .farm import Farm, FarmError

FINISHED = ("done", "failed", "cancelled")


@dataclass
class Activity:
    """One submit or download in progress (only one runs at a time)."""

    kind: str  # submit | download
    stage: str = "Starting"
    progress: float | None = None
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    finished: bool = False
    job: dict | None = None  # the submitted job
    scene: str = ""  # scene whose job this is
    path: str = ""  # download destination
    cancelled: bool = False

    @property
    def busy(self) -> bool:
        return not self.finished


class State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.activity: Activity | None = None
        self.jobs: dict[str, dict] = {}  # job id -> last JobInfo seen
        self.job_errors: dict[str, str] = {}
        self.polled_at: dict[str, float] = {}
        self.polling: set[str] = set()
        self.farm_status: str = ""  # "3 of 4 workers online" or an error
        self.version = 0  # bumped on every change so the UI knows to redraw
        self.drawn_at = 0.0  # when the panel was last drawn; jobs are polled only while it is visible
        self.copy: dict | None = None  # the farm's copy folder settings, once fetched

    def changed(self) -> None:
        self.version += 1

    def busy(self) -> bool:
        return bool(self.activity and self.activity.busy)


STATE = State()


@dataclass
class FarmSettings:
    url: str
    token: str
    cert_sha256: str = ""

    def connect(self) -> Farm:
        return Farm(self.url, self.token, self.cert_sha256)


@dataclass
class SubmitSpec:
    farm: FarmSettings
    scene: str
    method: str  # PACK | ZIP
    blend_path: str  # the saved .blend
    blender: str  # this Blender's executable, used to pack
    job: dict  # JobCreate fields except project_id
    zip_files: dict[str, str] = field(default_factory=dict)  # ZIP: name in zip -> path
    main_blend: str | None = None  # ZIP: the .blend inside the zip
    allow_missing: bool = False
    warnings: list[str] = field(default_factory=list)


def _run(activity: Activity, target, *args) -> None:
    def body() -> None:
        try:
            target(activity, *args)
        except FarmError as exc:
            activity.error = str(exc)
        except packing.PackError as exc:
            activity.error = str(exc)
        except Exception as exc:  # surface anything else in the panel instead of a silent thread death
            activity.error = f"{type(exc).__name__}: {exc}"
        finally:
            activity.finished = True
            STATE.changed()

    STATE.activity = activity
    STATE.changed()
    threading.Thread(target=body, name=f"blendstead {activity.kind}", daemon=True).start()


def _stage(activity: Activity, text: str, progress: float | None = None) -> None:
    if activity.cancelled:
        raise FarmError("cancelled")
    activity.stage, activity.progress = text, progress
    STATE.changed()


# --------------------------------------------------------------------------- submit


def start_submit(spec: SubmitSpec) -> Activity:
    activity = Activity("submit", scene=spec.scene, warnings=list(spec.warnings))
    _run(activity, _submit, spec)
    return activity


def _submit(activity: Activity, spec: SubmitSpec) -> None:
    farm = spec.farm.connect()
    tmp = tempfile.mkdtemp(prefix="blendstead-")
    try:
        base = os.path.splitext(os.path.basename(spec.blend_path))[0]
        if spec.method == "PACK":
            _stage(activity, "Packing the scene")
            package = os.path.join(tmp, base + ".blend")
            external = packing.pack_blend(spec.blender, spec.blend_path, package)
            if external:
                activity.warnings.append(
                    f"{len(external)} file(s) could not be packed (caches, volumes, sequences), "
                    f"e.g. {os.path.basename(external[0])}. Use 'Zip project folder' if they are needed."
                )
            main = None
        else:
            _stage(activity, "Zipping the project folder", 0.0)
            package = os.path.join(tmp, base + ".zip")
            packing.write_zip(spec.zip_files, package, lambda f: _stage(activity, "Zipping the project folder", f))
            main = spec.main_blend

        size_mb = os.path.getsize(package) / 1e6
        _stage(activity, f"Uploading {size_mb:.0f} MB", 0.0)
        project = farm.upload(
            package, main,
            progress=lambda f: _stage(activity, f"Uploading {size_mb:.0f} MB", f),
            cancelled=lambda: activity.cancelled,
        )

        _stage(activity, "Checking the scene on the farm")
        deadline = time.monotonic() + 900
        while project["status"] == "inspecting":
            if time.monotonic() > deadline:
                raise FarmError("the farm did not finish checking the scene in 15 minutes; is a worker online?")
            time.sleep(1.0)
            _stage(activity, "Checking the scene on the farm")
            project = farm.project(project["id"])
        if project["status"] != "ready":
            raise FarmError(f"the farm could not open the scene: {project.get('error') or project['status']}")
        inspection = project.get("inspection") or {}
        missing = inspection.get("missing_files") or []
        if missing and not spec.allow_missing:
            raise FarmError(
                f"{len(missing)} file(s) the scene uses are missing on the farm, e.g. {missing[0]}. "
                "Use 'Zip project folder', or tick 'Submit with missing files'."
            )
        if missing:
            activity.warnings.append(f"Rendering without {len(missing)} missing file(s).")

        _stage(activity, "Submitting the job")
        job = farm.submit({**spec.job, "project_id": project["id"]})
        activity.job = job
        with STATE.lock:
            STATE.jobs[job["id"]] = job
        _stage(activity, "Submitted", 1.0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------- follow


def poll(settings: FarmSettings, job_id: str, every_s: float = 5.0) -> None:
    """Fetch the job's status in the background unless it was fetched recently or is finished."""
    now = time.monotonic()
    with STATE.lock:
        known = STATE.jobs.get(job_id)
        if job_id in STATE.polling or now - STATE.polled_at.get(job_id, -1e9) < every_s:
            return
        if known and known.get("status") in FINISHED and job_id in STATE.polled_at:
            return
        STATE.polling.add(job_id)
        STATE.polled_at[job_id] = now

    def body() -> None:
        try:
            job = settings.connect().job(job_id)
            with STATE.lock:
                STATE.jobs[job_id] = job
                STATE.job_errors.pop(job_id, None)
        except FarmError as exc:
            STATE.job_errors[job_id] = str(exc)
        finally:
            STATE.polling.discard(job_id)
            STATE.changed()

    threading.Thread(target=body, name="blendstead poll", daemon=True).start()


def refresh_now(job_id: str) -> None:
    """Fetch again on the next poll, even if the job had finished."""
    STATE.polled_at.pop(job_id, None)


def check_farm(settings: FarmSettings) -> None:
    def body() -> None:
        try:
            farm = settings.connect()
            farm.health()
            workers = farm.workers()
            online = sum(w.get("status") not in ("offline", "disabled") for w in workers)
            STATE.farm_status = f"Connected: {online} of {len(workers)} workers online"
            try:
                STATE.copy = farm.copy_settings()
            except FarmError:
                STATE.copy = {}
        except FarmError as exc:
            STATE.farm_status = f"Not connected: {exc}"
        STATE.changed()

    STATE.farm_status = "Connecting..."
    STATE.changed()
    threading.Thread(target=body, name="blendstead check", daemon=True).start()


def control(settings: FarmSettings, job_id: str, action: str) -> None:
    def body() -> None:
        try:
            job = settings.connect().control(job_id, action)
            with STATE.lock:
                STATE.jobs[job_id] = job
        except FarmError as exc:
            STATE.job_errors[job_id] = str(exc)
        STATE.changed()

    threading.Thread(target=body, name="blendstead control", daemon=True).start()


# --------------------------------------------------------------------------- download


def start_download(settings: FarmSettings, job_id: str, dest: str) -> Activity:
    activity = Activity("download", path=dest)
    _run(activity, _download, settings, job_id, dest)
    return activity


def _download(activity: Activity, settings: FarmSettings, job_id: str, dest: str) -> None:
    farm = settings.connect()
    os.makedirs(dest, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="blendstead-", suffix=".zip")
    os.close(fd)
    try:
        _stage(activity, "Downloading results", 0.0)
        farm.download_zip(job_id, tmp, lambda f: _stage(activity, "Downloading results", f))
        _stage(activity, "Unpacking results")
        names = packing.safe_extract(tmp, dest)
        job = farm.job(job_id)
        videos = [o for o in farm.outputs(job_id) if o.get("kind") == "video"] if job.get("video_output_ids") else []
        base = "".join(c if c.isalnum() or c in "._-" else "_" for c in job.get("name", "video")).strip("_") or "video"
        for i, video in enumerate(videos):
            label = "Downloading the video" + (f" ({i + 1} of {len(videos)})" if len(videos) > 1 else "")
            _stage(activity, label, 0.0)
            # Several scenes: each video goes into its scene's folder, next to its frames.
            target = os.path.join(dest, *video.get("path", "").split("/")[:-1], base + ".mp4")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            farm.download_output(job_id, video["id"], target, lambda f, label=label: _stage(activity, label, f))
            names.append(os.path.relpath(target, dest))
        _stage(activity, f"Saved {len(names)} file(s)", 1.0)
    finally:
        for path in (tmp, tmp + ".part"):
            if os.path.exists(path):
                os.remove(path)
