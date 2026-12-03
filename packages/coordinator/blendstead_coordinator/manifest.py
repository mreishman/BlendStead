"""Which Blender builds exist, read from the official release folder or its mirrors.

Sources are tried in order (blender.org first). A checksum read from blender.org
is trusted as is. A checksum read from a mirror must be confirmed by a second,
independent mirror, so no single mirror operator can substitute a build.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from urllib.parse import urlparse

import httpx
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from blendstead_core.net import PRIMARY_BLENDER_HOST, USER_AGENT, blender_sources, ssl_context
from blendstead_core.schemas import BlenderBuild

from .models import BlenderRelease

Fetcher = Callable[[str], str]

FILE_RE = re.compile(
    r'href="(blender-(\d+\.\d+\.\d+)-(windows|linux|macos)-(x64|arm64)\.(?:zip|tar\.xz|dmg))"'
)
SHA_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(\S+)\s*$")
SERIES_RE = re.compile(r"^\d+\.\d+$")
EXACT_RE = re.compile(r"^\d+\.\d+\.\d+$")


class ManifestError(RuntimeError):
    pass


def version_key(v: str) -> tuple[int, ...]:
    return tuple(int(p) for p in v.split("."))


def series_of(version: str) -> str:
    return ".".join(version.split(".")[:2])


def default_fetch(url: str) -> str:
    resp = httpx.get(
        url,
        verify=ssl_context(),
        timeout=20,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    )
    if resp.status_code == 403 and "cloudflare" in resp.headers.get("server", "").lower():
        raise ManifestError(f"{urlparse(url).hostname} returned a bot check (403)")
    resp.raise_for_status()
    return resp.text


def parse_listing(html: str) -> list[tuple[str, str, str, str, int | None]]:
    """Return (filename, version, os, arch, size) for each build in a folder listing."""
    builds: dict[str, tuple[str, str, str, str, int | None]] = {}
    for line in html.splitlines():
        m = FILE_RE.search(line)
        if not m:
            continue
        filename, version, os_name, arch = m.groups()
        sizes = [int(n) for n in re.findall(r"\b(\d{4,})\b", line[m.end() :])]
        builds[filename] = (filename, version, os_name, arch, sizes[-1] if sizes else None)
    return list(builds.values())


def parse_sha256_file(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if m := SHA_LINE_RE.match(line.strip()):
            out[m.group(2)] = m.group(1).lower()
    return out


class BlenderManifest:
    def __init__(
        self,
        engine: Engine,
        *,
        sources: list[str] | None = None,
        fetch: Fetcher = default_fetch,
        clock: Callable[[], float] = time.time,
        ttl_s: float = 24 * 3600,
    ):
        self.engine = engine
        self.sources = sources or blender_sources()
        self._fetch = fetch
        self._clock = clock
        self._ttl_s = ttl_s
        self._refreshed: dict[str, tuple[float, str]] = {}  # series -> (when, source)
        self._lock = threading.Lock()

    # --- fetching ---
    def _fetch_from(self, path: str, exclude_hosts: set[str] = frozenset()) -> tuple[str, str]:
        errors = []
        for source in self.sources:
            if urlparse(source).hostname in exclude_hosts:
                continue
            try:
                return source, self._fetch(source + path)
            except Exception as exc:  # network error, 403/404, bot check
                errors.append(f"{urlparse(source).hostname}: {exc}")
        raise ManifestError(f"could not fetch {path} from any source; " + "; ".join(errors))

    def refresh_series(self, series: str, *, force: bool = False) -> None:
        if not SERIES_RE.match(series):
            raise ManifestError(f"not a Blender series: {series!r}")
        with self._lock:
            seen = self._refreshed.get(series)
            if seen and not force and self._clock() - seen[0] < self._ttl_s:
                return
            source, html = self._fetch_from(f"Blender{series}/")
            builds = parse_listing(html)
            if not builds:
                raise ManifestError(f"no Blender {series} builds listed at {source}")
            now = self._clock()
            with Session(self.engine) as session:
                for filename, version, os_name, arch, size in builds:
                    row = session.get(BlenderRelease, (version, os_name, arch))
                    if row is None:
                        row = BlenderRelease(
                            version=version, os=os_name, arch=arch, series=series,
                            filename=filename, size=size, fetched_at=now,
                        )
                    else:
                        row.filename, row.fetched_at = filename, now
                        row.size = size or row.size
                    session.add(row)
                session.commit()
            self._refreshed[series] = (now, source)

    # --- queries ---
    def pick_version(self, requested: str) -> str:
        """``"4.5"`` → newest 4.5.x patch; ``"4.5.3"`` → itself, if it exists."""
        series = series_of(requested)
        self.refresh_series(series)
        with Session(self.engine) as session:
            versions = {
                r.version
                for r in session.exec(select(BlenderRelease).where(BlenderRelease.series == series))
            }
        if EXACT_RE.match(requested):
            if requested not in versions:
                raise ManifestError(f"Blender {requested} is not in the release folder")
            return requested
        if not versions:
            raise ManifestError(f"no Blender {series} builds found")
        return max(versions, key=version_key)

    def has_build(self, version: str, os_name: str, arch: str) -> bool:
        with Session(self.engine) as session:
            return session.get(BlenderRelease, (version, os_name, arch)) is not None

    def resolve(self, version: str, os_name: str, arch: str) -> BlenderBuild:
        version = self.pick_version(version)
        series = series_of(version)
        with Session(self.engine) as session:
            row = session.get(BlenderRelease, (version, os_name, arch))
            if row is None:
                raise ManifestError(f"Blender {version} has no {os_name}-{arch} build")
            if row.sha256 is None:
                row.sha256 = self._confirmed_sha256(series, version, row.filename)
                session.add(row)
                session.commit()
                session.refresh(row)
            return BlenderBuild(
                version=row.version,
                os=row.os,  # type: ignore[arg-type]
                arch=row.arch,  # type: ignore[arg-type]
                filename=row.filename,
                sha256=row.sha256,
                size=row.size,
                urls=[f"{s}Blender{series}/{row.filename}" for s in self._ordered_sources(series)],
            )

    def _ordered_sources(self, series: str) -> list[str]:
        """The source that last answered for this series first."""
        last = self._refreshed.get(series, (0, ""))[1]
        return sorted(self.sources, key=lambda s: s != last)

    def _confirmed_sha256(self, series: str, version: str, filename: str) -> str:
        path = f"Blender{series}/blender-{version}.sha256"
        source, text = self._fetch_from(path)
        sha = parse_sha256_file(text).get(filename)
        if sha is None:
            raise ManifestError(f"{filename} is not in the published checksums")
        host = urlparse(source).hostname or ""
        if host == PRIMARY_BLENDER_HOST or len(self.sources) == 1:
            return sha
        try:
            _, text2 = self._fetch_from(path, exclude_hosts={host, PRIMARY_BLENDER_HOST})
        except ManifestError as exc:
            raise ManifestError(
                f"checksum for {filename} came from mirror {host} and no second mirror "
                f"could confirm it: {exc}"
            ) from exc
        if parse_sha256_file(text2).get(filename) != sha:
            raise ManifestError(f"mirrors disagree about the checksum of {filename}")
        return sha
