"""``blendfarm`` command-line client.

Connection: ``--url`` / ``BLENDFARM_URL`` (found on the LAN by mDNS if neither is
set) and ``--token`` / ``BLENDFARM_TOKEN``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer

from blendfarm_core.client import FarmAPIError, FarmClient
from blendfarm_core.frames import parse_frame_range
from blendfarm_core.schemas import JobCreate, JobInfo, JobStatus, ProjectStatus, WebhookCreate

app = typer.Typer(help="Submit and manage renders on a BlendFarm render farm.", no_args_is_help=True,
                  pretty_exceptions_enable=False)
hooks_app = typer.Typer(help="Notifications sent to webhooks (ntfy, Discord, Slack, JSON).", no_args_is_help=True)
app.add_typer(hooks_app, name="webhooks")

_state: dict = {}


@app.callback()
def connect(
    url: Annotated[str | None, typer.Option(envvar="BLENDFARM_URL", help="Coordinator URL; found by mDNS if omitted.")] = None,
    token: Annotated[str | None, typer.Option(envvar="BLENDFARM_TOKEN", help="Farm token.")] = None,
) -> None:
    _state["url"], _state["token"] = url, token


def farm() -> FarmClient:
    if "client" in _state:
        return _state["client"]
    url, token = _state.get("url"), _state.get("token")
    if not token:
        raise typer.BadParameter("set --token or BLENDFARM_TOKEN (blendfarm-coordinator --show-token prints it)")
    if not url:
        from blendfarm_core.discovery import discover

        for found in discover(timeout_s=5):
            if url := found.reachable_url():
                break
        if not url:
            raise typer.BadParameter("no coordinator found on the LAN; set --url or BLENDFARM_URL")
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
    extra = f"  ({job.error})" if job.error else ""
    return f"{job.id[:8]}  {job.status.value:<9} {amount:<22} {job.name}{extra}"


def resolve_job(client: FarmClient, job: str) -> str:
    """Accept a full id or a unique prefix (as printed by `blendfarm jobs`)."""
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
    engine: Annotated[str | None, typer.Option(help="CYCLES, EEVEE or WORKBENCH; default: the scene's.")] = None,
    samples: Annotated[int | None, typer.Option()] = None,
    resolution: Annotated[int | None, typer.Option(help="Resolution percentage.")] = None,
    format: Annotated[str, typer.Option(help="PNG, OPEN_EXR, OPEN_EXR_MULTILAYER, JPEG, TIFF.")] = "PNG",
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
    try:
        job = client.submit_job(JobCreate(
            project_id=project.id, name=name, frame_start=start, frame_end=end, frame_step=step,
            chunk_size=chunk, tiles=tiles, frame=frame, engine=engine, samples=samples,
            resolution_pct=resolution, output_format=format, make_video=video, priority=priority,
            allow_scripts=allow_scripts,
        ))
    except FarmAPIError as exc:
        fail(f"Could not start the render: {exc.detail}")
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
    """Download a job's frames as a zip, or its video."""
    client = farm()
    job_id = resolve_job(client, job)
    if video:
        info = client.get_job(job_id)
        if not info.video_output_id:
            fail("this job has no video")
        client.download_output(job_id, info.video_output_id, out)
    else:
        client.download_job_zip(job_id, out)
    typer.echo(f"Saved {out}")


@app.command()
def logs(task: Annotated[str, typer.Argument(help="Task id (from `blendfarm status`).")]) -> None:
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
    """Add a webhook, e.g. `blendfarm webhooks add phone https://ntfy.sh/my-topic --kind ntfy`."""
    body = WebhookCreate(name=name, url=url, kind=kind, secret=secret,  # type: ignore[arg-type]
                         events=[e.strip() for e in events.split(",")] if events else [])
    h = farm()._request("POST", "/api/webhooks", json=body.model_dump())
    typer.echo(f"Added {h['id'][:8]} {h['name']}. Test it with: blendfarm webhooks test {h['id'][:8]}")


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


def main() -> None:  # pragma: no cover
    try:
        app()
    except FarmAPIError as exc:
        typer.secho(f"Farm error {exc.status_code}: {exc.detail}", fg="red", err=True)
        sys.exit(1)


if __name__ == "__main__":  # pragma: no cover
    main()

