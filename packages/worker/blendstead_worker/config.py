"""Worker settings and its persisted identity."""

from __future__ import annotations

import logging
import os
import socket
from dataclasses import dataclass
from pathlib import Path

from blendstead_core.paths import user_data_dir


def _discover() -> str:
    from blendstead_core.discovery import discover

    log = logging.getLogger("blendstead.worker")
    log.info("no coordinator URL given; looking for one on the LAN (mDNS) ...")
    found = discover(timeout_s=8)
    if not found:
        raise SystemExit(
            "no coordinator found on the LAN; set --coordinator or BLENDSTEAD_URL, "
            "e.g. http://192.168.1.10:8420"
        )
    for coordinator in found:
        if url := coordinator.reachable_url():
            log.info("found %s at %s", coordinator.name, url)
            return url
        log.warning("found %s but none of %s answered", coordinator.name, ", ".join(coordinator.urls))
    raise SystemExit("coordinators were found on the LAN but none could be reached; set --coordinator")


@dataclass
class WorkerConfig:
    coordinator_url: str
    token: str
    name: str
    state_dir: Path  # worker id, project cache, logs
    blender_dir: Path  # cached Blender builds, one folder per version

    @property
    def worker_id_file(self) -> Path:
        return self.state_dir / "worker_id"

    def load_worker_id(self) -> str | None:
        try:
            value = self.worker_id_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        return value or None

    def save_worker_id(self, worker_id: str) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.worker_id_file.write_text(worker_id + "\n", encoding="utf-8")

    @classmethod
    def load(
        cls,
        coordinator_url: str | None = None,
        token: str | None = None,
        name: str | None = None,
        state_dir: Path | None = None,
        blender_dir: Path | None = None,
    ) -> WorkerConfig:
        url = coordinator_url or os.environ.get("BLENDSTEAD_URL") or _discover()
        token = token or os.environ.get("BLENDSTEAD_TOKEN")
        if not token:
            raise SystemExit("set --token or BLENDSTEAD_TOKEN (see the coordinator's token.txt)")
        root = user_data_dir()
        return cls(
            coordinator_url=url.rstrip("/"),
            token=token.strip(),
            name=name or os.environ.get("BLENDSTEAD_WORKER_NAME") or socket.gethostname(),
            state_dir=Path(state_dir or root / "worker"),
            blender_dir=Path(blender_dir or os.environ.get("BLENDSTEAD_BLENDER_DIR") or root / "blender"),
        )
