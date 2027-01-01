"""MCP server: lets an AI agent (Claude Code, Claude Desktop, ...) use a BlendStead render farm.

It is a thin client of the coordinator's REST API, so it can run on the
agent's machine (stdio) or next to the coordinator (streamable HTTP). Paths in
tool arguments are paths on the machine running this server.

Deliberately missing: deleting jobs. Removing results stays a human action in
the dashboard.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import tempfile
import time
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, Image, MCPServer
from mcp_types import ToolAnnotations
from pydantic import Field

from blendstead_core import __version__
from blendstead_core.client import FarmAPIError, FarmClient
from blendstead_core.frames import parse_frame_range
from blendstead_core.schemas import (
    OFF_AT_PATTERN,
    JobCreate,
    JobInfo,
    JobStatus,
    ProjectInfo,
    ProjectStatus,
    TaskStatus,
    WorkerUpdate,
)

INSTRUCTIONS = """\
BlendStead renders Blender projects on the machines of a local render farm.

Typical flow: render_file(path) uploads a .blend or project folder, waits for a
worker to check the scene, and starts the render -> wait_for_job(job_id) until
it is done -> get_preview(job_id) to look at a frame -> download_results(job_id,
dest_dir). For one still image, render_file(path, tiles="4x4") splits it across
workers (Cycles only). If a job fails, get_job shows failed chunks with the end
of their Blender logs; get_task_log has the full log.

A file can hold several scenes: inspect_project lists them. Pass scenes=[...] or
all_scenes=true to render several in one job; each keeps its own frame range and
its frames go in a folder named after the scene. Frames are PNG unless you choose
output_format. If the farm has a copy folder (a NAS), finished frames are also
copied there; copy_frames turns this on or off per job.

Paths are on the machine running this server. Rendering can take minutes to
hours: wait_for_job returns at its timeout with the current progress; call it
again to keep waiting.
"""

READ_ONLY = ToolAnnotations(read_only_hint=True)
SKIP_DIRS = {"__pycache__", ".git", ".svn", ".DS_Store"}


def zip_folder(folder: Path) -> Path:
    """Zip a project folder (relative paths, no backups or VCS clutter) to a temp file."""
    target = Path(tempfile.mkdtemp(prefix="blendstead-upload-")) / f"{folder.name}.zip"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for path in sorted(folder.rglob("*")):
            rel = path.relative_to(folder)
            if path.is_dir() or any(p in SKIP_DIRS for p in rel.parts):
                continue
            if path.suffix.lower().startswith(".blend") and path.suffix.lower() != ".blend":
                continue  # .blend1, .blend2 backups
            zf.write(path, rel.as_posix())
    return target


def eta_seconds(job: JobInfo) -> float | None:
    if not job.started_at or job.status is not JobStatus.RUNNING or job.progress <= 0:
        return None
    elapsed = (datetime.now(UTC) - job.started_at).total_seconds()
    return round(elapsed * (1 - job.progress) / job.progress)


def job_summary(job: JobInfo) -> dict[str, Any]:
    out: dict[str, Any] = {
        "job_id": job.id, "name": job.name, "status": job.status.value,
        "progress": job.progress, "blender_version": job.blender_version, "engine": job.engine,
        "worker_os": job.settings.worker_os,
    }
    if job.mode == "tiled":
        out |= {"mode": "tiled still", "frame": job.frame_start,
                "tiles_done": job.tiles_done, "tiles_total": job.tile_rows * job.tile_cols,
                "stitched": job.frames_done == 1}
    else:
        out |= {"frames": f"{job.frame_start}-{job.frame_end}" + (f" step {job.frame_step}" if job.frame_step > 1 else ""),
                "frames_done": job.frames_done, "frames_total": job.frames_total}
    if job.scenes:
        out["scenes"] = [{"scene": s.name, "frames": f"{s.frame_start}-{s.frame_end}", "folder": s.folder,
                          "frames_done": s.frames_done, "frames_total": s.frames_total} for s in job.scenes]
    if job.settings.output_format != "PNG" or job.settings.image:
        out["format"] = job.settings.output_format + (
            f" {job.settings.image.model_dump(exclude_none=True)}" if job.settings.image else "")
    if job.copy_dir:
        out["copied_to"] = job.copy_dir
        out["files_copied"] = job.files_copied
        if job.copy_error:
            out["copy_error"] = job.copy_error
    if job.make_video:
        out["video_ready"] = len(job.video_output_ids) >= max(1, len(job.scenes))
    if (eta := eta_seconds(job)) is not None:
        out["eta_seconds"] = eta
    if job.error:
        out["error"] = job.error
    return out


def project_summary(p: ProjectInfo) -> dict[str, Any]:
    out: dict[str, Any] = {"project_id": p.id, "file": p.filename, "status": p.status.value,
                           "blender_version": p.blender_version or p.blender_series}
    if p.error:
        out["error"] = p.error
    if i := p.inspection:
        out["scene"] = {
            "engine": i.engine, "frames": f"{i.frame_start}-{i.frame_end}", "current_frame": i.frame_current,
            "fps": i.fps, "resolution": f"{i.resolution_x}x{i.resolution_y} at {i.resolution_percentage}%",
            "samples": i.samples, "camera": i.camera, "uses_compositor": i.uses_compositor,
        }
        if len(i.scene_details) > 1:
            out["scenes"] = [{"name": d.name, "frames": f"{d.frame_start}-{d.frame_end}", "engine": d.engine,
                              "camera": d.camera, "active": d.name == i.scene} for d in i.scene_details]
        if i.missing_files or i.absolute_paths:
            out["warnings"] = {"missing_files": i.missing_files[:20], "absolute_paths": i.absolute_paths[:20],
                               "note": "these files will not reach the workers; renders may show missing textures"}
    return out


def create_server(client_factory: Callable[[], FarmClient]) -> MCPServer:
    server = MCPServer("blendstead", instructions=INSTRUCTIONS, version=__version__)
    state: dict[str, FarmClient] = {}

    def farm() -> FarmClient:
        if "client" not in state:
            state["client"] = client_factory()
        return state["client"]

    async def call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return await asyncio.to_thread(fn, *args, **kwargs)

    async def resolve_job(job_id: str) -> str:
        if len(job_id) == 32:
            return job_id
        jobs = await call(farm().list_jobs, None, 500)
        matches = [j.id for j in jobs if j.id.startswith(job_id)]
        if len(matches) != 1:
            raise ValueError(f"{'no' if not matches else 'several'} jobs match {job_id!r}")
        return matches[0]

    async def wait_project(project: ProjectInfo, ctx: Context | None, timeout_s: float) -> ProjectInfo:
        deadline = time.monotonic() + timeout_s
        while project.status is ProjectStatus.INSPECTING and time.monotonic() < deadline:
            if ctx:
                await ctx.report_progress(0, None, "a worker is checking the scene")
            await asyncio.sleep(2)
            project = await call(farm().get_project, project.id)
        return project

    # ------------------------------------------------------------------ projects
    @server.tool()
    async def upload_project(
        path: Annotated[str, Field(description="A .blend file, a .zip, or a project folder (zipped for you).")],
        main_blend: Annotated[str | None, Field(description="For zips/folders with several .blend files: the one to render, relative path.")] = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Upload a project and wait (up to 10 min) for a worker to inspect the scene.

        Returns the project id, the scene's frame range, engine and resolution, and
        warnings about files the workers will not have.
        """
        p = Path(path).expanduser()
        if not p.exists():
            raise ValueError(f"{p} does not exist on this machine")
        upload = zip_folder(p) if p.is_dir() else p
        project = await call(farm().upload_file, upload, main_blend=main_blend)
        project = await wait_project(project, ctx, 600)
        return project_summary(project)

    @server.tool(annotations=READ_ONLY)
    async def inspect_project(project_id: str) -> dict[str, Any]:
        """Scene details and warnings for an uploaded project."""
        return project_summary(await call(farm().get_project, project_id))

    def job_request(project_id: str, **opts: Any) -> JobCreate:
        frames = opts.pop("frames", None)
        if frames:
            opts["frame_start"], opts["frame_end"] = parse_frame_range(frames)
        return JobCreate(project_id=project_id, **{k: v for k, v in opts.items() if v is not None})

    @server.tool()
    async def submit_job(
        project_id: str,
        name: str | None = None,
        frames: Annotated[str | None, Field(description='Frame range like "1-250"; default: the scene\'s.')] = None,
        frame_step: int | None = None,
        chunk_size: Annotated[int | None, Field(description="Frames per task; default: sized from measured render time.")] = None,
        tiles: Annotated[str | None, Field(description='Render ONE still frame split into tiles, e.g. "4x4". Cycles only.')] = None,
        frame: Annotated[int | None, Field(description="The still frame to tile; default: the scene's current frame.")] = None,
        samples: int | None = None,
        resolution_pct: int | None = None,
        output_format: Annotated[Literal["PNG", "JPEG", "TIFF", "WEBP", "OPEN_EXR", "OPEN_EXR_MULTILAYER", "SCENE"] | None,
                                 Field(description="Default PNG. SCENE keeps each scene's own Output Properties.")] = None,
        cycles_device: str = "AUTO",
        worker_os: Literal["any", "windows", "macos", "linux"] = "any",
        engine: Literal["CYCLES", "EEVEE", "WORKBENCH"] | None = None,
        blender_version: Annotated[str | None, Field(description='e.g. "4.5" or "5.3.0"; default: the version the file was saved with.')] = None,
        make_video: Annotated[bool | None, Field(description="Also make an MP4 per scene from the frames (PNG/JPEG/TIFF/WebP only).")] = None,
        priority: int | None = None,
        scenes: Annotated[list[str] | None, Field(description="Scenes to render, each with its own frame range unless frames is given; default: the active scene. See inspect_project.")] = None,
        all_scenes: Annotated[bool | None, Field(description="Render every scene in the file.")] = None,
        color_depth: Annotated[Literal["8", "16", "32"] | None, Field(description="8/16 for PNG and TIFF, 16 (half)/32 (float) for EXR.")] = None,
        color_mode: Literal["BW", "RGB", "RGBA"] | None = None,
        quality: Annotated[int | None, Field(description="JPEG/WebP quality 0-100.")] = None,
        exr_codec: Literal["ZIP", "PIZ", "DWAA", "DWAB", "ZIPS", "RLE", "PXR24", "B44", "B44A", "NONE"] | None = None,
        copy_frames: Annotated[bool | None, Field(description="Copy finished frames to the farm's copy folder (e.g. a NAS); default: the farm's setting.")] = None,
        copy_subfolder: Annotated[str | None, Field(description="Folder inside the copy folder; default: the job name.")] = None,
    ) -> dict[str, Any]:
        """Start rendering an uploaded project."""
        image = {k: v for k, v in dict(color_depth=color_depth, color_mode=color_mode, quality=quality,
                                        exr_codec=exr_codec).items() if v is not None}
        req = job_request(project_id, name=name, frames=frames, frame_step=frame_step, chunk_size=chunk_size,
                          tiles=tiles, frame=frame, samples=samples, resolution_pct=resolution_pct,
                          output_format=output_format, engine=engine, cycles_device=cycles_device, worker_os=worker_os, blender_version=blender_version,
                          make_video=make_video, priority=priority, scenes=scenes, all_scenes=all_scenes,
                          image=image or None, copy_frames=copy_frames, copy_subfolder=copy_subfolder)
        try:
            job = await call(farm().submit_job, req)
        except FarmAPIError as exc:
            raise ValueError(f"the farm refused the job: {exc.detail}") from exc
        return job_summary(job)

    @server.tool()
    async def render_file(
        path: Annotated[str, Field(description="A .blend file, a .zip, or a project folder.")],
        frames: Annotated[str | None, Field(description='Frame range like "1-250"; default: the scene\'s.')] = None,
        tiles: Annotated[str | None, Field(description='Render ONE still frame split into tiles, e.g. "4x4". Cycles only.')] = None,
        frame: int | None = None,
        samples: int | None = None,
        resolution_pct: int | None = None,
        output_format: Annotated[Literal["PNG", "JPEG", "TIFF", "WEBP", "OPEN_EXR", "OPEN_EXR_MULTILAYER", "SCENE"] | None,
                                 Field(description="Default PNG. SCENE keeps each scene's own Output Properties.")] = None,
        cycles_device: str = "AUTO",
        worker_os: Literal["any", "windows", "macos", "linux"] = "any",
        engine: Literal["CYCLES", "EEVEE", "WORKBENCH"] | None = None,
        make_video: bool | None = None,
        name: str | None = None,
        main_blend: str | None = None,
        scenes: Annotated[list[str] | None, Field(description="Scenes to render; default: the active scene.")] = None,
        all_scenes: bool | None = None,
        copy_frames: bool | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Upload, inspect and start rendering in one step. Then use wait_for_job."""
        project = await upload_project(path, main_blend=main_blend, ctx=ctx)
        if project["status"] != ProjectStatus.READY.value:
            raise ValueError(f"the file cannot be rendered: {project.get('error') or project['status']}")
        job = await submit_job(project["project_id"], name=name, frames=frames, tiles=tiles, frame=frame,
                               samples=samples, resolution_pct=resolution_pct, output_format=output_format,
                               engine=engine, cycles_device=cycles_device, worker_os=worker_os, make_video=make_video, scenes=scenes, all_scenes=all_scenes,
                               copy_frames=copy_frames)
        return {"project": project, "job": job}

    # ------------------------------------------------------------------ jobs
    @server.tool(annotations=READ_ONLY)
    async def list_jobs(
        status: Literal["queued", "running", "paused", "done", "failed", "cancelled"] | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Recent jobs, newest first."""
        jobs = await call(farm().list_jobs, JobStatus(status) if status else None, limit)
        return [job_summary(j) for j in jobs]

    @server.tool(annotations=READ_ONLY)
    async def get_job(job_id: str) -> dict[str, Any]:
        """A job's status and progress; failed chunks come with the end of their Blender log."""
        job_id = await resolve_job(job_id)
        job, tasks = await asyncio.gather(call(farm().get_job, job_id), call(farm().list_tasks, job_id))
        out = job_summary(job)
        counts: dict[str, int] = {}
        for t in tasks:
            counts[t.status.value] = counts.get(t.status.value, 0) + 1
        out["tasks"] = counts
        failed = [t for t in tasks if t.status is TaskStatus.FAILED or (t.error and t.status is TaskStatus.QUEUED)]
        details = []
        for t in failed[:5]:
            log = await call(farm().get_task_log, t.id)
            details.append({"task_id": t.id, "kind": t.kind.value, "frames": t.frames, "status": t.status.value,
                            "attempts": f"{t.attempts}/{t.max_attempts}", "error": t.error,
                            "log_tail": "\n".join(log.splitlines()[-15:])})
        if details:
            out["problems"] = details
        return out

    @server.tool(annotations=READ_ONLY)
    async def wait_for_job(
        job_id: str,
        timeout_s: Annotated[float, Field(ge=1, le=600, description="Give up waiting after this long (max 600).")] = 300,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Wait until the job is done, failed or cancelled, or the timeout passes.

        Returns the job either way; call again to keep waiting.
        """
        job_id = await resolve_job(job_id)
        deadline = time.monotonic() + timeout_s
        while True:
            job = await call(farm().get_job, job_id)
            if ctx:
                done = job.tiles_done if job.mode == "tiled" else job.frames_done
                total = job.tile_rows * job.tile_cols if job.mode == "tiled" else job.frames_total
                await ctx.report_progress(job.progress, 1.0, f"{job.status.value}: {done}/{total}")
            if job.status in (JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELLED) or time.monotonic() >= deadline:
                out = job_summary(job)
                out["finished"] = job.status in (JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELLED)
                return out
            await asyncio.sleep(min(3.0, max(0.0, deadline - time.monotonic())))

    @server.tool(annotations=ToolAnnotations(destructive_hint=True))
    async def control_job(
        job_id: str,
        action: Annotated[Literal["pause", "resume", "cancel", "retry-failed"],
                          Field(description="cancel stops running chunks; rendered frames are kept.")],
    ) -> dict[str, Any]:
        """Pause, resume, cancel or retry the failed chunks of a job."""
        job_id = await resolve_job(job_id)
        data = await call(farm()._request, "POST", f"/api/jobs/{job_id}/{action}")
        return job_summary(JobInfo.model_validate(data))

    @server.tool(annotations=READ_ONLY)
    async def get_task_log(task_id: str, tail: Annotated[int, Field(ge=1, le=2000)] = 200) -> str:
        """The last lines of a task's Blender output."""
        log = await call(farm().get_task_log, task_id)
        return "\n".join(log.splitlines()[-tail:]) or "(no log yet)"

    @server.tool(annotations=READ_ONLY)
    async def list_outputs(job_id: str) -> list[dict[str, Any]]:
        """Files a job produced: frames, tiles (for tiled stills) and video."""
        job_id = await resolve_job(job_id)
        outs = await call(farm().list_outputs, job_id)
        return [{"output_id": o.id, "kind": o.kind, "frame": o.frame, "file": o.path or o.filename,
                 "scene": o.scene, "bytes": o.size} for o in outs]

    @server.tool()
    async def download_results(
        job_id: str,
        dest_dir: Annotated[str, Field(description="Folder on this machine; created if missing.")],
        what: Annotated[str, Field(description='"all" (zip of frames), "final" (stitched still / last frame), "video", or "frames:10-20".')] = "all",
    ) -> dict[str, Any]:
        """Save a job's results to a local folder and return the file paths."""
        job_id = await resolve_job(job_id)
        dest = Path(dest_dir).expanduser()
        dest.mkdir(parents=True, exist_ok=True)
        job = await call(farm().get_job, job_id)
        if what == "all":
            path = dest / f"{job.name.replace(' ', '_').replace('/', '_')}.zip"
            await call(farm().download_job_zip, job_id, path)
            return {"files": [str(path)]}
        outputs = await call(farm().list_outputs, job_id)
        if what == "video":
            videos = [o for o in outputs if o.kind == "video"]
            if not videos:
                raise ValueError("this job has no video (submit with make_video=true)")
            paths = []
            for v in videos:
                path = dest / (f"{job_id[:8]}_{v.scene}.mp4" if len(videos) > 1 and v.scene else f"{job_id[:8]}.mp4")
                paths.append(str(await call(farm().download_output, job_id, v.id, path)))
            return {"files": paths}
        frames = [o for o in outputs if o.kind == "frame"]
        if what == "final":
            frames = frames[-1:]
        elif what.startswith("frames:"):
            start, end = parse_frame_range(what.removeprefix("frames:"))
            frames = [o for o in frames if o.frame is not None and start <= o.frame <= end]
        else:
            raise ValueError('what must be "all", "final", "video" or "frames:a-b"')
        if not frames:
            raise ValueError("no matching frames have been rendered yet")
        paths = []
        for o in frames:
            target = dest / (o.path or o.filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            paths.append(str(await call(farm().download_output, job_id, o.id, target)))
        return {"files": paths}

    # Images and text, not data: no structured output (it cannot carry an image).
    @server.tool(annotations=READ_ONLY, structured_output=False)
    async def get_preview(
        job_id: str,
        frame: Annotated[int | None, Field(description="Which frame; default: the last rendered one.")] = None,
        scene: Annotated[str | None, Field(description="For jobs with several scenes: which scene.")] = None,
    ) -> list[Any]:
        """A small JPEG preview of a rendered frame, so you can look at the result.

        EXR frames have no preview; download them instead.
        """
        job_id = await resolve_job(job_id)
        outs = [o for o in await call(farm().list_outputs, job_id) if o.kind == "frame"]
        if scene is not None:
            outs = [o for o in outs if o.scene == scene]
        if frame is not None:
            outs = [o for o in outs if o.frame == frame]
        if not outs:
            return ["No rendered frame to preview yet" + (f" for frame {frame}." if frame is not None else ".")]
        out = outs[-1]
        if not out.has_thumb:
            return [f"Frame {out.frame} is {out.filename}, which has no preview (EXR); use download_results."]
        resp = await call(farm()._http.get, f"/api/jobs/{job_id}/outputs/{out.id}/thumb", headers=farm()._auth)
        if resp.status_code != 200:
            return [f"Could not load the preview: HTTP {resp.status_code}"]
        return [f"Frame {out.frame} ({out.path or out.filename}, preview scaled to fit 480 px):",
                Image(data=resp.content, format="jpeg")]

    # ------------------------------------------------------------------ workers, Blender
    @server.tool(annotations=READ_ONLY)
    async def list_workers() -> list[dict[str, Any]]:
        """Workers, their state, hardware, what they can render and their Blender versions."""
        result = []
        for w in await call(farm().list_workers):
            c = w.capabilities
            result.append({
                "worker_id": w.id, "name": w.name, "status": w.status.value, "os": f"{c.os}-{c.arch}",
                "gpus": [g.name for g in c.gpus], "cycles_backend": c.backends[0] if c.backends else "CPU",
                "engines": c.engines if c.probed else "not probed yet", "blender": c.blender_versions,
                "current_task": w.current_task_id, "progress": w.progress,
                "off_at": w.off_at, "off_stop_now": w.off_stop_now,
            })
        return result

    @server.tool()
    async def set_worker(
        worker_id: str,
        enabled: Annotated[bool | None, Field(description="false: take no work at all.")] = None,
        drain: Annotated[bool | None, Field(description="true: finish the current chunk, then take no more.")] = None,
        off_at: Annotated[str | None, Field(
            pattern=OFF_AT_PATTERN,
            description='Turn the worker off every day at this time, "HH:MM" (24-hour, coordinator\'s '
                        'clock). It stays off until turned on again. "" removes the schedule.')] = None,
        off_stop_now: Annotated[bool | None, Field(
            description="At off_at: true stops a running chunk and requeues it, false lets it finish.")] = None,
    ) -> dict[str, Any]:
        """Turn a worker on or off, let it finish its current chunk and stop, or turn it off daily at a set time."""
        w = await call(farm().update_worker, worker_id, WorkerUpdate(
            enabled=enabled, draining=drain, off_at=off_at, off_stop_now=off_stop_now))
        return {"worker_id": w.id, "name": w.name, "status": w.status.value,
                "off_at": w.off_at, "off_stop_now": w.off_stop_now}

    @server.tool(annotations=READ_ONLY)
    async def list_blender_versions() -> list[dict[str, Any]]:
        """Blender builds the farm knows of (filled in as projects need them)."""
        return await call(farm()._request, "GET", "/api/blender/versions")

    @server.tool()
    async def prefetch_blender(version: Annotated[str, Field(description='"4.5" (newest 4.5.x) or "5.3.0".')]) -> str:
        """Ask every worker to download a Blender version now, before a job needs it."""
        exact = await call(farm().prefetch_blender, version)
        return f"Workers will download Blender {exact}."

    # ------------------------------------------------------------------ resources
    @server.resource("blendstead://jobs/{job_id}", mime_type="application/json")
    async def job_resource(job_id: str) -> dict[str, Any]:
        """Live state of a job."""
        return job_summary(await call(farm().get_job, job_id))

    @server.resource("blendstead://workers", mime_type="application/json")
    async def workers_resource() -> list[dict[str, Any]]:
        """All workers."""
        return await list_workers()

    @server.resource("blendstead://tasks/{task_id}/log", mime_type="text/plain")
    async def task_log_resource(task_id: str) -> str:
        """Full Blender log of a task."""
        return await call(farm().get_task_log, task_id)

    # ------------------------------------------------------------------ prompts
    @server.prompt()
    async def diagnose_failed_job(job_id: str) -> str:
        """Gather what is known about a failed job so the model can explain it and suggest a fix."""
        info = await get_job(job_id)
        job = await call(farm().get_job, info["job_id"])
        project = project_summary(await call(farm().get_project, job.project_id))
        workers = await list_workers()
        return (
            "A BlendStead render job has problems. Explain the most likely cause in plain words and "
            "suggest a concrete fix (scene setting, job setting, or worker problem). Say which "
            "evidence supports it.\n\n"
            f"Job: {info}\n\nScene inspection: {project}\n\nWorkers: {workers}"
        )

    @server.prompt()
    async def estimate_render(project_id: str) -> str:
        """Estimate render time for a project from finished jobs of the same project."""
        project = project_summary(await call(farm().get_project, project_id))
        history = []
        for j in await call(farm().list_jobs, JobStatus.DONE, 200):
            if j.project_id == project_id and j.started_at and j.finished_at and j.frames_done:
                secs = (j.finished_at - j.started_at).total_seconds()
                history.append({"job": j.name, "frames": j.frames_done, "seconds": round(secs),
                                "settings": j.settings.model_dump(exclude_none=True)})
        workers = [w for w in await list_workers() if w["status"] != "offline"]
        return (
            "Estimate how long rendering this project will take on the farm, and how the settings "
            "(samples, resolution, frame count) change it. Use the history if there is any; otherwise "
            "say what a short test render would tell us.\n\n"
            f"Project: {project}\n\nFinished jobs of this project: {history or 'none'}\n\n"
            f"Workers available: {len(workers)} {[w['name'] + ' ' + str(w['gpus']) for w in workers]}"
        )

    return server


def env_client() -> FarmClient:
    url, token = os.environ.get("BLENDSTEAD_URL"), os.environ.get("BLENDSTEAD_TOKEN")
    if not token:
        raise RuntimeError("set BLENDSTEAD_TOKEN (blendstead-coordinator --show-token prints it)")
    if not url:
        from blendstead_core.discovery import discover

        url = next((u for c in discover(timeout_s=5) if (u := c.reachable_url())), None)
        if not url:
            raise RuntimeError("no coordinator found on the LAN; set BLENDSTEAD_URL")
    return FarmClient(url, token, timeout=120)


def main() -> None:
    parser = argparse.ArgumentParser(prog="blendstead-mcp", description="BlendStead MCP server.")
    parser.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8421)
    args = parser.parse_args()
    import logging

    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request otherwise
    server = create_server(env_client)
    if args.http:
        server.run("streamable-http", host=args.host, port=args.port)
    else:
        server.run()


if __name__ == "__main__":
    main()
