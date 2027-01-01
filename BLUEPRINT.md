# Blender Local Render Farm — Blueprint

> Working name: **BlendStead**
> Status: design blueprint, v0.7 (2026-11-28). Phases 1–6 built; scenes, image formats and NAS copy added after.

## 0. Decisions at a glance

| Topic | Decision |
|---|---|
| Hardware | Several machines on one LAN, mixed OS (Windows, Linux, macOS) |
| Foundation | Custom build (not Flamenco) |
| Language | Python 3.12+ for coordinator, workers, MCP server, CLI |
| Users / security | Single user on a trusted LAN, one shared token |
| Main UI | Web dashboard served by the coordinator |
| Extra UIs | Blender add-on submitter, MCP server for AI agents |
| File transfer | Coordinator serves files over HTTP (no shared drive needed) |
| Engines | Cycles and EEVEE |
| Splitting | Frame chunks (animations) and tile splitting (stills) |
| Auto-download | Workers fetch the exact Blender version each job needs |
| Notifications | Browser notifications plus outgoing webhooks |

---

## 1. Goals and non-goals

### Goals
1. Upload a `.blend` file, or a `.zip` of a project folder, from a browser, from Blender, or through an AI agent.
2. Render it across every available LAN machine, whatever its OS.
3. Workers download and cache the right Blender version on their own. No manual installs.
4. Split animations into frame chunks and stills into tiles, then put the results back together.
5. Download results as single frames, a zip, or a stitched still.
6. An AI agent such as Claude can do everything a user can through an MCP server: submit, watch, cancel, retry, read logs, download.
7. Get notified when a job finishes or fails.

### Non-goals for v1
- Multiple users, permissions, or exposure to the internet.
- Cloud or remote workers outside the LAN.
- Automatic repacking of missing external assets. The farm detects and reports missing files; packing happens at submit time (section 9).
- Video encoding beyond an optional "frames → MP4" step (phase 5). It is done by an `encode` task on a worker with Blender's sequencer, so no ffmpeg install is needed anywhere.

---

## 2. Architecture

```
            ┌──────────────────────── Coordinator (one machine) ─────────────────────────┐
 Browser ──►│  Web dashboard (HTMX)   ─┐                                                 │
 Blender ──►│  REST API (FastAPI)  ◄───┼── Scheduler ── SQLite (jobs/tasks/workers)      │
 add-on     │  SSE event stream        │        │                                        │
            │  File store (/projects, /results, /blender-cache index)                    │
            │  Notifier (webhooks)     │   Stitcher / post-processor                     │
            └──────────▲───────────────┴────────────────────────────────────────────────┘
                       │ HTTP (pull model, token auth, mDNS discovery)
     ┌─────────────────┼───────────────────┬───────────────────────┐
     ▼                 ▼                   ▼                       ▼
 Worker (Win)      Worker (Linux)      Worker (macOS)        MCP server (stdio or HTTP)
 ├ Blender mgr     ├ Blender mgr       ├ Blender mgr         thin client of the REST API,
 ├ task runner     ├ task runner       ├ task runner         used by Claude and other agents
 └ local cache     └ local cache       └ local cache
```

### Core principles
- **Workers pull work.** They ask the coordinator for a task, so they need no open ports, firewall changes are minimal, and workers can join or leave at any time.
- **Leases, not locks.** A task handed to a worker has a lease that the worker renews with heartbeats. If the lease expires, the task goes back in the queue.
- **The coordinator is the only source of truth.** Workers keep no state that matters. Their caches can be deleted at any time.
- **One REST API for every client.** The dashboard, the add-on, the CLI and the MCP server all call the same endpoints, so AI access never lags behind the UI.
- **Paths never cross machines.** Each worker extracts a project into its own cache, so Windows `C:\` versus `/home/...` paths do not matter. Projects must use relative paths (`//textures/wood.png`).

---

## 3. Components

### 3.1 Coordinator (`blendstead-coordinator`)
- **FastAPI + Uvicorn** for the API, the dashboard and the SSE stream.
- **SQLite in WAL mode** through SQLModel. Plenty for one user.
- **File store** on local disk (layout in section 8.3).
- **Scheduler**: an in-process asyncio loop that expires leases, retries tasks, and queues the merge or zip step when a job's tasks are done.
- **Inspector**: runs a short Blender process in background mode (`blender -b file.blend --python inspect.py`) to read scene settings, frame range, engine, resolution, missing files and add-ons used.
- **Stitcher**: puts tiles back together (section 7).
- **Notifier**: sends webhooks and pushes events to the browser.
- **mDNS advertiser**: announces `_blendstead._tcp.local` through `zeroconf` so workers find it without configuration.

### 3.2 Worker agent (`blendstead-worker`)
- One Python process per machine. Optionally one per GPU (`--device CUDA:0`).
- On start it finds the coordinator (mDNS, or `--coordinator http://host:8420`), registers, and sends its capabilities: OS, CPU architecture, CPU and RAM, GPUs and backends (CUDA, OptiX, HIP, Metal, oneAPI), free disk space, and which Blender versions it has cached.
- Main loop: `POST /api/workers/{id}/claim` (long-poll, 30 s) → make sure the Blender version is ready → make sure the project is ready (download and extract, cached by hash) → render → upload outputs → report done.
- Sends a heartbeat every 10 s with progress (current frame, samples done, memory use).
- Answers commands carried in the heartbeat response: `cancel`, `drain`, `shutdown`, `purge-cache`.
- Runs as a service: Windows via Task Scheduler, Linux via a systemd user unit (with lingering for boot), macOS via a launchd agent. `blendstead service install worker|coordinator` writes and registers them (phase 6); the service runs as the installing user, with `BLENDSTEAD_*` settings in a file only that user can read.

### 3.3 Web dashboard
- Server-rendered **Jinja2** with one small dependency-free script (`static/app.js`) instead of HTMX + Alpine.js. It re-fetches HTML fragments when an SSE event names them, and handles actions and chunked uploads. Nothing has to be downloaded or vendored, which suits an offline LAN. No JS build step, and the coordinator ships as one Python package.
- Pages:
  - **Upload**: drag and drop `.blend` or `.zip`; chunked, resumable upload; shows inspection results (engine, frames, resolution, missing files) before you submit.
  - **Job settings**: frame range, chunk size, tile grid, samples override, output format, device preference, priority, Blender version override.
  - **Jobs**: live list with progress bars (SSE), ETA, and pause, resume, cancel, retry-failed, delete.
  - **Job detail**: task grid with a colour per frame or tile, thumbnail previews, per-task logs, a "download" menu.
  - **Workers**: online status, hardware, current task, cached Blender versions, enable/disable/drain, daily turn-off time.
  - **Blender versions**: cached versions per worker, pre-fetch a version to all workers, purge.
  - **Settings**: token, webhooks, storage limits, retention.
- Browser notifications (the Web Notifications API) when a job finishes or fails while the tab is open.

### 3.4 MCP server (`blendstead-mcp`)
- Built with the official Python MCP SDK, version 2.x (`mcp.server.mcpserver.MCPServer`; `FastMCP` was the 1.x name).
- **A thin client of the REST API.** It can run on the user's own PC (stdio, started by Claude Desktop or Claude Code) or next to the coordinator (streamable HTTP).
- Settings: `BLENDSTEAD_URL`, `BLENDSTEAD_TOKEN`.
- Tools, resources and prompts are in section 10.

### 3.5 Blender add-on (`blendstead_submitter`)
- A panel under Render Properties → "BlendStead", plus a menu entry under `File → Submit to BlendStead`.
- Add-on preferences: coordinator URL (with a "discover" button), token.
- Submit flow:
  1. Save, or warn about unsaved changes.
  2. Pack: either **"Pack into .blend"** (`bpy.ops.file.pack_all()` on a temporary copy) or **"Zip project folder"**, which collects the files the project depends on through `bpy.utils.blend_paths()` and zips them with relative paths. *(Phase 6: use Blender Asset Tracer for full dependency rewriting.)*
  3. Upload with `urllib` (standard library only, so the add-on needs no extra Python packages), then submit using the scene's current settings, overridable in the panel.
  4. Show job progress in the panel by polling every 5 s while it is visible. "Open in dashboard" and "Download results to…" buttons.
- Packaged as a Blender **extension** (`blender_manifest.toml`) for Blender 4.2 and later.
- **As built (Phase 6):**
  - **Where it lives:** `addon/blendstead_submitter` holds `farm.py` (urllib client and a minimal standard-library mDNS query), `packing.py`, `jobs.py` (background threads; no bpy) and `__init__.py` (UI).
  - **Packing:**
    - Pack runs `blender -b --factory-startup` on the saved file: `make_paths_relative`, `pack_libraries`, `pack_all`, then save a copy. Files that stay external are reported as warnings.
    - Zip collects `bpy.utils.blend_paths()`, expanding folders, UDIM and `#` patterns. It refuses files outside the .blend's folder.
    - Assets bundled with Blender (`datafiles/assets`, e.g. the default scene's Grease Pencil brushes) are ignored by both the packer and the inspector.
  - **Not done:** Blender Asset Tracer was not needed.
  - **Polling and Blender version:** jobs are polled every 5 s only while the panel is drawn. By default the job asks for the exact Blender release that is submitting.
  - **Online access:** Blender's "Allow Online Access" setting is respected for public addresses only. A coordinator on a private, loopback or `.local` address is always allowed.

### 3.6 CLI (`blendstead`)
- `blendstead submit scene.blend --frames 1-250 --chunk 10`
- `blendstead status [job]`, `blendstead logs <task>`, `blendstead download <job> -o ./out`, `blendstead workers`
- Uses the same client library as the MCP server (`blendstead.client`).

---

## 4. Job lifecycle

```
UPLOADING → INSPECTING → READY (waiting for submit) → QUEUED → RUNNING → MERGING → DONE
                   │                                     │         │
                   └──► INVALID (cannot open file)       │         └──► FAILED (tasks used up retries)
                                                         └──► PAUSED / CANCELLED
```

1. **Upload**: the client sends the file in chunks (`POST /api/uploads`, then `PUT /api/uploads/{id}/chunks/{n}`, then `POST /api/uploads/{id}/complete`). The coordinator checks the SHA256, stores the file under `projects/{sha256}/`, and extracts zips safely (rejects absolute paths and `..` in paths).
2. **Read the version**: parse the `.blend` header to get the Blender version (section 5.1). For a zip, the user picks the main `.blend`, or the coordinator picks it if there is only one.
3. **Inspect**: a worker, or the coordinator if Blender is cached there, opens the file in background mode with `inspect.py` and returns JSON: scenes, active camera, engine, frame range, fps, resolution and percentage, samples, output format, view layers, missing files, add-ons used, whether it is an animation. This runs as a normal low-cost `inspect` task, so any worker can do it.
4. **Configure and submit**: the user, add-on or agent confirms or overrides settings. `POST /api/jobs`.
5. **Split into tasks**:
   - Animation: frames `[start..end]` in steps, cut into chunks of `chunk_size`. Default chunk size: work out a target of about 5 minutes per task once the first chunk's render time is known (adaptive chunking, phase 4). Until then, 5 frames.
   - Still with tiles: `rows × cols` tile tasks plus one `merge` task that depends on all of them.
   - Still with no tiles: one task.
6. **Dispatch**: the scheduler matches a task to a worker that can run it (section 6).
7. **Render**: the worker runs Blender (section 6.3) and parses stdout for progress.
8. **Collect**: the worker uploads each output file as soon as it is written (`PUT /api/tasks/{id}/outputs/{filename}`), so finished frames survive a crash midway through a chunk. When a chunk is retried, frames that already exist are skipped (`render.use_overwrite = False` plus the coordinator's list of received frames).
9. **Merge / post-process**: stitch tiles, build `frames.zip` on request (streamed, no temporary file), make thumbnails, optional MP4 (phase 5).
10. **Notify**: send the `job.done` or `job.failed` event to SSE, webhooks and the MCP resource subscription.
11. **Retention**: delete projects and results after N days, or when storage passes a limit (oldest finished jobs first). Configurable.

---

## 5. Automatic Blender download

### 5.1 Finding the version a project needs
- Read the first bytes of the `.blend`. If they start with the zstd magic `28 B5 2F FD` (Blender 3.0+) or gzip `1F 8B` (older), decompress just the start of the stream.
- **Old header (12 bytes)**: `BLENDER` + pointer size (`_` = 32-bit, `-` = 64-bit) + endianness (`v`/`V`) + 3-digit version, for example `BLENDER-v405` → 4.5.
- **New header (Blender 5.0+)**: `BLENDER` + header size + `-` + format version + `v` + 4-digit version, for example `BLENDER17-01v0500` → 5.0. *Check this against the Blender 5.x source (`BLO_core_blend_header`) when building; write the parser to handle both formats and fail with a clear error.*
- The header has only **major.minor**. Policy: use the newest patch release in that series (4.5.x → newest 4.5.y). Pin an exact patch with a job-level `blender_version` override, or a farm-wide default in settings (for example "always use 4.5.3 for 4.5 files").
- The user can always override, for example to render a 4.2 file in 4.5.

### 5.2 Source and manifest
- Official builds: `https://download.blender.org/release/Blender{major}.{minor}/`
  - Files: `blender-{ver}-windows-x64.zip`, `blender-{ver}-windows-arm64.zip`, `blender-{ver}-linux-x64.tar.xz`, `blender-{ver}-macos-arm64.dmg`, `blender-{ver}-macos-x64.dmg`
  - Checksums: `blender-{ver}.sha256` in the same folder.
- The **coordinator** keeps a version manifest. It scrapes the release directory listing every 24 h and caches the result in SQLite (`blender_versions`: version, os, arch, url, sha256, size). Workers ask the coordinator to resolve a version instead of scraping it themselves, so there is one place to fix if blender.org changes its layout.
- **Sources and mirrors.** blender.org is tried first, then the official mirrors listed on blender.org (configurable with `BLENDSTEAD_BLENDER_SOURCES`). Downloads are only allowed from those hosts. This matters in practice: blender.org's Cloudflare bot check can block automated requests outright.
- **Checksums.** Every file is checked against its published SHA256 before it is extracted or run. A checksum read from blender.org is trusted as is. One read from a mirror must match the same file on a second, independent mirror, so no single mirror operator can substitute a build.

### 5.3 Download, cache and install on the worker
- Cache folder:
  - Windows: `%LOCALAPPDATA%\BlendStead\blender\{ver}\`
  - Linux: `~/.local/share/blendstead/blender/{ver}/`
  - macOS: `~/Library/Application Support/BlendStead/blender/{ver}/`
- Steps: resolve → download to `*.part`, resuming with HTTP Range → check SHA256 → extract to `{ver}.tmp/` → test run `blender --version` → atomically rename to `{ver}/` → report to the coordinator.
  - `.zip`: `zipfile`. `.tar.xz`: `tarfile` with the `data` filter.
  - `.dmg` on macOS: `hdiutil attach -nobrowse -readonly -mountpoint <tmp>`, copy `Blender.app` with `ditto`, `hdiutil detach`, then remove the quarantine flag with `xattr -dr com.apple.quarantine`.
- **LAN peer cache (phase 4)**: the coordinator can also hold copies of Blender builds (`/api/blender/{ver}/{os}-{arch}`), so 5 workers download one file from the internet and the rest copy it over the LAN. It is still checked against the same SHA256.
- One download per version at a time (file lock). Several Blender versions live side by side. LRU eviction past a disk limit (default 20 GB), never removing a version a running task uses.
- **Pre-fetch**: when a job is queued, the coordinator tells every eligible worker in its next heartbeat to start downloading that version, so tasks are not delayed later.

### 5.4 Add-ons (scope note)
Automatic add-on install was **not** chosen for v1. The inspector reports the add-ons a project uses, and the dashboard warns when a worker's Blender lacks them. A later extension could install them on each worker from the Blender extensions platform.

---

## 6. Scheduling and rendering

### 6.1 Matching a task to a worker
A worker can take a task only if all of these hold:
- Its OS and architecture have a build of the required Blender version.
- It has the required device: Cycles GPU jobs need a supported GPU backend. EEVEE needs a working GPU context (checked by a probe, see 6.4).
- It has enough free disk space for the project, the Blender build and the outputs.
- It is enabled, not draining, and not blocked for this job (blocked after 2 failures on that job).

Priority: job priority (higher first), then the order set by hand in the dashboard, then jobs whose project and Blender version the worker already has cached (cache-affinity score), then job submit time (earlier first), then task index.

### 6.2 Leases, retries and failure
- Lease length: 60 s, renewed by each heartbeat. A missed lease → task goes back to `QUEUED`, `attempts += 1`.
- Default max attempts: 3. After that the task is `FAILED`, and the job is `FAILED` once no queued or running tasks remain (or right away if "fail fast" is on).
- A Blender exit code other than 0, or a missing output file, counts as a failure. The last 200 log lines are stored for the dashboard and MCP.
- Cancel: the coordinator sets `cancel` in the next heartbeat response. The worker kills the Blender process tree (`psutil`) and reports `CANCELLED`.

### 6.3 Blender command line
Frame chunk:
```
blender -b <project>/scene.blend -E <CYCLES|BLENDER_EEVEE_NEXT> \
        --python-exit-code 1 \
        --python <agent>/scripts/task_setup.py -- --task-json <path> \
        -o <out>/frame_#### -F <OPEN_EXR|PNG|...> -x 1 \
        -s <start> -e <end> -a
```
Note: Blender reads arguments in order. `-o`, `-F`, `-s`, `-e` must come before `-a`, and `-a` comes last. Use the engine name the target version expects (`BLENDER_EEVEE_NEXT` in 4.2–4.x; check against 5.x).

`task_setup.py` runs inside Blender before rendering and applies:
- Device: sets `cycles` add-on preferences `compute_device_type` (OPTIX, CUDA, HIP, METAL, ONEAPI) from the worker's capabilities, turns on the assigned device or devices, `scene.cycles.device = 'GPU'`. CPU fallback if none.
- Overrides from the job: samples, resolution percentage, output format, view layers, `use_overwrite = False`, `use_placeholder = False`.
- For tiles: the border settings in section 7.
- Turns off "Lock Interface" and any settings that do not apply in background mode.

### 6.4 Engine notes
- **Cycles**: renders headless the same way on every OS. Best choice for tiles.
- **EEVEE**: needs a GPU context.
  - Windows and macOS: works in background mode with normal GPU drivers.
  - Linux: works headless when the Blender build and drivers support EGL. If not, fall back to running Blender under `xvfb-run` (the worker detects this).
  - On startup, each worker runs a **capability probe**: a 16×16 test render with Cycles CPU, Cycles GPU and EEVEE. It records which ones work, and the scheduler uses the result.
- EEVEE stills are **never split into tiles**, because screen-space effects (bloom, SSR, ambient occlusion, depth of field) leave visible seams. Render them whole.

### 6.5 Progress parsing
Read Blender's stdout line by line:
- `Fra:12 Mem:...` → current frame
- `Sample 64/256` (Cycles) → per-frame percentage
- `Saved: '<path>'` → frame finished → upload it right away
- `Error:` / Python traceback → keep for the failure report

---

## 7. Tile splitting and stitching (Cycles stills)

*Rewritten during Phase 4 after testing on Blender 5.3. The original plan, denoising once after stitching from saved denoising passes, does not work there: Blender 5 saves only the final Combined image when rendering to a file, and getting passes out would need a compositor File Output graph whose API differs between 4.x and 5.x.*

### 7.1 Splitting
- The user picks a grid (`2×2` up to `16×16`) and a frame (default: the scene's current frame). Tiles are Cycles only. EEVEE's screen-space effects would seam, so the API refuses them.
- The render size is `resolution × percentage // 100`, as Blender computes it. Tile edges are `round(i × size / n)`, which covers every pixel exactly once, odd sizes included.
- Each tile renders its rectangle **plus a margin** (default 32 px, clamped to the image) on the sides it shares with other tiles:
  ```python
  r.use_border = True
  r.use_crop_to_border = True
  r.border_min_x = (x0 + 0.25) / width      # quarter-pixel nudge: the border is stored as
  r.border_max_x = min(1.0, (x1 + 0.25) / width)   # float32 and must not round onto a neighbour
  r.use_compositing = False                  # glare/blur are not pixel-local
  scene.cycles.use_animated_seed = False     # same noise pattern in every tile
  ```
- **Denoising runs per tile**, in Cycles as usual. The margin lets the denoiser see past the tile edge.
- **Measured on Blender 5.3**, 4×4 tiles against a full render of the same frame:
  - With no margin, the error along seams is 2–5× the error elsewhere, which is visible.
  - With 32 px, the seam error matches the rest of the image (ratio 0.99 on the CPU and 1.07 across three GPU workers).
- Each tile is saved in the job's own output format with colour management already applied, so stitching only places pixels.
- Scenes that use the compositor get a warning in the dashboard: tiled stills are rendered without it.

### 7.2 Stitching
- A `merge` task depends on all tile tasks: it is not handed out until every tile is done. It runs on any worker and needs no project, only the tiles.
- `merge_tiles.py` runs inside Blender for its bundled OpenImageIO 3.x (Blender 4.0+ ships it). It uses nothing else from Blender, so the tests run the same script with OpenImageIO from PyPI.
- **Pasting:** for each tile, crop the margin with an ROI and paste. Note that `ImageBufAlgo.paste` offsets the *source's* coordinates, so the paste origin is the tile's `render_rect` corner, not the kept rectangle's corner. Getting this wrong shifts every tile by its margin; the real-Blender check caught it.
- **Bit depth:** pixels are copied in their native type, so 8-bit, 16-bit and float stay exact.
- **Checks:** a coverage count makes sure every pixel was written exactly once.
- The result is uploaded as frame N. Tiles stay listed as intermediate outputs, and the zip download contains only final frames.

## 8. Data model, API and storage

### 8.1 Tables (SQLModel)
```
workers(id, name, hostname, os, arch, cpu, ram_gb, gpus_json, backends_json,
        caps_json /* probe results */, blender_versions_json, free_disk_gb,
        status /* online|offline|busy|draining|disabled */, last_seen, enabled,
        off_at /* daily turn-off, HH:MM */, off_stop_now, off_next)

projects(id, sha256, filename, kind /* blend|zip */, main_blend, size,
         blender_version_detected, inspection_json, created_at)

jobs(id, project_id, name, status, priority, engine, blender_version,
     mode /* animation|still|tiled */, frame_start, frame_end, frame_step,
     chunk_size, tile_rows, tile_cols, tile_margin_px, overrides_json,
     output_format, seed, created_at, started_at, finished_at, error)

tasks(id, job_id, kind /* inspect|render|merge|zip|encode */, index,
      frame_start, frame_end, tile_x, tile_y, depends_on_json,
      status /* queued|leased|running|done|failed|cancelled */,
      worker_id, lease_expires_at, attempts, progress, started_at,
      finished_at, log_tail, error)

outputs(id, job_id, task_id, kind /* frame|tile|final|thumb|zip|video */,
        frame, path, size, sha256, created_at)

blender_versions(version, os, arch, url, sha256, size, is_lts, fetched_at)

webhooks(id, url, events_json, secret, enabled)
events(id, ts, type, job_id, task_id, worker_id, payload_json)   -- audit and SSE replay
```

### 8.2 REST API (prefix `/api`, header `Authorization: Bearer <token>`)

| Method | Path | Purpose |
|---|---|---|
| POST | `/uploads` | Start a chunked upload → `{upload_id, chunk_size}` |
| PUT | `/uploads/{id}/chunks/{n}` | Upload a chunk |
| POST | `/uploads/{id}/complete` | Finish, check, extract → `{project_id}`, starts inspection |
| GET | `/projects/{id}` | Project plus inspection results |
| GET | `/projects/{id}/download` | Download the original upload |
| POST | `/jobs` | Create and queue a job from a project and settings |
| GET | `/jobs` | List jobs (`?status=&limit=`) |
| GET | `/jobs/{id}` | Job detail plus task summary |
| POST | `/jobs/{id}/pause` · `/resume` · `/cancel` · `/retry-failed` | Control |
| PATCH | `/jobs/{id}` | Change an unfinished job's `priority`, or move it `before` or `after` another job |
| DELETE | `/jobs/{id}` | Delete the job and its files |
| GET | `/jobs/{id}/outputs` | List output files |
| GET | `/jobs/{id}/outputs/{output_id}` | Download one file |
| GET | `/jobs/{id}/download.zip` | Streamed zip of all frames or the final image |
| GET | `/tasks/{id}` · `/tasks/{id}/log` | Task detail and full log |
| GET | `/workers` · PATCH `/workers/{id}` | List, enable, disable, drain, daily turn-off |
| GET | `/blender/versions` | Known versions (manifest) |
| POST | `/blender/prefetch` | Tell workers to download a version |
| GET | `/events` | SSE stream (`job.*`, `task.*`, `worker.*`) |
| GET/POST | `/webhooks` | Manage webhooks |

Worker-only endpoints (same token, worker ID in the path):

| Method | Path | Purpose |
|---|---|---|
| POST | `/workers/register` | Register or update capabilities → `{worker_id}` |
| POST | `/workers/{id}/heartbeat` | Progress plus lease renewal → commands |
| POST | `/workers/{id}/claim` | Long-poll for the next task |
| GET | `/projects/{id}/archive` | Download the project for rendering (supports Range) |
| GET | `/blender/resolve?version=&os=&arch=` | URL, sha256, size |
| PUT | `/tasks/{id}/outputs/{name}` | Upload an output |
| POST | `/tasks/{id}/complete` · `/fail` | Finish a task |

OpenAPI docs are generated automatically at `/docs`, which also helps AI agents that use the REST API directly.

### 8.3 Storage layout (coordinator)
```
data/
  blendstead.db
  uploads/{upload_id}/            # chunks being uploaded
  projects/{sha256}/
    original.(blend|zip)
    extracted/...                 # for zips
  results/{job_id}/
    frames/frame_0001.exr ...
    tiles/tile_r0_c0.exr ...
    final/image.exr, image.png
    thumbs/...
  blender-cache/                  # optional LAN peer cache (phase 4)
  tls/cert.pem, key.pem           # --https (phase 6)
```

**Retention (phase 6):** a `Cleaner` runs every 10 minutes (and on `POST /api/storage/cleanup`, with `dry_run`). The policy is stored in the `farm_settings` table, with `BLENDSTEAD_*` env defaults. In order, it removes:
1. Uploads older than 24 h.
2. Finished jobs past `retention_days`, and projects no job uses that are past it too.
3. While results, projects and uploads exceed `max_storage_gb`: the oldest finished jobs, then unused projects.
4. LAN Blender builds above `blender_cache_gb` (30 GB by default), least recently served first.

Active jobs and jobs with `keep` are never removed. A pass reports `over_limit` when that leaves it above the limit.

---

## 9. Project packing and the dependency contract

Projects must be **self-contained**: all paths relative, with everything packed into the `.blend` or included in the zip. The farm checks this but does not fix it in v1.

- Inspection lists **missing files** (images, linked libraries, caches, VDBs, fonts, sounds) by resolving every path in `bpy.utils.blend_paths(absolute=True)` against the extracted project.
- **Absolute paths** (`C:\Users\...`, `/Users/...`) are reported as errors because they will not resolve on other operating systems.
- Simulation and particle caches: these must be baked and included in the zip. The inspector warns about point caches or sim nodes that are not baked.
- The dashboard shows a "Project health" card: OK / warnings / blocking errors. Blocking errors stop the submit unless the user forces it.
- The Blender add-on is the easiest way to produce clean packages (section 3.5).

---

## 10. AI integration (MCP server)

### 10.1 Tools

| Tool | Arguments | Returns |
|---|---|---|
| `upload_project` | `path` (local file or folder; folders get zipped) | `project_id`, detected version, inspection summary, health warnings |
| `inspect_project` | `project_id` | Full inspection JSON |
| `submit_job` | `project_id`, `name?`, `frames?` (e.g. `"1-250"`), `chunk_size?`, `mode?`, `tiles?` (e.g. `"3x3"`), `samples?`, `resolution_pct?`, `output_format?`, `engine?`, `blender_version?`, `priority?` | `job_id`, task count |
| `render_file` | `path` plus the `submit_job` options | Shortcut: upload + inspect + submit in one call |
| `list_jobs` | `status?`, `limit?` | Job summaries |
| `get_job` | `job_id` | Status, progress, ETA, failed tasks with log tails |
| `wait_for_job` | `job_id`, `timeout_s` (≤ 600) | Returns when done, failed or timed out; progress at the end |
| `control_job` | `job_id`, `action` (`pause`/`resume`/`cancel`/`retry_failed`) | New status |
| `get_task_log` | `task_id`, `tail?` | Log text |
| `list_outputs` | `job_id` | Files with sizes |
| `download_results` | `job_id`, `dest_dir`, `what?` (`all`/`final`/`frames:10-20`) | Local paths written |
| `get_preview` | `job_id`, `frame?` | Thumbnail as an MCP image content block, so the agent can see the render |
| `list_workers` | – | Workers, status, hardware, cached versions |
| `set_worker` | `worker_id`, `enabled?`, `drain?`, `off_at?`, `off_stop_now?` | Updated worker |
| `list_blender_versions` | – | Available and cached versions |
| `prefetch_blender` | `version` | Started |

`delete_job` is left out on purpose. Deleting stays in the dashboard, so an agent cannot remove results.

### 10.2 Resources
- `blendstead://jobs/{id}`: live job state. Clients that support resource subscriptions get update notices from the SSE stream.
- `blendstead://workers`: the worker list.
- `blendstead://jobs/{id}/log/{task_id}`: task logs.

### 10.3 Prompts
- `diagnose_failed_job(job_id)`: gathers failed task logs, inspection results and worker capabilities so the model can explain the failure and suggest a fix.
- `estimate_render(project_id)`: uses past render times per frame on each worker class to estimate total time for given settings.

### 10.4 Setup example (Claude Code / Claude Desktop)
```json
{
  "mcpServers": {
    "blendstead": {
      "command": "uv",
      "args": ["--directory", "/path/to/blendstead", "run", "blendstead-mcp"],
      "env": { "BLENDSTEAD_URL": "http://farm.local:8420", "BLENDSTEAD_TOKEN": "..." }
    }
  }
}
```
`blendstead-mcp --http --port 8421` serves streamable HTTP instead of stdio. As built, `wait_for_job` takes `timeout_s` up to 600 and reports progress notifications. `get_preview` returns text plus an MCP image block, and has structured output turned off because structured content cannot carry an image.

### 10.5 Example agent workflows
- "Render frames 1–120 of `~/proj/shot04.blend` at 50% resolution as a preview, then the full thing if it looks right." → `render_file` → `wait_for_job` → `get_preview` (the agent looks at the image) → `submit_job` at full settings.
- "Why did last night's job fail?" → `list_jobs(status=failed)` → `diagnose_failed_job`.
- "Make sure every worker has Blender 4.5 before tomorrow." → `prefetch_blender("4.5")` → `list_workers`.

---

## 11. Notifications

- **Event types**: `job.queued`, `job.started`, `job.done`, `job.failed`, `job.cancelled`, `task.failed`, `worker.online`, `worker.offline`, `blender.download_failed`.
- **Browser**: the dashboard uses the SSE stream plus the Web Notifications API (asks permission once).
- **Webhooks**: POST JSON to any URL, with an HMAC-SHA256 signature header (`X-BlendStead-Signature`). Presets that format the payload:
  - **ntfy** (self-hostable, push to phone and desktop)
  - **Discord** / **Slack** incoming webhooks
  - Generic JSON
- Each webhook chooses which events it gets. Up to 5 retries with backoff, and the results are kept in `events`.
- The Blender add-on panel shows finished or failed status. Optionally, a desktop toast is shown from the worker or CLI machine via `plyer` (phase 6).

---

## 12. Networking and security (single user, trusted LAN)

- The coordinator listens on `0.0.0.0:8420` (configurable). Workers and clients find it with mDNS `_blendstead._tcp.local`, or by URL.
- **One shared token** is created on first run (`secrets.token_urlsafe(32)`) and printed or shown in the dashboard. Workers, the add-on, the CLI and MCP all send it as a Bearer token. The dashboard logs in with the same token and keeps it in a cookie (HttpOnly, SameSite=Strict).
- Optional HTTPS with a self-signed certificate (phase 6). By default it is plain HTTP, which is acceptable on a trusted LAN. The login page says so.
  - **As built:** `--https` makes an ECDSA P-256 certificate in `data/tls/` with every local address and hostname in its SANs.
  - **Trust by fingerprint:** clients pin its SHA-256 fingerprint (`BLENDSTEAD_CERT_SHA256`; mDNS TXT `tls=1 sha256=...`). The pinned certificate becomes the only trusted root, and the hostname is not checked.
  - **Other options:** `--cert/--key` for your own certificate, with `BLENDSTEAD_CA_CERT` on clients. The login cookie becomes `Secure`.
  - **Antivirus HTTPS scanning:** it re-signs even loopback TLS (seen with Avast on the build machine), which correctly fails the pin. The error names the foreign issuer.
- Safety measures even on a trusted LAN:
  - Safe zip extraction (no absolute paths, no `..`, limit on extracted size, limit on file count).
  - Blender downloads limited to blender.org and its configured official mirrors, checked with SHA256 (mirror checksums confirmed by a second mirror).
  - **Python scripts inside `.blend` files are off by default.** Blender runs with `--disable-autoexec` unless the job sets `allow_scripts: true`. Drivers and rigs that need it can turn it on per job.
  - Upload size limit (default 20 GB).
- Firewall: only the coordinator needs an inbound port. Workers only make outbound connections.

---

## 13. Repository layout and tech stack

```
blendstead/
  pyproject.toml                  # uv workspace
  packages/
    core/                         # shared models, client lib, .blend header parser
      blendstead_core/
        blendheader.py
        client.py                 # REST client used by CLI, MCP, worker
        schemas.py                # pydantic models shared by API and clients
    coordinator/
      blendstead_coordinator/
        app.py                    # FastAPI app factory
        api/ (uploads.py, jobs.py, workers.py, blender.py, events.py, webhooks.py)
        scheduler.py
        splitter.py               # frames → chunks, stills → tiles
        stitcher.py
        manifest.py               # blender.org version scraper
        notifier.py
        discovery.py              # zeroconf advertiser
        db.py, models.py
        web/ (templates/, static/)
    worker/
      blendstead_worker/
        main.py                   # loop: claim → prepare → run → upload
        blender_manager.py        # resolve, download, check, extract, LRU
        project_cache.py
        runner.py                 # subprocess + stdout parser
        probe.py                  # capability probe
        scripts/ (task_setup.py, inspect.py, merge.py)   # run inside Blender
        service/ (windows.ps1, blendstead-worker.service, com.blendstead.worker.plist)
    mcp/
      blendstead_mcp/server.py
    cli/
      blendstead_cli/main.py       # typer
  addon/
    blendstead_submitter/ (__init__.py, blender_manifest.toml, ops.py, panel.py, prefs.py, packer.py)
  tests/
    fixtures/ (small .blend files for 3.6, 4.2, 4.5, 5.0; zstd and plain)
    unit/  integration/  e2e/
  docs/
```

| Concern | Choice |
|---|---|
| Packaging / envs | `uv` (workspace, `uvx` for MCP and CLI) |
| Web | FastAPI, Uvicorn, Jinja2, HTMX, Alpine.js, `sse-starlette` |
| DB | SQLite (WAL) + SQLModel + Alembic |
| HTTP client | `httpx` (async, HTTP Range, streaming) |
| Discovery | `zeroconf` |
| Processes | `psutil` (kill process tree, CPU and RAM info) |
| GPU detection | Blender's own device list via the probe (most reliable across vendors), `nvidia-smi` as an extra |
| Compression | `zstandard` (reading `.blend` headers) |
| Images | Blender itself for merging and denoising. `OpenImageIO` as a fallback. `Pillow` for thumbnails |
| MCP | `mcp` Python SDK (`FastMCP`) |
| CLI | `typer` |
| Tests | `pytest`, `pytest-asyncio`, plus a real-Blender e2e test in CI on Linux |

---

## 14. Build roadmap

> **Roadmap tracking:** [ROADMAP.md](ROADMAP.md) and [roadmap.json](roadmap.json) are the authoritative release plan for 0.11 onward. The original phases below are retained as design context; later feature specifications and target versions live in [roadmap/](roadmap/FEATURE_INDEX.md).

| Phase | Scope | Done when |
|---|---|---|
| **1. Skeleton** | Monorepo, core schemas, `.blend` header parser (both formats + compression), coordinator with SQLite, token auth, `/workers/register` + heartbeat, a basic worker that registers | Worker shows up as online in `/api/workers` |
| **2. Single-machine render** | Upload (chunked), Blender manager (resolve → download → check → extract, all 3 OSes), inspect task, frame-chunk splitting, claim and lease, runner with progress parsing, output upload, zip download | Upload a `.blend` → frames rendered by a worker on another OS → download zip |
| **3. Dashboard + multi-worker** | HTMX dashboard (upload, jobs, detail, workers), SSE, retries, worker blocking, cancel and pause, mDNS, capability probe, EEVEE support, `--disable-autoexec` | 3 mixed-OS workers render one animation together, with live progress in the browser |
| **4. Tiles + speed** | Tile split with overlap margins, per-tile denoise, merge task (OpenImageIO), odd-resolution tests, Blender pre-fetch, LAN peer cache, cache-affinity scheduling, adaptive chunk size | A 4×4 Cycles still renders across workers with no seams |
| **5. AI + notifications** | MCP server (tools, resources, prompts, `get_preview` image), CLI, webhooks (ntfy, Discord, generic), browser notifications, MP4 post-process | Claude Code can submit, watch, inspect a preview and download a render on its own |
| **6. Add-on + polish** ✅ | Blender extension submitter (pack, upload, status, download), service installers per OS, retention and storage limits, optional HTTPS, docs | Submit from Blender with one click; workers start at boot |
| **7. Device control** | Per-job Cycles device in `RenderSettings`: Auto (today's behaviour: first working GPU backend, else CPU), CPU only, GPU only, or a list of allowed backends (OPTIX, CUDA, HIP, METAL, ONEAPI). `task_setup` follows it instead of always overriding `scene.cycles.device`. `_can_run` in the scheduler skips workers without a matching probed device. Option to keep a tiled still on one device type so CPU and GPU noise can't cause seams. Shown in the dashboard, CLI, MCP and add-on submit forms | A Cycles job set to GPU only skips CPU-only workers, a CPU-only job renders on the CPU of GPU machines, and Auto still mixes both |
| **8. Job priority and queue order** ✅ | Set priority in the dashboard submission form and edit it directly in the job list for queued, running or paused jobs. Offer Low, Normal (default), High and Urgent presets. Support drag-and-drop queue reordering and save changes through the coordinator API. | Raising a job to Urgent or dragging it to the top gives it the next eligible render assignment. Workers finish frames or chunks already in progress without interruption. The new order survives a dashboard refresh. |
| **9. GitHub Actions and package releases** | Automate cross-platform tests, builds and installation checks for every distribution in §15. Publish the tested artifacts from approved version tags. | A pull request produces downloadable builds without publishing. A failed check blocks release. An approved tag publishes all packages and checksums for the same version. |
| **10. Per-job operating system** | Add a worker OS selector to the dashboard, Blender add-on, CLI, API and MCP. Offer Any OS (default for new and existing jobs), Windows only, macOS only and Linux only. Enforce the selection alongside device requirements for every task and retry. | A Windows-only job waits while only macOS and Linux workers are available. The dashboard explains why it is queued. Rendering starts when an eligible Windows worker becomes available. Test the same behavior for each OS. |
| **11. Workers page performance and statistics** | Show the installed BlendStead worker version alongside sortable relative speed and throughput columns, with expandable per-worker history, resource use and reliability stats. | Each worker displays its own reported BlendStead version, separately from cached Blender versions; older workers that do not report a version show Unknown. On a shared benchmark, a worker that renders in 30 seconds shows 2× the speed of a 60-second reference worker. Missing or incompatible benchmark results remain unranked. |
| **12. Farm queue forecast and render statistics** | Add a queue completion timeline to Jobs and a farm-wide Statistics page with frame totals, render time and throughput. | With multiple jobs and workers, the timeline shows when the last runnable job is expected to finish and identifies blocked work. Statistics count completed frames once and show elapsed time separately from total worker render time. |

### Phase 11 — Workers page details

- **BlendStead worker version** — Add a clearly labeled BlendStead Version column or field for every worker, distinct from the cached Blender rendering versions. Report the running worker package/build version at registration, refresh it on re-registration after an upgrade or restart, persist it on the coordinator and expose it in `GET /api/workers`. Show the last reported version for offline workers and Unknown for legacy workers that omit it; mixed-version workers must remain able to register and render under the existing compatibility rules. Test version reporting, upgrade refresh, offline display and legacy registration.
- **Relative speed** — Run an on-demand benchmark with the same scene, settings, engine and Blender version on selected workers. Divide the farm median render time by each worker's median time, or select a reference worker. Show the baseline, actual device and backend, run count and last run date. Keep benchmark results separate from live job statistics.
- **Render history** — Filter by job, scene and time range (last hour, day or week). Show completed frames, frames per active render hour, median and 95th percentile frame times, and each worker's share of completed frames. Track tiles separately. Plot throughput over time and separate setup and transfer time from rendering.
- **Live resources** — Show the current job and frame or tile, elapsed time, CPU and GPU utilization, RAM and VRAM usage, and last heartbeat. Mark unavailable or stale readings explicitly.
- **Reliability** — Show online time, percentage of online time spent rendering, failed attempts out of total attempts, retries and the latest error with a link to the affected job.

### Phase 12 — Farm queue forecast and render statistics

- **Queue completion timeline** — Show estimated time remaining and projected finish time for all running and queued jobs, with estimated finish markers for each job. Use remaining work, recent comparable render speeds, queue priority and eligible worker capacity. Account for parallel rendering and required follow-up tasks such as tile stitching and video encoding. Update the forecast when progress, priority or worker availability changes.
- **Forecast limits** — Show paused jobs and jobs waiting for an eligible worker separately on the timeline, with the reason their finish time is unknown. Mark estimates based on limited timing history and show when an estimate was last updated.
- **Statistics page** — Provide date-range filters and breakdowns by project, job and worker. Show completed frames and jobs, total worker render hours, elapsed time from job start to completion, frames per render hour, and failed attempts and retries. Chart frames completed and worker render hours over time. Count stitched frames once, track tiles separately, and keep historical totals available after output files are cleaned up.

The MCP server can come forward to phase 3 if AI control is wanted early. It only needs the REST API.

---

## 15. Testing strategy

- **Unit**: header parser (fixtures for every format and compression), splitter (chunk and tile math, odd resolutions, margins), scheduler matching, lease expiry, zip-extraction safety.
- **Integration**: coordinator plus a fake worker (no Blender) driving the full API lifecycle; webhook signing; SSE.
- **E2E**: real Blender on Linux CI. Render a 3-frame Cycles scene at 32×32 and a 2×2 tiled still, then compare the stitched image to a whole render (PSNR above a threshold).
- **Recommended manual matrix**: Windows NVIDIA, Linux AMD or NVIDIA, macOS Apple Silicon. Check Cycles GPU, Cycles CPU and EEVEE where hardware is available. Record tested and untested combinations in release notes.

### Phase 9 — GitHub Actions pipeline

1. **Test** every pull request, push to `main` and release tag (`vX.Y.Z`). Install from `uv.lock`, run unit and integration tests on Windows, macOS and Linux, and run the real Blender E2E suite on Linux.
2. **Build** wheels and source distributions for core, coordinator, worker, CLI and MCP. Build and validate the Blender extension ZIP. Produce standalone application bundles for the coordinator, worker, CLI and MCP as portable archives and native installers (Windows MSI, macOS PKG, Linux DEB and RPM).
3. **Verify** each format in a clean environment on its target platform. Check imports, command startup, coordinator and worker registration, and extension loading in Blender. Save the builds, SHA-256 checksums and test reports as workflow artifacts.
4. **Publish** only after all automated checks pass, the tag matches package and extension versions, and a maintainer approves the release. Document available manual hardware results and untested combinations. Use PyPI trusted publishing for wheels and source distributions. Attach all tested builds and checksums to a GitHub Release without rebuilding. Keep publishing permissions confined to release jobs.

---

## 16. Risks and open questions

| Risk | Mitigation |
|---|---|
| Different render results across OS or GPU vendor (noise patterns, small shading differences) | Fixed seed. Pin a job to one backend (phase 7), one OS (phase 10), or both. Tiled stills can be limited to one backend |
| blender.org directory layout or header format changes | One manifest scraper on the coordinator; header parser handles both formats and fails clearly; manual override URL |
| EEVEE headless on Linux | Capability probe, `xvfb-run` fallback, scheduler skips workers that fail the probe |
| Large projects (tens of GB) moving over the LAN | Projects cached by hash on workers; Range resume; optional shared drive later |
| Projects not self-contained | Health check before submit; add-on packer |
| Antivirus HTTPS scanning re-signs TLS | Fingerprint pinning fails closed with a message naming the issuer; exclude the coordinator or keep HTTP |
| Add-on-dependent scenes | Inspector warns; automatic add-on install is a later extension |
| Worker sleep or power-off mid-task | Leases plus per-frame uploads; only the unfinished frames are re-rendered |

**Open questions to settle during build**
1. ~~Copy finished frames to a folder such as a NAS?~~ Built.
   - **Setting:** a farm-wide copy folder (`CopySettings` in `farm_settings`, `BLENDSTEAD_COPY_DIR`), checked for write access when set, plus "copy by default".
   - **Per job:** `copy_frames` and `copy_subfolder`. Copies go into `<copy folder>/<sub-folder or "job name (id)">/[<scene>/]`.
   - **How it copies:** a 2-thread `Copier` runs after each frame or video upload. It writes to a `.part` file, then renames it. Each output gets a `copied_at` time; failures go in `Job.copy_error`, and the `copy-again` action requeues everything.
2. ~~Default output format: EXR or PNG?~~ **PNG**.
   - **Formats:** JPEG, TIFF, WebP, OpenEXR, OpenEXR multilayer, or `SCENE` (each scene's own settings; video formats fall back to PNG).
   - **`ImageOptions`:** colour depth, colour mode, quality, PNG compression and EXR codec. They are validated against the format on submit and applied by the worker's `apply_image_options`.
3. ~~Several scenes per job?~~ Built.
   - **Inspection:** it lists every scene (`scene_details`: range, engine, resolution, camera, format).
   - **Submitting:** `JobCreate.scenes` / `all_scenes`.
   - **Per scene:** each scene keeps its own frame range unless `frame_start`/`frame_end` are given.
   - **How tasks carry it:** a task's `RenderSettings.scene` makes the worker run Blender with `-S <scene>`. Outputs record their scene and, for several scenes, live in a per-scene folder.
   - **Chunking and video:** adaptive rechunking keeps scenes apart, and video encoding makes one MP4 per scene.
   - **Limits:** tiled stills take one scene. View layers are still rendered together, as Blender saves them.
4. ~~Is an MP4 preview of animations wanted in v1?~~ Built in Phase 5 as an option (`make_video`), encoded by a worker's Blender.
