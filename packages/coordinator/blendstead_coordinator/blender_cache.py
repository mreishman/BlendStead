"""The coordinator's own copy of Blender builds, served to workers over the LAN.

The first time a worker asks for a build, the coordinator starts downloading
it too (from the same verified sources). Once its copy is complete and the
checksum matches, later workers get the coordinator's copy first in their URL
list, so a farm of N workers downloads each build from the internet about
twice instead of N times. Workers verify the same SHA-256 either way.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from pathlib import Path

import httpx

from blendstead_core.download import ChecksumError, download
from blendstead_core.net import USER_AGENT, is_allowed_blender_url, ssl_context
from blendstead_core.schemas import BlenderBuild

log = logging.getLogger("blendstead.blender_cache")

FILENAME_RE = re.compile(r"^blender-\d+\.\d+\.\d+-(windows|linux|macos)-(x64|arm64)\.(zip|tar\.xz|dmg)$")
URL_PREFIX = "/api/blender/cache/"

HttpFactory = Callable[[], httpx.Client]


def _default_http() -> httpx.Client:
    return httpx.Client(verify=ssl_context(), timeout=httpx.Timeout(60.0),
                        headers={"User-Agent": USER_AGENT})


class BlenderCache:
    def __init__(self, root: Path, *, enabled: bool = True, http_factory: HttpFactory = _default_http):
        self.root = root
        self.enabled = enabled
        self._http_factory = http_factory
        self._inflight: set[str] = set()
        self._lock = threading.Lock()

    def path(self, filename: str) -> Path:
        if not FILENAME_RE.match(filename):
            raise ValueError(f"not a Blender build file name: {filename!r}")
        return self.root / filename

    def _marker(self, filename: str) -> Path:
        return self.root / f"{filename}.sha256"

    def ready(self, build: BlenderBuild) -> bool:
        marker = self._marker(build.filename)
        return (
            self.path(build.filename).is_file()
            and marker.is_file()
            and marker.read_text(encoding="utf-8").strip() == build.sha256
        )

    def urls_for(self, build: BlenderBuild) -> list[str]:
        """The build's URLs, with the LAN copy first when it is ready; starts filling it if not."""
        if not self.enabled:
            return build.urls
        if self.ready(build):
            return [URL_PREFIX + build.filename, *build.urls]
        self.fill_async(build)
        return build.urls

    def fill_async(self, build: BlenderBuild) -> None:
        with self._lock:
            if build.filename in self._inflight:
                return
            self._inflight.add(build.filename)
        threading.Thread(target=self._fill, args=(build,), name=f"cache {build.filename}", daemon=True).start()

    def _fill(self, build: BlenderBuild) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with self._http_factory() as http:
                for url in build.urls:
                    if not is_allowed_blender_url(url):
                        continue
                    try:
                        download(http, url, self.path(build.filename), sha256=build.sha256)
                        self._marker(build.filename).write_text(build.sha256 + "\n", encoding="utf-8")
                        log.info("cached %s for LAN workers", build.filename)
                        return
                    except (httpx.HTTPError, ChecksumError) as exc:
                        log.warning("caching %s from %s failed: %s", build.filename, url, exc)
        except Exception:
            log.exception("caching %s failed", build.filename)
        finally:
            with self._lock:
                self._inflight.discard(build.filename)
