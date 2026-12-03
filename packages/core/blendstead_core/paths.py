"""Per-OS locations for BlendStead's local data."""

from __future__ import annotations

import os
import sys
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
