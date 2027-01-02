"""``blendstead`` command-line client.

Connection: ``--url`` / ``BLENDSTEAD_URL`` (found on the LAN by mDNS if neither is
set) and ``--token`` / ``BLENDSTEAD_TOKEN``.
"""

from __future__ import annotations

import sys
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from blendstead_core.client import FarmAPIError, FarmClient
from blendstead_core.frames import parse_frame_range
from blendstead_core.schemas import JobCreate, JobInfo, JobStatus, ProjectStatus, WebhookCreate

app = typer.Typer(help="Submit and manage renders on a BlendStead render farm.", no_args_is_help=True,
                  pretty_exceptions_enable=False)
hooks_app = typer.Typer(help="Notifications sent to webhooks (ntfy, Discord, Slack, JSON).", no_args_is_help=True)
app.add_typer(hooks_app, name="webhooks")

_state: dict = {}


@app.callback()
def connect(
    url: Annotated[str | None, typer.Option(envvar="BLENDSTEAD_URL", help="Coordinator URL; found by mDNS if omitted.")] = None,
    token: Annotated[str | None, typer.Option(envvar="BLENDSTEAD_TOKEN", help="Farm token.")] = None,
) -> None:
    _state["url"], _state["token"] = url, token


def farm() -> FarmClient:
    if "client" in _state:
        return _state["client"]
    url, token = _state.get("url"), _state.get("token")
    if not token:
        raise typer.BadParameter("set --token or BLENDSTEAD_TOKEN (blendstead-coordinator --show-token prints it)")
    if not url:
        from blendstead_core.discovery import discover

        for found in discover(timeout_s=5):
            if url := found.reachable_url():
                break
        if not url:
            raise typer.BadParameter("no coordinator found on the LAN; set --url or BLENDSTEAD_URL")
    _state["client"] = FarmClient(url, token, timeout=120)
    return _state["client"]


def fail(message: str) -> None:
    typer.secho(message, fg="red", err=True)
    raise typer.Exit(1)


def describe(job: JobInfo) -> str:
    if job.mode == "tiled":
        amount = f"{job.tiles_done}/{job.tile_rows * job.tile_cols} tiles" + (", stitched" if job.frames_done else "")
    else:
        amount = f"{job.frames_done}/{job.frames_total} frames"
        if len(job.scenes) > 1:
            amount += f", {len(job.scenes)} scenes"
    extra = f"  ({job.error})" if job.error else ""
    return f"{job.id[:8]}  {job.status.value:<9} {amount:<22} {job.name}{extra}"


def resolve_job(client: FarmClient, job: str) -> str:
    """Accept a full id or a unique prefix (as printed by `blendstead jobs`)."""
    if len(job) == 32:
        return job
    matches = [j.id for j in client.list_jobs(limit=500) if j.id.startswith(job)]
    if len(matches) != 1:
        fail(f"{'no' if not matches else 'several'} jobs match {job!r}")
    return matches[0]


def wait(client: FarmClient, job_id: str, timeout: float) -> JobInfo:
    last = None

    def show(j: JobInfo) -> None:
        nonlocal last
        line = describe(j)
        if line != last:
            last = line
            typer.echo(line)

    return client.wait_for_job(job_id, timeout=timeout, poll=2, on_update=show)


# --------------------------------------------------------------------------- submit
@app.command()
def submit(
    file: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help=".blend or .zip of the project")],
    frames: Annotated[str | None, typer.Option(help='Frame range, e.g. "1-250"; default: the scene\'s.')] = None,
    step: Annotated[int, typer.Option(help="Render every nth frame.")] = 1,
    chunk: Annotated[int | None, typer.Option(help="Frames per chunk; default: sized from render time.")] = None,
    tiles: Annotated[str | None, typer.Option(help='Render one still frame as tiles, e.g. "4x4" (Cycles).')] = None,
    frame: Annotated[int | None, typer.Option(help="The frame to tile; default: the scene's current frame.")] = None,
    cycles_device: Annotated[str, typer.Option(help="AUTO, CPU, GPU or comma-separated GPU backends")] = "AUTO",
    worker_os: Annotated[str, typer.Option(help="any, windows, macos or linux. Matching OS alone does not guarantee identical renders; match Blender versions, settings and devices too.")] = "any",
    engine: Annotated[str | None, typer.Option(help="CYCLES, EEVEE or WORKBENCH; default: the scene's.")] = None,
    samples: Annotated[int | None, typer.Option()] = None,
    resolution: Annotated[int | None, typer.Option(help="Resolution percentage.")] = None,
    format: Annotated[str, typer.Option(
        help="PNG (default), JPEG, TIFF, WEBP, OPEN_EXR, OPEN_EXR_MULTILAYER, or SCENE for each scene's own setting.")] = "PNG",
    depth: Annotated[str | None, typer.Option(help="Colour depth: 8 or 16 (PNG, TIFF); 16 or 32 (EXR).")] = None,
    color: Annotated[str | None, typer.Option(help="BW, RGB or RGBA.")] = None,
    quality: Annotated[int | None, typer.Option(help="JPEG or WebP quality, 0-100.")] = None,
    compression: Annotated[int | None, typer.Option(help="PNG compression, 0-100.")] = None,
    exr_codec: Annotated[str | None, typer.Option(help="ZIP, PIZ, DWAA, DWAB, ZIPS, RLE, PXR24, B44, B44A or NONE.")] = None,
    scene: Annotated[list[str] | None, typer.Option(
        help="Scene to render; repeat for several (each with its own frame range unless --frames).")] = None,
    all_scenes: Annotated[bool, typer.Option("--all-scenes", help="Render every scene in the file.")] = False,
    copy: Annotated[bool | None, typer.Option(
        "--copy/--no-copy", help="Copy finished frames to the farm's copy folder (default: the farm's setting).")] = None,
    copy_to: Annotated[str | None, typer.Option(help="Folder inside the copy folder (default: the job name).")] = None,
    video: Annotated[bool, typer.Option(help="Also make an MP4 from the frames.")] = False,
    name: Annotated[str | None, typer.Option()] = None,
    main_blend: Annotated[str | None, typer.Option(help="For zips with several .blend files.")] = None,
    priority: Annotated[int, typer.Option()] = 0,
    allow_scripts: Annotated[bool, typer.Option(help="Run Python saved in the .blend (trusted files only).")] = False,
    wait_done: Annotated[bool, typer.Option("--wait", help="Wait for the render to finish.")] = False,
    download: Annotated[Path | None, typer.Option(help="Wait, then save the frames zip here.")] = None,
    timeout: Annotated[float, typer.Option(help="Seconds to wait.")] = 24 * 3600,
) -> None:
    """Upload a project and start a render."""
    client = farm()
    typer.echo(f"Uploading {file.name} ({file.stat().st_size / 1e6:.1f} MB)...")
    project = client.upload_file(file, main_blend=main_blend)
    if project.status is ProjectStatus.INSPECTING:
        typer.echo("Checking the scene on a worker (the first time, it may download Blender)...")
        project = client.wait_for_project(project.id, timeout=1800, poll=2)
    if project.status is not ProjectStatus.READY:
        fail(f"The file cannot be rendered: {project.error}")
    insp = project.inspection
    if insp and (insp.missing_files or insp.absolute_paths):
        typer.secho(f"Warning: {len(insp.missing_files)} missing files, {len(insp.absolute_paths)} absolute paths",
                    fg="yellow", err=True)
    start = end = None
    if frames:
        start, end = parse_frame_range(frames)
    image = {k: v for k, v in dict(color_depth=depth, color_mode=color and color.upper(), quality=quality,
                                    compression=compression, exr_codec=exr_codec and exr_codec.upper()).items()
             if v is not None}
    try:
        job = client.submit_job(JobCreate(
            project_id=project.id, name=name, frame_start=start, frame_end=end, frame_step=step,
            chunk_size=chunk, tiles=tiles, frame=frame, engine=engine, cycles_device=cycles_device, worker_os=worker_os, samples=samples,
            resolution_pct=resolution, output_format=format.upper(), image=image or None, make_video=video,
            priority=priority, allow_scripts=allow_scripts, scenes=scene or None, all_scenes=all_scenes,
            copy_frames=copy, copy_subfolder=copy_to,
        ))
    except FarmAPIError as exc:
        fail(f"Could not start the render: {exc.detail}")
    except ValueError as exc:  # pydantic: a value the farm does not accept
        fail(f"Could not start the render: {exc}")
    if job.copy_dir:
        typer.echo(f"Finished frames are copied to {job.copy_dir}")
    typer.echo(f"Started {describe(job)}")
    if wait_done or download:
        job = wait(client, job.id, timeout)
        if job.status is not JobStatus.DONE:
            fail(f"Render ended as {job.status.value}")
        if download:
            client.download_job_zip(job.id, download)
            typer.echo(f"Saved {download}")


# --------------------------------------------------------------------------- jobs
@app.command()
def jobs(
    status: Annotated[JobStatus | None, typer.Option(help="Only jobs in this state.")] = None,
    limit: Annotated[int, typer.Option()] = 20,
) -> None:
    """List recent jobs."""
    for j in farm().list_jobs(status=status, limit=limit):
        typer.echo(describe(j))


@app.command()
def status(job: Annotated[str, typer.Argument(help="Job id or prefix.")]) -> None:
    """Show a job and its chunks."""
    client = farm()
    info = client.get_job(resolve_job(client, job))
    typer.echo(describe(info))
    names = {w.id: w.name for w in client.list_workers()}
    for t in client.list_tasks(info.id):
        what = ("stitch" if t.kind.value == "merge" else "video" if t.kind.value == "encode"
                else f"frames {t.frames[0]}-{t.frames[-1]}" if len(t.frames) > 1 else f"frame {t.frames[0]}")
        worker = names.get(t.worker_id, "") if t.worker_id else ""
        err = f"  {t.error}" if t.error and t.status.value != "done" else ""
        typer.echo(f"  {t.id[:8]}  {t.status.value:<9} {what:<16} {worker}{err}")


@app.command("wait")
def wait_cmd(job: Annotated[str, typer.Argument()], timeout: Annotated[float, typer.Option()] = 24 * 3600) -> None:
    """Wait until a job finishes; exit code 1 unless it finished well."""
    client = farm()
    info = wait(client, resolve_job(client, job), timeout)
    if info.status is not JobStatus.DONE:
        raise typer.Exit(1)


@app.command()
def download(
    job: Annotated[str, typer.Argument()],
    out: Annotated[Path, typer.Option("-o", "--out", help="Zip file (frames) or .mp4 (video).")] = Path("frames.zip"),
    video: Annotated[bool, typer.Option(help="Download the job's MP4 instead of the frames.")] = False,
) -> None:
    """Download a job's frames as a zip, or its video (one per scene: <name>_<scene>.mp4)."""
    client = farm()
    job_id = resolve_job(client, job)
    if video:
        info = client.get_job(job_id)
        if not info.video_output_ids:
            fail("this job has no video")
        if len(info.video_output_ids) > 1:
            by_id = {o.id: o for o in client.list_outputs(job_id)}
            for vid in info.video_output_ids:
                target = out.with_name(f"{out.stem}_{by_id[vid].scene or vid[:6]}{out.suffix}")
                client.download_output(job_id, vid, target)
                typer.echo(f"Saved {target}")
            return
        client.download_output(job_id, info.video_output_ids[0], out)
    else:
        client.download_job_zip(job_id, out)
    typer.echo(f"Saved {out}")


@app.command()
def logs(task: Annotated[str, typer.Argument(help="Task id (from `blendstead status`).")]) -> None:
    """Print the Blender log of a task."""
    client = farm()
    if len(task) < 32:  # find the full id from recent jobs
        for j in client.list_jobs(limit=50):
            ids = [t.id for t in client.list_tasks(j.id) if t.id.startswith(task)]
            if ids:
                task = ids[0]
                break
    typer.echo(client.get_task_log(task))


def _control(job: str, action: str) -> None:
    client = farm()
    job_id = resolve_job(client, job)
    data = client._request("POST", f"/api/jobs/{job_id}/{action}")
    typer.echo(describe(JobInfo.model_validate(data)))


@app.command()
def pause(job: str) -> None:
    """Pause a job: running chunks finish, no new ones start."""
    _control(job, "pause")


@app.command()
def resume(job: str) -> None:
    """Resume a paused job."""
    _control(job, "resume")


@app.command()
def cancel(job: str) -> None:
    """Cancel a job; frames already rendered are kept."""
    _control(job, "cancel")


@app.command()
def retry(job: str) -> None:
    """Queue a job's failed chunks again."""
    _control(job, "retry-failed")


# --------------------------------------------------------------------------- workers, blender
@app.command()
def workers() -> None:
    """List workers and what they can render."""
    for w in farm().list_workers():
        c = w.capabilities
        gpu = ", ".join(g.name for g in c.gpus) or "CPU"
        engines = ",".join(c.engines) if c.probed else "not probed yet"
        typer.echo(f"{w.name:<16} {w.status.value:<9} {c.os}-{c.arch:<6} {gpu:<28} {engines:<24} "
                   f"Blender {', '.join(c.blender_versions) or '-'}")


@app.command()
def prefetch(version: Annotated[str, typer.Argument(help='e.g. "4.5" (newest 4.5.x) or "5.3.0".')]) -> None:
    """Ask every worker to download a Blender version now."""
    typer.echo(f"Workers will download Blender {farm().prefetch_blender(version)}.")


# --------------------------------------------------------------------------- webhooks
@hooks_app.command("list")
def hooks_list() -> None:
    """List webhooks and their last delivery."""
    for h in farm()._request("GET", "/api/webhooks"):
        events = ",".join(h["events"]) or "all events"
        typer.echo(f"{h['id'][:8]}  {h['kind']:<7} {'on ' if h['enabled'] else 'off'} {h['name']:<20} "
                   f"{events}  last: {h['last_status'] or 'never sent'}")


@hooks_app.command("add")
def hooks_add(
    name: str,
    url: str,
    kind: Annotated[str, typer.Option(help="json, ntfy, discord or slack.")] = "json",
    events: Annotated[str | None, typer.Option(help="Comma-separated, e.g. job.done,job.failed; default all.")] = None,
    secret: Annotated[str | None, typer.Option(help="json only: sign bodies with HMAC-SHA256.")] = None,
) -> None:
    """Add a webhook, e.g. `blendstead webhooks add phone https://ntfy.sh/my-topic --kind ntfy`."""
    body = WebhookCreate(name=name, url=url, kind=kind, secret=secret,  # type: ignore[arg-type]
                         events=[e.strip() for e in events.split(",")] if events else [])
    h = farm()._request("POST", "/api/webhooks", json=body.model_dump())
    typer.echo(f"Added {h['id'][:8]} {h['name']}. Test it with: blendstead webhooks test {h['id'][:8]}")


def _hook_id(prefix: str) -> str:
    ids = [h["id"] for h in farm()._request("GET", "/api/webhooks") if h["id"].startswith(prefix)]
    if len(ids) != 1:
        fail(f"{'no' if not ids else 'several'} webhooks match {prefix!r}")
    return ids[0]


@hooks_app.command("test")
def hooks_test(hook: str) -> None:
    """Send a test notification."""
    h = farm()._request("POST", f"/api/webhooks/{_hook_id(hook)}/test")
    typer.echo(f"{h['name']}: {h['last_status']}")


@hooks_app.command("remove")
def hooks_remove(hook: str) -> None:
    """Delete a webhook."""
    farm()._request("DELETE", f"/api/webhooks/{_hook_id(hook)}")
    typer.echo("Removed.")


# --------------------------------------------------------------------------- keep / storage


@app.command()
def keep(job: str) -> None:
    """Never remove this job's results in automatic cleanup."""
    _control(job, "keep")


@app.command()
def unkeep(job: str) -> None:
    """Let automatic cleanup remove this job again once it is old enough."""
    _control(job, "unkeep")


storage_app = typer.Typer(help="Disk use on the coordinator, and when old results are removed.", no_args_is_help=True)
app.add_typer(storage_app, name="storage")


def _gb(n: int) -> str:
    return f"{n / 1024**3:.1f} GB"


@storage_app.command("show")
def storage_show() -> None:
    """Disk use and the cleanup policy."""
    from blendstead_core.schemas import StorageInfo

    info = StorageInfo.model_validate(farm()._request("GET", "/api/storage"))
    u, p = info.usage, info.policy
    typer.echo(f"Results {_gb(u.results_bytes)}, projects {_gb(u.projects_bytes)}, uploads {_gb(u.uploads_bytes)}"
               f" = {_gb(info.farm_bytes)}" + (f" of {p.max_storage_gb:g} GB allowed" if p.max_storage_gb else ""))
    typer.echo(f"Blender builds for LAN workers {_gb(u.blender_cache_bytes)}"
               + (f" of {p.blender_cache_gb:g} GB allowed" if p.blender_cache_gb else ""))
    typer.echo(f"Free on the coordinator's disk: {_gb(u.disk_free_bytes)}")
    typer.echo("Finished jobs are removed after "
               + (f"{p.retention_days:g} days" if p.retention_days else "never (no age limit)"))
    if info.last_cleanup:
        c = info.last_cleanup
        typer.echo(f"Last cleanup {c.finished_at:%Y-%m-%d %H:%M}: {len(c.jobs)} jobs, {len(c.projects)} projects, "
                   f"{len(c.blender_builds)} Blender builds, {_gb(c.freed_bytes)} freed")


@storage_app.command("policy")
def storage_policy(
    days: Annotated[float, typer.Option(help="Remove finished jobs older than this; 0 = never.")] = 0,
    max_gb: Annotated[float, typer.Option(help="Keep results + projects under this; 0 = no limit.")] = 0,
    blender_gb: Annotated[float, typer.Option(help="Keep LAN Blender builds under this; 0 = no limit.")] = 30,
) -> None:
    """Set when old results are removed (replaces the whole policy)."""
    body = {"retention_days": days or None, "max_storage_gb": max_gb or None, "blender_cache_gb": blender_gb or None}
    farm()._request("PUT", "/api/storage/policy", json=body)
    storage_show()


@storage_app.command("cleanup")
def storage_cleanup(
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Only list what would be removed.")] = False,
) -> None:
    """Apply the policy now instead of waiting for the next automatic pass."""
    from blendstead_core.schemas import CleanupReport

    r = CleanupReport.model_validate(farm()._request("POST", "/api/storage/cleanup", params={"dry_run": dry_run}))
    verb = "Would remove" if r.dry_run else "Removed"
    typer.echo(f"{verb} {len(r.jobs)} jobs, {len(r.projects)} projects, {r.uploads} unfinished uploads, "
               f"{len(r.blender_builds)} Blender builds: {_gb(r.freed_bytes)}")
    for name in r.jobs + r.projects + r.blender_builds:
        typer.echo(f"  {name}")
    if r.over_limit:
        typer.secho("Still over the size limit: the rest is running, queued or kept.", fg="yellow")


# --------------------------------------------------------------------------- services

service_app = typer.Typer(help="Start the worker or coordinator automatically (at boot or login).",
                          no_args_is_help=True)
app.add_typer(service_app, name="service")
class ServiceRole(StrEnum):
    worker = "worker"
    coordinator = "coordinator"


class StartAt(StrEnum):
    boot = "boot"
    logon = "logon"


Role = Annotated[ServiceRole, typer.Argument(help="worker or coordinator")]


def _service(role: str, start: str | None, args: list[str], env: list[str] | None):
    from . import service

    start = start or ("logon" if sys.platform == "darwin" else "boot")
    extra = {}
    for item in env or []:
        key, sep, value = item.partition("=")
        if not sep:
            raise typer.BadParameter(f"--env takes KEY=VALUE, got {item!r}")
        extra[key] = value
    program = [service.find_program(role), *args]
    return service.Service(role, start, program, service.service_env(role, _state.get("token"), extra))


@service_app.command("install", context_settings={"allow_extra_args": True, "ignore_unknown_options": True})
def service_install(
    ctx: typer.Context,
    role: Role,
    start: Annotated[StartAt | None, typer.Option(help="When to start (default: boot; logon on macOS).")] = None,
    env: Annotated[list[str] | None, typer.Option(help="Extra KEY=VALUE for the service; repeatable.")] = None,
    show: Annotated[bool, typer.Option("--print", help="Show the files it would write, change nothing.")] = False,
) -> None:
    """Install and start a service. Arguments after -- go to the program, e.g. -- --name gpu-box.

    BLENDSTEAD_* variables set now (and --token) are saved for the service.
    """
    from . import service

    try:
        svc = _service(role.value, start.value if start else None, list(ctx.args), env)
        if show:
            for path, text in svc.files().items():
                typer.secho(f"# {path}", fg="cyan")
                token = svc.env.get("BLENDSTEAD_TOKEN")
                typer.echo(text.replace(token, "<token>") if token else text)
            return
        for line in service.install(svc):
            typer.echo(line)
    except service.ServiceError as exc:
        fail(str(exc))
    typer.echo(f"Runs: {service.describe_command(svc.program)}")
    typer.echo(f"Settings saved: {', '.join(sorted(svc.env)) or 'none'}")
    typer.echo(f"Log: {svc.log_file}" if sys.platform != "linux" else f"Log: journalctl --user -u {svc.name}")


@service_app.command("uninstall")
def service_uninstall(role: Role) -> None:
    """Stop and remove a service installed with `blendstead service install`."""
    from . import service

    svc = service.Service(role.value, "boot", [], {})
    for line in service.uninstall(svc) or ["nothing to remove"]:
        typer.echo(line)


@service_app.command("status")
def service_status(role: Role) -> None:
    """Whether the service is installed and running."""
    from . import service

    typer.echo(service.status(service.Service(role.value, "boot", [], {})))


def main() -> None:  # pragma: no cover
    try:
        app()
    except FarmAPIError as exc:
        typer.secho(f"Farm error {exc.status_code}: {exc.detail}", fg="red", err=True)
        sys.exit(1)


if __name__ == "__main__":  # pragma: no cover
    main()

