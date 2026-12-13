"""Download, verify, unpack and cache Blender builds, one folder per version."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from pathlib import Path

import httpx

from blendstead_core.client import FarmAPIError, FarmClient
from blendstead_core.download import ChecksumError, download
from blendstead_core.net import USER_AGENT, is_allowed_blender_url, ssl_context
from blendstead_core.paths import long_path, replace_path
from blendstead_core.safezip import safe_extract

log = logging.getLogger("blendstead.blender")

MARKER = ".blendstead-ok"  # holds the executable's path relative to the version folder
LOCK_STALE_S = 2 * 3600


class BlenderInstallError(RuntimeError):
    pass


def installed_versions(blender_dir: Path) -> list[str]:
    if not blender_dir.is_dir():
        return []
    return sorted(p.name for p in blender_dir.iterdir() if (p / MARKER).is_file())


def find_executable(root: Path, os_name: str) -> Path:
    if os_name == "windows":
        candidates = [*root.glob("blender.exe"), *root.glob("*/blender.exe")]
    elif os_name == "macos":
        candidates = [*root.glob("Blender.app/Contents/MacOS/Blender")]
    else:
        candidates = [p for p in [*root.glob("blender"), *root.glob("*/blender")] if p.is_file()]
    if not candidates:
        raise BlenderInstallError(f"no Blender executable found under {root}")
    return candidates[0]


class _FileLock:
    """Cross-process lock: one download per version, even with several worker processes."""

    def __init__(self, path: Path, timeout_s: float = 3 * 3600):
        self.path, self.timeout_s = path, timeout_s

    def __enter__(self) -> _FileLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout_s
        while True:
            try:
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > LOCK_STALE_S:
                        self.path.unlink(missing_ok=True)  # left by a crashed process
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() > deadline:
                    raise BlenderInstallError(f"timed out waiting for {self.path}") from None
                time.sleep(2)

    def __exit__(self, *exc: object) -> None:
        self.path.unlink(missing_ok=True)


class BlenderManager:
    def __init__(
        self,
        blender_dir: Path,
        client: FarmClient,
        os_name: str,
        arch: str,
        *,
        http: httpx.Client | None = None,
    ):
        self.blender_dir = blender_dir
        self.client = client
        self.os_name = os_name
        self.arch = arch
        self._http = http
        self._lock = threading.Lock()

    def installed(self, version: str) -> list[str] | None:
        marker = self.blender_dir / version / MARKER
        if not marker.is_file():
            return None
        exe = self.blender_dir / version / marker.read_text(encoding="utf-8").strip()
        return [str(exe)] if exe.exists() else None

    def ensure(self, version: str) -> list[str]:
        """Return the command to run this Blender version, installing it first if needed."""
        if cmd := self.installed(version):
            return cmd
        with self._lock, _FileLock(self.blender_dir / f"{version}.lock"):
            if cmd := self.installed(version):  # another process finished it meanwhile
                return cmd
            return self._install(version)

    # --- install steps ---
    def _install(self, version: str) -> list[str]:
        build = self.client.resolve_blender(version, self.os_name, self.arch)
        if build.version != version:
            raise BlenderInstallError(f"asked for {version}, coordinator offered {build.version}")
        archive = self._download(build.filename, build.sha256, build.urls, build.size)

        final = self.blender_dir / version
        tmp = self.blender_dir / f"{version}.tmp"
        shutil.rmtree(long_path(tmp), ignore_errors=True)
        log.info("unpacking %s", archive.name)
        self._extract(archive, tmp)
        exe = find_executable(tmp, self.os_name)
        self._check_runs(exe)
        rel = exe.relative_to(tmp).as_posix()
        (tmp / MARKER).write_text(rel + "\n", encoding="utf-8")
        shutil.rmtree(long_path(final), ignore_errors=True)  # an unfinished earlier attempt
        replace_path(tmp, final)
        archive.unlink(missing_ok=True)
        log.info("Blender %s ready", version)
        return [str(final / rel)]

    def _download(self, filename: str, sha256: str, urls: list[str], size: int | None) -> Path:
        dest = self.blender_dir / "downloads" / filename
        errors = []
        http = self._http or httpx.Client(
            verify=ssl_context(), timeout=httpx.Timeout(60.0), headers={"User-Agent": USER_AGENT}
        )
        try:
            for url in urls:
                lan = url.startswith("/api/blender/cache/")  # the coordinator's verified copy
                if not lan and not is_allowed_blender_url(url):
                    errors.append(f"{url}: host not in the allowed Blender sources")
                    continue
                log.info("downloading %s (%s)", url, f"{size / 1e6:.0f} MB" if size else "size unknown")
                last = [0.0]

                def progress(done: int, total: int | None) -> None:
                    if total and done / total - last[0] >= 0.1:
                        last[0] = done / total
                        log.info("  %s: %d%%", filename, 100 * done // total)

                try:
                    if lan:
                        return self.client.download(url, dest, sha256=sha256, on_progress=progress)
                    return download(http, url, dest, sha256=sha256, on_progress=progress)
                except (httpx.HTTPError, ChecksumError, FarmAPIError) as exc:
                    log.warning("download from %s failed: %s", url, exc)
                    errors.append(f"{url}: {exc}")
        finally:
            if self._http is None:
                http.close()
        raise BlenderInstallError("could not download Blender: " + "; ".join(errors))

    def _extract(self, archive: Path, dest: Path) -> None:
        name = archive.name
        if name.endswith(".zip"):
            safe_extract(archive, dest)
        elif name.endswith(".tar.xz"):
            dest.mkdir(parents=True)
            with tarfile.open(archive, "r:xz") as tf:
                tf.extractall(dest, filter="data")
        elif name.endswith(".dmg"):
            self._extract_dmg(archive, dest)
        else:
            raise BlenderInstallError(f"unknown archive type: {name}")

    @staticmethod
    def _extract_dmg(archive: Path, dest: Path) -> None:
        mount = Path(tempfile.mkdtemp(prefix="blendstead-dmg-"))
        subprocess.run(
            ["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", str(mount), str(archive)],
            check=True, capture_output=True,
        )
        try:
            dest.mkdir(parents=True)
            subprocess.run(
                ["ditto", str(mount / "Blender.app"), str(dest / "Blender.app")],
                check=True, capture_output=True,
            )
        finally:
            subprocess.run(["hdiutil", "detach", str(mount)], capture_output=True)
            shutil.rmtree(mount, ignore_errors=True)
        subprocess.run(["xattr", "-dr", "com.apple.quarantine", str(dest)], capture_output=True)

    @staticmethod
    def _check_runs(exe: Path) -> None:
        try:
            out = subprocess.run(
                [str(exe), "--version"], capture_output=True, text=True, timeout=180,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise BlenderInstallError(f"{exe} does not start: {exc}") from exc
        if out.returncode != 0 or "Blender" not in out.stdout:
            raise BlenderInstallError(
                f"{exe} --version failed ({out.returncode}): {(out.stdout + out.stderr)[-500:]}"
            )
        log.info("installed %s", out.stdout.splitlines()[0])
