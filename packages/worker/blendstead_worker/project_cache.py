"""Download and unpack projects once per content hash."""

from __future__ import annotations

import logging
import shutil
import threading
from pathlib import Path, PurePosixPath

from blendstead_core.client import FarmClient
from blendstead_core.safezip import safe_extract
from blendstead_core.schemas import AssignedProject

log = logging.getLogger("blendstead.projects")

READY = ".ready"  # holds the main .blend's path relative to the project folder


class ProjectCache:
    def __init__(self, root: Path, client: FarmClient):
        self.root = root
        self.client = client
        self._lock = threading.Lock()

    def cached(self) -> list[str]:
        """Content hashes of projects ready on this worker (for scheduling affinity)."""
        if not self.root.is_dir():
            return []
        return sorted(p.name for p in self.root.iterdir() if (p / READY).is_file())

    def ensure(self, project: AssignedProject) -> Path:
        folder = self.root / project.sha256
        marker = folder / READY
        with self._lock:
            if marker.is_file():
                main = folder / marker.read_text(encoding="utf-8").strip()
                if main.exists():
                    return main
            shutil.rmtree(folder, ignore_errors=True)
            files = folder / "files"
            files.mkdir(parents=True)
            log.info("downloading project %s (%d MB)", project.filename, project.size // 10**6)
            if project.kind == "blend":
                name = Path(project.filename).name
                if not name.lower().endswith(".blend"):
                    name += ".blend"
                self.client.download_project(project.id, files / name, project.sha256)
                rel = f"files/{name}"
            else:
                archive = self.client.download_project(
                    project.id, folder / "archive.zip", project.sha256
                )
                safe_extract(archive, files)
                archive.unlink()
                rel = f"files/{PurePosixPath(project.main_blend)}"
            main = folder / rel
            if not main.is_file():
                raise FileNotFoundError(f"main .blend {project.main_blend!r} not in project")
            marker.write_text(rel + "\n", encoding="utf-8")
            return main
