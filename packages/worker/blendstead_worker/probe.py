"""Capability probe: which engines and GPU backends work on this machine.

Each engine gets its own short Blender process (a crash in one, e.g. EEVEE with
no GPU context, cannot hide the others). Results are cached next to the Blender
build, so each version is probed once per machine.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

from blendstead_core.schemas import GpuInfo, ProbeResult

from .runner import SCRIPTS

log = logging.getLogger("blendstead.probe")

ENGINES = ("CYCLES", "EEVEE", "WORKBENCH")
PROBE_FILE = ".probe-v2.json"
TIMEOUT_S = 300


def _probe_engine(blender_cmd: list[str], engine: str, workdir: Path, prefix: list[str]) -> dict:
    out = workdir / f"{engine}.json"
    cmd = [
        *prefix, *blender_cmd, "-b", "--factory-startup",
        "--python", str(SCRIPTS / "probe.py"),
        "--", "--engine", engine, "--out", str(out), "--image", str(workdir / f"{engine}.png"),
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=TIMEOUT_S,
            stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace",
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timed out after {TIMEOUT_S}s"}
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    if out.is_file():
        return json.loads(out.read_text(encoding="utf-8"))
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-3:]
    return {"ok": False, "error": f"Blender exited with {proc.returncode}: {' | '.join(tail)}"}


def run_probe(blender_cmd: list[str], version: str, os_name: str) -> ProbeResult:
    engines: list[str] = []
    errors: dict[str, str] = {}
    backends: list[str] = []
    gpus: list[GpuInfo] = []
    needs_xvfb = False
    with tempfile.TemporaryDirectory(prefix="blendstead-probe-") as tmp:
        workdir = Path(tmp)
        for engine in ENGINES:
            res = _probe_engine(blender_cmd, engine, workdir, [])
            if (
                not res.get("ok")
                and engine == "EEVEE"
                and os_name == "linux"
                and shutil.which("xvfb-run")
            ):
                # Headless Linux without EGL: EEVEE may still work with a virtual display.
                retry = _probe_engine(blender_cmd, engine, workdir, ["xvfb-run", "-a"])
                if retry.get("ok"):
                    res, needs_xvfb = retry, True
            if res.get("ok"):
                engines.append(engine)
            if res.get("error"):
                errors[engine] = res["error"]
            if engine == "CYCLES" and res.get("backend"):
                backends = list(res.get("devices") or [res["backend"]])
                gpus = [GpuInfo(name=n, backend=res["backend"]) for n in res.get("gpus", [])]
    result = ProbeResult(
        blender_version=version, engines=engines, backends=backends, gpus=gpus,
        eevee_needs_xvfb=needs_xvfb, errors=errors,
    )
    log.info(
        "probe for Blender %s: engines=%s gpu=%s%s",
        version, ",".join(engines) or "none",
        f"{backends[0]} {', '.join(g.name for g in gpus)}" if backends else "CPU only",
        f" errors={errors}" if errors else "",
    )
    return result


def probe_path(blender_dir: Path, version: str) -> Path:
    return blender_dir / version / PROBE_FILE


def load_probe(blender_dir: Path, version: str) -> ProbeResult | None:
    path = probe_path(blender_dir, version)
    if not path.is_file():
        return None
    try:
        return ProbeResult.model_validate_json(path.read_text(encoding="utf-8"))
    except ValueError:
        return None


def ensure_probe(blender_cmd: list[str], blender_dir: Path, version: str, os_name: str) -> tuple[ProbeResult, bool]:
    """Return (result, freshly_run)."""
    if cached := load_probe(blender_dir, version):
        return cached, False
    result = run_probe(blender_cmd, version, os_name)
    probe_path(blender_dir, version).parent.mkdir(parents=True, exist_ok=True)
    probe_path(blender_dir, version).write_text(result.model_dump_json(indent=2), encoding="utf-8")
    return result, True
