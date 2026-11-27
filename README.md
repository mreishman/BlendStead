# BlendFarm

A local Blender render farm for a mixed-OS LAN. The design is in [BLUEPRINT.md](BLUEPRINT.md).

**Status: Phase 2 (rendering).** Upload a `.blend` or `.zip`, and workers download the right Blender version themselves, inspect the scene, render frame chunks and upload each frame. You then download the frames as a zip. The web dashboard arrives in Phase 3.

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
uv run blendfarm-worker --coordinator http://<coordinator-ip>:8420 --token <token>
```

`BLENDFARM_URL` and `BLENDFARM_TOKEN` environment variables work in place of the flags. Allow port 8420 through the coordinator's firewall. Workers only make outgoing connections.

To list workers:

```powershell
Invoke-RestMethod http://localhost:8420/api/workers -Headers @{Authorization = "Bearer <token>"}
```

The API docs are at `http://<coordinator>:8420/docs`.

## Render a file

There's no CLI or dashboard yet, so use the Python client. Save this as `render.py` and run it with `uv run python render.py`:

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

## Test

```powershell
uv run pytest
```
