"""Per-OS locations for BlendStead's local data."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path


def user_data_dir() -> Path:
    """Root folder for BlendStead data on this machine.

    Windows: %LOCALAPPDATA%\\BlendStead
    macOS:   ~/Library/Application Support/BlendStead
    Linux:   $XDG_DATA_HOME/blendstead (default ~/.local/share/blendstead)
    """
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "BlendStead"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "BlendStead"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "blendstead"


def long_path(path: Path | str) -> str:
    """Path string that works past Windows' 260-character limit.

    Blender's own archive contains paths that exceed it once unpacked under a
    user profile. On other systems the path is returned unchanged.
    """
    text = str(Path(path).absolute())
    prefix = "\\\\?\\"  # the four characters \\?\
    if sys.platform != "win32" or text.startswith(prefix):
        return text
    if text.startswith("\\\\"):  # \\server\share\... becomes \\?\UNC\server\share\...
        return prefix + "UNC\\" + text[2:]
    return prefix + text


def replace_path(src: Path, dest: Path, *, timeout_s: float = 30.0) -> None:
    """Move ``src`` over ``dest``, waiting out short Windows file locks.

    Antivirus scanners and the search indexer open files just after they are
    written, and Windows refuses to rename a file, or a folder holding one,
    until they let go. Elsewhere a refusal is a real one and raises at once.
    """
    deadline = time.monotonic() + timeout_s
    delay = 0.05
    while True:
        try:
            os.replace(src, dest)
            return
        except PermissionError:
            if sys.platform != "win32" or time.monotonic() >= deadline:
                raise
        time.sleep(delay)
        delay = min(delay * 2, 1.0)
