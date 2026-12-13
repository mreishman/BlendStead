"""Resumable, checksum-verified file downloads."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

import httpx

from .paths import replace_path

CHUNK = 1024 * 1024

ProgressFn = Callable[[int, int | None], None]  # (bytes done, total or None)


class ChecksumError(ValueError):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(CHUNK):
            h.update(block)
    return h.hexdigest()


def download(
    http: httpx.Client,
    url: str,
    dest: Path,
    *,
    sha256: str | None = None,
    headers: dict[str, str] | None = None,
    on_progress: ProgressFn | None = None,
) -> Path:
    """Download ``url`` to ``dest``, resuming a previous ``dest.part`` with HTTP Range.

    The file is only moved to ``dest`` once its SHA-256 matches (when given).
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    if sha256 and dest.is_file() and sha256_file(dest).lower() == sha256.lower():
        return dest  # already downloaded and verified
    part = dest.with_name(dest.name + ".part")
    for attempt in range(2):
        pos = part.stat().st_size if part.exists() else 0
        req_headers = dict(headers or {})
        if pos:
            req_headers["Range"] = f"bytes={pos}-"
        with http.stream("GET", url, headers=req_headers, follow_redirects=True) as resp:
            if resp.status_code == 416 and attempt == 0:  # stale .part: start over
                part.unlink(missing_ok=True)
                continue
            resp.raise_for_status()
            if resp.status_code != 206:
                pos = 0  # server ignored Range
            length = resp.headers.get("content-length")
            total = pos + int(length) if length else None
            with open(part, "ab" if pos else "wb") as f:
                done = pos
                for block in resp.iter_bytes(CHUNK):
                    f.write(block)
                    done += len(block)
                    if on_progress:
                        on_progress(done, total)
        break
    if sha256:
        actual = sha256_file(part)
        if actual.lower() != sha256.lower():
            part.unlink(missing_ok=True)
            raise ChecksumError(f"SHA-256 mismatch for {url}: expected {sha256}, got {actual}")
    replace_path(part, dest)
    return dest
