# BlendFarm

A local Blender render farm for a mixed-OS LAN. The design is in [BLUEPRINT.md](BLUEPRINT.md).

**Status: Phase 5 (AI agents, CLI, notifications).** Upload a `.blend` or `.zip` in the web dashboard, check the scene, and render an animation in chunks or a single Cycles still split into tiles across workers. Workers find the coordinator on the LAN, download the right Blender version (from the coordinator's copy when it has one), test which engines work on their hardware, and render. Frames show up in the dashboard as they finish, and you can pause, resume, cancel, retry or download from there. AI agents such as Claude Code can drive the farm through an MCP server, a `blendfarm` command-line client does the same from a terminal, and the farm can notify you through your browser or a webhook (ntfy, Discord, Slack).

## Layout

| Package | What it is |
|---|---|
| `packages/core` | Shared API schemas, REST client, `.blend` header parser, frame lists, safe zip extraction, resumable downloads |
| `packages/coordinator` | FastAPI coordinator: uploads, projects, jobs, task queue with leases and retries, Blender release manifest |
| `packages/worker` | Worker agent: Blender download and cache, project cache, runs Blender and uploads frames |

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12+.

```powershell
uv sync
```

If uv reports `invalid peer certificate: UnknownIssuer`, something on the machine (antivirus or a proxy) is re-signing HTTPS traffic. Add `--system-certs` so uv trusts the Windows certificate store:

```powershell
uv sync --system-certs
```

## Run

On the coordinator machine:

```powershell
uv run blendfarm-coordinator
```

It listens on `0.0.0.0:8420`. On first run it creates a token in its data folder (`%LOCALAPPDATA%\BlendFarm\coordinator\token.txt` on Windows). To print it:

```powershell
uv run blendfarm-coordinator --show-token
```

On each worker machine (or the same machine):

```powershell
uv run blendfarm-worker --token <token>
```

The worker finds the coordinator on the LAN by itself (mDNS). If it can't, for example on a network that blocks multicast, give the address with `--coordinator http://<coordinator-ip>:8420`. `BLENDFARM_URL` and `BLENDFARM_TOKEN` environment variables work in place of the flags, and `--blender-dir` chooses where Blender builds are kept. Allow port 8420 through the coordinator's firewall. Workers only make outgoing connections. The coordinator's `--no-mdns` turns advertising off.

Open the dashboard at `http://<coordinator>:8420/` and log in with the token.

### Tiled stills

Choose "One still frame, split into tiles" on the render form, or pass `tiles="4x4"` (and optionally `frame=`) in `JobCreate`. This is for Cycles only. Each tile renders with a 32 px margin so the denoiser sees past its edges; a merge task crops the margins and stitches the tiles. Scenes that rely on the compositor (glare, blur) render without it in this mode.

### Speed

- **Chunk size:** when you leave it empty, the farm starts with 5 frames per chunk. It then resizes the remaining chunks to about 5 minutes each, based on measured render time.
- **Pre-fetching Blender:** as soon as a job is queued, workers that lack its Blender version start downloading it. `POST /api/blender/prefetch {"version": "4.5"}` does this for every worker.
- **LAN copy of Blender:** the coordinator keeps its own verified copy of each Blender build that a worker asks for. Later workers download it over the LAN, still with the same checksum check.
- **Work order:** a worker that already has a job's project or Blender version gets that job's work first, among jobs of equal priority.

### What workers check

After installing a Blender version, a worker renders a 32×32 test image with Cycles, EEVEE and Workbench, each in its own Blender process. The results show on the Workers page. Jobs for an engine that failed the check go to other workers, and Cycles uses the first GPU backend that works (OptiX, CUDA, HIP, Metal, oneAPI). On Linux without a working GPU display, EEVEE is retried under `xvfb-run` when it is installed.

A worker that fails 2 chunks of the same job gets no more chunks of that job. "Retry failed frames" clears that.

The API docs are at `http://<coordinator>:8420/docs`.

## Render a file

The dashboard is the easy way. From a script, use the Python client. Save this as `render.py` and run it with `uv run python render.py`:

```python
from pathlib import Path
from blendfarm_core.client import FarmClient
from blendfarm_core.schemas import JobCreate

farm = FarmClient("http://localhost:8420", "<token>")
project = farm.wait_for_project(farm.upload_file("shot.blend").id)  # inspected by a worker
print(project.status, project.inspection)
job = farm.submit_job(JobCreate(project_id=project.id, chunk_size=5))  # scene's frame range
job = farm.wait_for_job(job.id, on_update=lambda j: print(j.status, j.frames_done, "/", j.frames_total))
farm.download_job_zip(job.id, Path("shot_frames.zip"))
```

`JobCreate` also takes `frame_start`, `frame_end`, `frame_step`, `output_format` (`PNG`, `OPEN_EXR`, …), `engine`, `samples`, `resolution_pct`, `blender_version` and `allow_scripts`. Scripts embedded in the `.blend` are off unless `allow_scripts=True`.

### Where Blender comes from

Workers keep Blender builds in `%LOCALAPPDATA%\BlendFarm\blender\<version>` (`~/.local/share/blendfarm/blender` on Linux, `~/Library/Application Support/BlendFarm/blender` on macOS). They download each version the first time a job needs it:

- **Sources:** download.blender.org first, then official mirrors. blender.org's Cloudflare bot check can block automated downloads, and the mirrors keep the farm working when it does.
- **Checks:** every build is checked against its published SHA-256. A checksum that comes from a mirror must match on a second mirror.
- **Your own source list:** set `BLENDFARM_BLENDER_SOURCES` to a comma-separated list of release-folder URLs.

## Command line

`blendfarm` uses the same connection settings as the worker: `--url`/`BLENDFARM_URL` (found by mDNS if left out) and `--token`/`BLENDFARM_TOKEN`.

```powershell
uv run blendfarm submit shot.blend --frames 1-120 --video --download shot_frames.zip
```

```powershell
uv run blendfarm submit still.blend --tiles 4x4 --wait
```

Other commands: `jobs`, `status <job>`, `wait <job>`, `download <job> [--video]`, `logs <task>`, `pause`/`resume`/`cancel`/`retry <job>`, `workers`, `prefetch <version>`, and `webhooks add|list|test|remove`. Job ids can be shortened to their first characters, as `blendfarm jobs` prints them.

## AI agents (MCP)

`blendfarm-mcp` is an MCP server that lets an agent render on the farm:
- **Rendering:** `render_file`, `upload_project`, `submit_job`.
- **Following a job:** `wait_for_job`, `get_job` (failed chunks come with the end of their Blender log), and `get_preview`, which returns the rendered image so the agent can look at it.
- **Results and control:** `download_results`, `control_job`, workers and Blender versions.

There is deliberately no tool for deleting jobs.

Add it to Claude Code (run in the repository folder; `BLENDFARM_URL` can be left out to use mDNS):

```powershell
claude mcp add blendfarm --env BLENDFARM_TOKEN=<token> --env BLENDFARM_URL=http://<coordinator>:8420 -- uv --directory "$PWD" run blendfarm-mcp
```

Claude Desktop and other MCP clients use the same command and environment in their JSON config. `blendfarm-mcp --http` serves streamable HTTP on port 8421 instead of stdio. File paths in tool calls are paths on the machine running the MCP server.

## Notifications

- **In the browser:** "Notify me" in the dashboard's top bar shows a desktop notification when a job finishes or fails, or a worker stops responding, while a dashboard tab is open.
- **When the dashboard is closed:** add a webhook on the Notifications page or with `blendfarm webhooks add`.
  - **ntfy:** a topic URL, for phone and desktop push.
  - **Discord and Slack:** incoming webhook URLs.
  - **Other services:** any URL that accepts JSON. With a secret, each request is signed with an `X-BlendFarm-Signature: sha256=<HMAC of the body>` header.
- **Events you can subscribe to:**
  - `job.started`, `job.done`, `job.failed` and `job.cancelled`
  - `task.failed` (a chunk failed for good)
  - `worker.offline` and `worker.online`

Set `BLENDFARM_PUBLIC_URL` on the coordinator if the links in notifications should use a different address than `http://<hostname>:8420`.

## Video

Tick "Also make an MP4" on the render form, or pass `--video` to the CLI or `make_video` to the API or MCP. After the last frame, a worker turns the frames into an H.264 MP4 with Blender's own sequencer, at the scene's frame rate. The frames must be PNG, JPEG or TIFF: EXR frames are linear light and would need colour management first.

## Test

```powershell
uv run pytest
```
