# BlendFarm

A local Blender render farm for a mixed-OS LAN. The design is in [BLUEPRINT.md](BLUEPRINT.md).

**Status: Phase 1 (skeleton).** The coordinator runs, workers register and send heartbeats, and the `.blend` header parser works. Rendering arrives in Phase 2.

## Layout

| Package | What it is |
|---|---|
| `packages/core` | Shared API schemas, REST client, `.blend` header parser, per-OS paths |
| `packages/coordinator` | FastAPI coordinator: SQLite, token auth, worker API |
| `packages/worker` | Worker agent: registers, sends heartbeats, follows commands |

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

## Test

```powershell
uv run pytest
```
