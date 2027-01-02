<img src="assets/blendstead.svg" alt="" width="96" height="96">

# BlendStead

A local Blender render farm for a mixed-OS LAN. The design is in [BLUEPRINT.md](BLUEPRINT.md). Planned releases and feature tracking are in [ROADMAP.md](ROADMAP.md) and [roadmap.json](roadmap.json).

**Status: Per-job worker OS, job priority, queue ordering and Cycles device selection.** Upload a `.blend` or `.zip` in the web dashboard, check the scene, and render an animation in chunks or a single Cycles still split into tiles across workers. Workers find the coordinator on the LAN, download the right Blender version (from the coordinator's copy when it has one), test which engines work on their hardware, and render. Frames show up in the dashboard as they finish, and you can pause, resume, cancel, retry or download from there. AI agents such as Claude Code can drive the farm through an MCP server, a `blendstead` command-line client does the same from a terminal, and the farm can notify you through your browser or a webhook (ntfy, Discord, Slack). A Blender add-on submits the open scene in one click, workers and the coordinator can run as services that start at boot, and old results are removed by age or size.

## Worker operating system

Choose **Worker OS** on the dashboard or Blender add-on, pass `--worker-os windows|macos|linux` to `blendstead submit`, or set `worker_os` in an API or MCP submission. The default, `any`, allows every eligible worker. A restricted job keeps that choice for each frame, tile, retry, and follow-up task. Its job page explains when no worker on the requested OS is available.

OS-restricted submissions from 0.10.0 CLI, MCP and Blender add-on clients require a coordinator that explicitly advertises `capabilities.worker_os` in `/api/health`. Upgrade older coordinators before selecting an OS; Any OS submissions remain compatible.

Matching worker OS alone does not guarantee identical renders: Blender versions, drivers, hardware, GPU backends and scene/render settings can still differ. For animations and tiled stills, use matching Blender versions and settings and a single Cycles backend (or CPU) where possible. Check representative frames or tiles before committing to a large render; identical output is not guaranteed.

## Cycles device selection

Set **Cycles device** in the dashboard or Blender add-on, pass `--cycles-device OPTIX,CUDA` to CLI submit, or use `cycles_device` in API and MCP submissions.

- `AUTO` uses the worker's default GPU selection with CPU fallback.
- `CPU` forces CPU rendering even on GPU workers.
- `GPU` requires a successfully probed GPU. A comma-separated list limits the allowed backends to OPTIX, CUDA, HIP, METAL or ONEAPI.
- For tiled stills, choose CPU or a single backend to keep device types consistent. Other engines ignore this setting.

Update workers alongside the coordinator. Older workers can ignore device settings. The first probe after updating tests available GPU backends again. Open the job detail page to see why a render is waiting.

## Layout

| Package | What it is |
|---|---|
| `packages/core` | Shared API schemas, REST client, `.blend` header parser, frame lists, safe zip extraction, resumable downloads |
| `packages/coordinator` | FastAPI coordinator: uploads, projects, jobs, task queue with leases and retries, Blender release manifest |
| `packages/worker` | Worker agent: Blender download and cache, project cache, runs Blender and uploads frames |
| `packages/cli` | `blendstead` command-line client, including `blendstead service` installers |
| `packages/mcp` | `blendstead-mcp` MCP server for AI agents |
| `addon/blendstead_submitter` | Blender extension (4.2+): submit, follow and download from inside Blender |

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
uv run blendstead-coordinator
```

It listens on `0.0.0.0:8420`. On first run it creates a token in its data folder (`%LOCALAPPDATA%\BlendStead\coordinator\token.txt` on Windows). To print it:

```powershell
uv run blendstead-coordinator --show-token
```

On each worker machine (or the same machine):

```powershell
uv run blendstead-worker --token <token>
```

If the worker runs on the coordinator machine, you can use the local coordinator's token directly:

```powershell
uv run blendstead-worker --token "$(uv run blendstead-coordinator --show-token)"
```

The worker finds the coordinator on the LAN by itself (mDNS). If it can't, for example on a network that blocks multicast, give the address with `--coordinator http://<coordinator-ip>:8420`. `BLENDSTEAD_URL` and `BLENDSTEAD_TOKEN` environment variables work in place of the flags, and `--blender-dir` chooses where Blender builds are kept. Allow port 8420 through the coordinator's firewall. Workers only make outgoing connections. The coordinator's `--no-mdns` turns advertising off.

Open the dashboard at `http://<coordinator>:8420/` and log in with the token.

### Tiled stills

Choose "One still frame, split into tiles" on the render form, or pass `tiles="4x4"` (and optionally `frame=`) in `JobCreate`. This is for Cycles only. Each tile renders with a 32 px margin so the denoiser sees past its edges; a merge task crops the margins and stitches the tiles. Scenes that rely on the compositor (glare, blur) render without it in this mode.

### Speed

- **Chunk size:** when you leave it empty, the farm starts with 5 frames per chunk. It then resizes the remaining chunks to about 5 minutes each, based on measured render time.
- **Pre-fetching Blender:** as soon as a job is queued, workers that lack its Blender version start downloading it. `POST /api/blender/prefetch {"version": "4.5"}` does this for every worker.
- **LAN copy of Blender:** the coordinator keeps its own verified copy of each Blender build that a worker asks for. Later workers download it over the LAN, still with the same checksum check.
- **Work order:** a worker that already has a job's project or Blender version gets that job's work first, among jobs of equal priority that you have not placed by hand (see below).

### Priority and queue order

The Jobs page lists unfinished jobs in the order they will render. Pick **Low**, **Normal** (the default), **High** or **Urgent** on the render form, or change it later in the job list. To set the exact order, drag a job by the handle on its left, or select the handle and press the up and down arrow keys. A job dragged next to a job of another priority takes that priority.

Chunks already rendering are not interrupted: the new order decides what a worker gets next. From a script, use `PATCH /api/jobs/{id}` with one of `{"priority": 100}`, `{"before": "<job id>"}` or `{"after": "<job id>"}`. Priority is a whole number from -100 to 100; the four names stand for -50, 0, 50 and 100.

### What workers check

After installing a Blender version, a worker renders a 32×32 test image with Cycles, EEVEE and Workbench, each in its own Blender process. The results show on the Workers page. Jobs for an engine that failed the check go to other workers, and Cycles uses the first GPU backend that works (OptiX, CUDA, HIP, Metal, oneAPI). On Linux without a working GPU display, EEVEE is retried under `xvfb-run` when it is installed.

A worker that fails 2 chunks of the same job gets no more chunks of that job. "Retry failed frames" clears that.

### Turning a worker off every day

To free a machine at a set time, press **Schedule** next to it on the Workers page and pick a time. Every day at that time the worker is turned off, and it stays off until you press **Turn on**. A chunk that is still rendering finishes first, unless you tick the option to stop it; a stopped chunk goes back in the queue and keeps its finished frames.

The time is on the coordinator computer's clock. If the coordinator is not running at that moment, the worker is turned off when it next starts. "Turned off" means the worker takes no work: its program keeps running and the machine stays on. From a script, use `PATCH /api/workers/{id}` with `{"off_at": "18:00", "off_stop_now": true}` (`"off_at": ""` removes the schedule); the MCP tool `set_worker` takes the same two settings.

The API docs are at `http://<coordinator>:8420/docs`.

## Render a file

The dashboard is the easy way. From a script, use the Python client. Save this as `render.py` and run it with `uv run python render.py`:

```python
from pathlib import Path
from blendstead_core.client import FarmClient
from blendstead_core.schemas import JobCreate

farm = FarmClient("http://localhost:8420", "<token>")
project = farm.wait_for_project(farm.upload_file("shot.blend").id)  # inspected by a worker
print(project.status, project.inspection)
job = farm.submit_job(JobCreate(project_id=project.id, chunk_size=5))  # scene's frame range
job = farm.wait_for_job(job.id, on_update=lambda j: print(j.status, j.frames_done, "/", j.frames_total))
farm.download_job_zip(job.id, Path("shot_frames.zip"))
```

`JobCreate` also takes `frame_start`, `frame_end`, `frame_step`, `output_format` (`PNG`, `OPEN_EXR`, …), `engine`, `samples`, `resolution_pct`, `blender_version` and `allow_scripts`. Scripts embedded in the `.blend` are off unless `allow_scripts=True`.

### Where Blender comes from

Workers keep Blender builds in `%LOCALAPPDATA%\BlendStead\blender\<version>` (`~/.local/share/blendstead/blender` on Linux, `~/Library/Application Support/BlendStead/blender` on macOS). They download each version the first time a job needs it:

- **Sources:** download.blender.org first, then official mirrors. blender.org's Cloudflare bot check can block automated downloads, and the mirrors keep the farm working when it does.
- **Checks:** every build is checked against its published SHA-256. A checksum that comes from a mirror must match on a second mirror.
- **Your own source list:** set `BLENDSTEAD_BLENDER_SOURCES` to a comma-separated list of release-folder URLs.

## Command line

`blendstead` uses the same connection settings as the worker: `--url`/`BLENDSTEAD_URL` (found by mDNS if left out) and `--token`/`BLENDSTEAD_TOKEN`.

```powershell
uv run blendstead submit shot.blend --frames 1-120 --video --download shot_frames.zip
```

```powershell
uv run blendstead submit still.blend --tiles 4x4 --wait
```

Other commands: `jobs`, `status <job>`, `wait <job>`, `download <job> [--video]`, `logs <task>`, `pause`/`resume`/`cancel`/`retry <job>`, `workers`, `prefetch <version>`, and `webhooks add|list|test|remove`. Job ids can be shortened to their first characters, as `blendstead jobs` prints them.

## AI agents (MCP)

`blendstead-mcp` is an MCP server that lets an agent render on the farm:
- **Rendering:** `render_file`, `upload_project`, `submit_job`.
- **Following a job:** `wait_for_job`, `get_job` (failed chunks come with the end of their Blender log), and `get_preview`, which returns the rendered image so the agent can look at it.
- **Results and control:** `download_results`, `control_job`, workers and Blender versions.

There is deliberately no tool for deleting jobs.

Add it to Claude Code (run in the repository folder; `BLENDSTEAD_URL` can be left out to use mDNS):

```powershell
claude mcp add blendstead --env BLENDSTEAD_TOKEN=<token> --env BLENDSTEAD_URL=http://<coordinator>:8420 -- uv --directory "$PWD" run blendstead-mcp
```

Claude Desktop and other MCP clients use the same command and environment in their JSON config. `blendstead-mcp --http` serves streamable HTTP on port 8421 instead of stdio. File paths in tool calls are paths on the machine running the MCP server.

## Notifications

- **In the browser:** "Notify me" in the dashboard's top bar shows a desktop notification when a job finishes or fails, or a worker stops responding, while a dashboard tab is open.
- **When the dashboard is closed:** add a webhook on the Notifications page or with `blendstead webhooks add`.
  - **ntfy:** a topic URL, for phone and desktop push.
  - **Discord and Slack:** incoming webhook URLs.
  - **Other services:** any URL that accepts JSON. With a secret, each request is signed with an `X-BlendStead-Signature: sha256=<HMAC of the body>` header.
- **Events you can subscribe to:**
  - `job.started`, `job.done`, `job.failed` and `job.cancelled`
  - `task.failed` (a chunk failed for good)
  - `worker.offline` and `worker.online`

Set `BLENDSTEAD_PUBLIC_URL` on the coordinator if the links in notifications should use a different address than `http://<hostname>:8420`.

## Video

Tick "Also make an MP4" on the render form, or pass `--video` to the CLI or `make_video` to the API or MCP. After the last frame, a worker turns the frames into an H.264 MP4 with Blender's own sequencer, at the scene's frame rate. A job with several scenes gets one video per scene. The frames must be PNG, JPEG, TIFF or WebP: EXR frames are linear light and would need colour management first.

## Several scenes in one job

A .blend can hold several scenes (shots, camera angles, lighting setups), and one job can render any number of them:
- **Picking scenes:**
  - **Dashboard:** tick the scenes on the render form.
  - **CLI:** `--scene Day --scene Night`, or `--all-scenes`.
  - **MCP:** `scenes=[...]` or `all_scenes=true`.
  - **Add-on:** **Scenes: All scenes** or **Chosen scenes**.
- **Frame ranges:** each scene renders its own frame range, engine and resolution, unless you give one frame range for every scene.
- **Where frames go:** downloads keep each scene's frames in a folder named after it (`Day/frame_0001.png`, `Night/frame_0010.png`). A job with one scene keeps plain file names.
- **Limits:** a scene needs a camera. A tiled still renders one scene.

Files checked before this feature only know their active scene: press **Check again** on the project page to list the others.

## Image formats

Frames are **PNG** unless you choose otherwise. The other formats are JPEG, TIFF, WebP, OpenEXR, OpenEXR multilayer (every render pass), or **Scene's format**, which keeps each scene's own Output Properties. Each format has its own settings:
- **Colour depth:** 8 or 16-bit for PNG and TIFF; half (16) or full (32) float for EXR.
- **Colour:** BW, RGB or RGBA.
- **Quality:** JPEG and WebP.
- **Compression:** PNG.
- **Codec:** EXR (ZIP, PIZ, DWAA and others).

The dashboard shows only the settings that apply to the chosen format; the CLI has `--format`, `--depth`, `--color`, `--quality`, `--compression` and `--exr-codec`. A scene that saves a video is rendered as PNG frames instead.

## Copy frames to a NAS

The coordinator can also copy every finished frame (and video) to a folder it can write to, such as a NAS share (`\\nas\renders` on Windows, or a mounted `/mnt/nas/renders`):
1. **Set the folder:** on the dashboard's **Storage** page, or with `BLENDSTEAD_COPY_DIR` at start-up. The coordinator checks it can write there before saving.
2. **Choose which jobs copy:** "Copy every new job" turns copying on by default. Each job can still opt in or out: the render form's checkbox, `--copy/--no-copy`, `copy_frames`, or the add-on's **Copy Frames** option.
3. **Where copies go:** each job copies into its own folder, `<job name> (<id>)`. Choose another with **Folder inside it**, `--copy-to` or `copy_subfolder`. Several scenes get a folder each inside it.

Copies run in the background as frames finish, so a slow NAS never holds up rendering. If a copy fails (the NAS is offline, the disk is full), the job page shows why. **Copy again** retries every file, and it can also copy a job that was not set to copy. Storage cleanup never touches the copies.

## Blender add-on

Build the extension once (any Blender 4.2 or later):

```powershell
blender --command extension build --source-dir addon/blendstead_submitter --output-dir dist
```

In Blender: **Edit > Preferences > Get Extensions**, then the menu at the top right, **Install from Disk...**, and pick `dist/blendstead_submitter-0.10.0.zip`. In the add-on's preferences press **Find** to look for the coordinator on the LAN (or type its address) and paste the farm token.

The panel is in **Render Properties > BlendStead**; **File > Submit to BlendStead** does the same.
- **Package:**
  - **Pack into .blend** runs a second Blender in the background. It makes paths relative, packs images, sounds, fonts and linked libraries into a copy, and leaves your open file alone.
  - **Zip project folder** sends the .blend with every file it uses from its folder. Use it for things that cannot be packed: simulation and geometry-node bakes, VDB volumes, Alembic or USD caches, and image sequences. Files outside the .blend's folder stop the submit with a message.
- **Render:** an animation (the scene's range or your own, chunks sized automatically or by you, optionally an MP4), or the current frame as a Cycles still in tiles.
- **Options:** by default the farm renders with the same Blender version you are running.

After **Submit**, the panel shows the upload, then the job's progress while the panel is on screen. You can pause, cancel or retry the job, open it in the dashboard, or **Download** the frames (and video) into `//farm_renders/<job>/`.

The add-on uses only Python's standard library, so it needs no extra packages. Blender's "Allow Online Access" setting does not block a coordinator on your local network.

## Storage

Uploaded projects and rendered frames stay on the coordinator until you delete them or a rule removes them. Set the rules on the dashboard's **Storage** page, with `blendstead storage policy`, or with environment variables at start-up:
- **Age limit** (`BLENDSTEAD_RETENTION_DAYS`): finished jobs older than this are removed, counted from when they finished. Projects no job uses any more go after the same time.
- **Size limit** (`BLENDSTEAD_MAX_STORAGE_GB`): over it, the oldest finished jobs go first, then unused projects.
- **Blender builds** (`BLENDSTEAD_BLENDER_CACHE_GB`, default 30): the coordinator's copies of Blender for LAN workers; the least recently used go first.

The rules are off by default, except the 30 GB limit for Blender builds. What the rules never remove:
- Queued, running and paused jobs.
- Jobs marked **Keep** (on the job page, or `blendstead keep <job>`).
- The projects those jobs use.

Unfinished uploads are removed after a day. Cleanup runs every 10 minutes. **Preview cleanup** and `blendstead storage cleanup --dry-run` list what would go without removing anything.

## Run as a service

`blendstead service` makes a worker or the coordinator start by itself. It installs a Task Scheduler task on Windows, a systemd user service on Linux, or a launchd agent on macOS:

```powershell
uv run blendstead --token <token> service install worker -- --name gpu-box
```

```powershell
uv run blendstead service install coordinator
```

- **When it starts:** `--start boot` (the default) starts the service at power-on, before anyone logs in. On Windows that needs an administrator terminal; on Linux it turns on systemd "lingering". `--start logon` starts it when you log in. macOS services always start at login, so turn on automatic login for a render box.
- **Settings:**
  - Arguments after `--` go to the program.
  - The `BLENDSTEAD_*` variables set in your terminal, plus `--token` for a worker, are saved for the service. They go in a file only you can read.
  - `--print` shows the files without installing anything.
- **Running user:** the service runs as you, so it uses the same data folder and Blender downloads as running the command by hand.

Check on it with `blendstead service status worker`, and remove it with `blendstead service uninstall worker`. Logs go to `%LOCALAPPDATA%\BlendStead\services` on Windows, `~/Library/Application Support/BlendStead/services` on macOS, and `journalctl --user -u blendstead-worker` on Linux.

## HTTPS

On a home network you trust, plain HTTP is fine, and the login page says when a connection is not encrypted. To encrypt traffic:

```powershell
uv run blendstead-coordinator --https
```

The first run makes a self-signed certificate in the coordinator's data folder and prints its SHA-256 fingerprint. `--show-cert` prints the fingerprint again. Clients trust that exact certificate by its fingerprint, with no certificate authority or per-machine install:
- **Workers and the CLI that find the coordinator by mDNS** get the fingerprint automatically.
- **Workers and the CLI given a URL:** set `BLENDSTEAD_CERT_SHA256` to the fingerprint and use the `https://` URL.
- **The Blender add-on:** **Find** fills the fingerprint in, or paste it into the add-on preferences.
- **Browsers** warn about a self-signed certificate once; accept it for this address.
- **Your own certificate:** `--cert cert.pem --key key.pem`. Clients then need it trusted by the operating system, or `BLENDSTEAD_CA_CERT=<ca.pem>`.

Antivirus "HTTPS scanning" (Avast, for example) re-signs encrypted connections, even to this computer, so the fingerprint no longer matches and clients refuse to connect. The error says so. Exclude the coordinator's address from HTTPS scanning, or keep plain HTTP.

## Test

```powershell
uv run pytest
```

## CI builds

For a published version, download the installers, portable archives, Blender extension, and checksums from the [latest GitHub Release](https://github.com/mreishman/BlendStead/releases/latest). Python packages are on PyPI: [coordinator](https://pypi.org/project/blendstead-coordinator/), [worker](https://pypi.org/project/blendstead-worker/), [CLI](https://pypi.org/project/blendstead-cli/), [MCP](https://pypi.org/project/blendstead-mcp/), and [core](https://pypi.org/project/blendstead-core/). The `0.10.0` branch is in development; use the published `0.9.0` release for installation.

### TrueNAS SCALE coordinator

On TrueNAS SCALE 24.10 or newer, create a persistent dataset such as `/mnt/POOL/blendstead` (replace `POOL` with your pool name). In **Apps > Discover Apps > ⋮ > Install via YAML**, name the app `blendstead` and use this configuration:

```yaml
services:
  coordinator:
    image: python:3.12-slim
    restart: unless-stopped
    init: true
    command: >
      sh -c "pip install --no-cache-dir 'blendstead-coordinator==0.9.0'
      && exec blendstead-coordinator --data-dir /data --no-mdns"
    ports:
      - "18420:8420"
    volumes:
      - /mnt/POOL/blendstead:/data
```

Open `http://<truenas-ip>:18420/` after starting the app. In the app shell, run `cat /data/token.txt` to retrieve the dashboard token. Give workers `--coordinator http://<truenas-ip>:18420`; mDNS is disabled in this configuration. The dataset holds the database, token, uploads, results and Blender cache, so keep it when updating the app. This example installs the pinned PyPI package at container startup and therefore requires PyPI access on startup. TrueNAS SCALE 24.04 uses a different Kubernetes-based Apps system; these YAML steps apply to 24.10 and newer.

Open **Actions → BlendStead CI** and select a successful run for the commit you want. The workflow checks pull requests, pushes to `main` and version tags. It also supports manual runs.

| Artifact | Contents |
| --- | --- |
| `distributions` | Five Python wheels, five source archives, Blender extension ZIP and SHA256SUMS |
| `native-Windows` | Portable ZIP and x64 MSI |
| `native-macOS` | Portable tar archive and PKG for the runner architecture |
| `native-Linux` | Portable tar archive, DEB and RPM for x86-64 |
| `tests-*`, `blender-log` | JUnit reports and the full-frame versus stitched render comparison |

Extract the downloaded artifact first. Run `python ci/check_hashes.py <extracted-folder>` from this repository to verify a distribution or native artifact. Keep the four commands and their `_internal` folder together when unpacking a portable build. The installers place them in `C:\Program Files\BlendStead` on Windows or `/opt/blendstead` on Linux and macOS.

CI builds are unsigned. Version tags must match all five Python package versions and the Blender extension.

### GitHub Release approval

Before enabling publication, create the repository environment named `release` in GitHub Settings. Configure required reviewers and restrict deployment to version tags. GitHub environments require this repository configuration to enforce reviewer approval.

For a dry run, run **BlendStead CI** manually with publication disabled, which is the default. To publish, select the existing version tag and enable publication. Every automated job must succeed, including macOS. After environment approval, the release job verifies checksums and uploads the exact artifacts from that run without rebuilding them. A cancelled capacity-limited job does not count as successful verification.

Record any manually tested operating systems and devices in the release notes. Describe unavailable hardware as untested. Manual GPU coverage is recommended evidence and is not a release requirement.

The release workflow creates a GitHub Release for the selected tag. It does not create tags.

### PyPI publishing approval

The manual workflow also offers `publish_pypi`, disabled by default. Select an existing version tag and enable it only after the tests, build, archive installs and native packages pass. Each upload waits for approval in its GitHub environment and uses PyPI trusted publishing without an API token. The job verifies the artifact hashes and uploads the wheel and source archive built by that run.

The 0.9.0 release published all five Python distributions. Core, coordinator and worker use the tagged CI workflow; CLI and MCP were published from the verified 0.9.0 artifacts by the supplemental `pypi-remaining.yml` workflow. Before the next tagged release, authorize `ci.yml` as an additional trusted publisher for CLI and MCP and allow version tags in their release environments, then add both to its PyPI matrix. No PyPI upload happens during an ordinary CI run.

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE). The Blender add-on uses the same licence, which Blender requires for extensions.
