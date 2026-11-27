"""Check and extract project zips without letting them write outside the target."""

from __future__ import annotations

import os
import shutil
import stat
import zipfile
from pathlib import Path, PurePosixPath

from .paths import long_path

MAX_FILES = 100_000
MAX_TOTAL_BYTES = 100 * 1024**3  # extracted size


class UnsafeArchiveError(ValueError):
    pass


def _check_name(name: str) -> PurePosixPath:
    norm = name.replace("\\", "/")
    path = PurePosixPath(norm)
    if norm.startswith("/") or (len(norm) > 1 and norm[1] == ":"):
        raise UnsafeArchiveError(f"absolute path in archive: {name!r}")
    if any(part == ".." for part in path.parts):
        raise UnsafeArchiveError(f"'..' in archive path: {name!r}")
    return path


def check_members(
    zf: zipfile.ZipFile, *, max_files: int = MAX_FILES, max_bytes: int = MAX_TOTAL_BYTES
) -> list[str]:
    """Validate every entry; return the file names (directories excluded)."""
    infos = zf.infolist()
    if len(infos) > max_files:
        raise UnsafeArchiveError(f"archive has {len(infos)} entries (limit {max_files})")
    total = 0
    files: list[str] = []
    for info in infos:
        _check_name(info.filename)
        mode = info.external_attr >> 16
        if stat.S_ISLNK(mode):
            raise UnsafeArchiveError(f"symlink in archive: {info.filename!r}")
        total += info.file_size
        if total > max_bytes:
            raise UnsafeArchiveError(f"archive expands beyond {max_bytes} bytes")
        if not info.is_dir():
            files.append(info.filename.replace("\\", "/"))
    return files


def find_blend_files(names: list[str]) -> list[str]:
    return sorted(n for n in names if n.lower().endswith(".blend"))


def pick_main_blend(names: list[str], requested: str | None = None) -> str:
    """Choose the .blend to render: the requested one, the only one, or the only top-level one."""
    blends = find_blend_files(names)
    if requested is not None:
        requested = requested.replace("\\", "/")
        if requested not in blends:
            raise ValueError(f"{requested!r} is not a .blend in the archive; found {blends}")
        return requested
    if len(blends) == 1:
        return blends[0]
    top = [b for b in blends if "/" not in b]
    if len(top) == 1:
        return top[0]
    if not blends:
        raise ValueError("the archive contains no .blend file")
    raise ValueError(f"several .blend files; choose main_blend from {blends}")


def safe_extract(zip_path: Path, dest: Path) -> list[str]:
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        names = check_members(zf)
        for info in zf.infolist():
            target = (dest / _check_name(info.filename)).resolve()
            if not target.is_relative_to(dest):
                raise UnsafeArchiveError(f"entry escapes target: {info.filename!r}")
            if info.is_dir():
                os.makedirs(long_path(target), exist_ok=True)
                continue
            os.makedirs(long_path(target.parent), exist_ok=True)
            with zf.open(info) as src, open(long_path(target), "wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
    return names
