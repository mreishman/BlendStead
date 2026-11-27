"""Collect this machine's capabilities for registration.

GPU and render-backend detection comes from the capability probe in phase 3,
which asks Blender itself; phase 1 reports CPU, RAM and disk only.
"""

from __future__ import annotations

import platform
import shutil
import sys
from pathlib import Path

import psutil

from blendfarm_core.schemas import WorkerCapabilities

_ARCH = {"amd64": "x64", "x86_64": "x64", "x64": "x64", "arm64": "arm64", "aarch64": "arm64"}


def os_name() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    raise RuntimeError(f"unsupported platform: {sys.platform}")


def arch_name() -> str:
    machine = platform.machine().lower()
    try:
        return _ARCH[machine]
    except KeyError:
        raise RuntimeError(f"unsupported CPU architecture: {machine}") from None


def cpu_name() -> str:
    if sys.platform == "linux":
        try:
            for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
        except OSError:
            pass
    return platform.processor() or platform.machine()


def free_disk_gb(path: Path) -> float:
    path.mkdir(parents=True, exist_ok=True)
    return round(shutil.disk_usage(path).free / 1024**3, 1)


def cached_blender_versions(blender_dir: Path) -> list[str]:
    """Version folders in the Blender cache. ``*.tmp`` folders are unfinished installs."""
    if not blender_dir.is_dir():
        return []
    return sorted(
        p.name for p in blender_dir.iterdir() if p.is_dir() and not p.name.endswith(".tmp")
    )


def collect_capabilities(cache_dir: Path, blender_dir: Path) -> WorkerCapabilities:
    return WorkerCapabilities(
        os=os_name(),  # type: ignore[arg-type]
        arch=arch_name(),  # type: ignore[arg-type]
        cpu=cpu_name(),
        cpu_cores=psutil.cpu_count(logical=True) or 1,
        ram_gb=round(psutil.virtual_memory().total / 1024**3, 1),
        free_disk_gb=free_disk_gb(cache_dir),
        blender_versions=cached_blender_versions(blender_dir),
    )
