"""Per-OS locations for BlendFarm's local data."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def user_data_dir() -> Path:
    """Root folder for BlendFarm data on this machine.

    Windows: %LOCALAPPDATA%\\BlendFarm
    macOS:   ~/Library/Application Support/BlendFarm
    Linux:   $XDG_DATA_HOME/blendfarm (default ~/.local/share/blendfarm)
    """
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "BlendFarm"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "BlendFarm"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "blendfarm"
