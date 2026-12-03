"""Coordinator settings, read from arguments and environment variables."""

from __future__ import annotations

import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from blendstead_core import DEFAULT_PORT
from blendstead_core.paths import user_data_dir

TOKEN_FILE = "token.txt"


@dataclass
class Settings:
    data_dir: Path
    token: str
    host: str = "0.0.0.0"
    port: int = DEFAULT_PORT
    heartbeat_interval_s: int = 10
    # A worker with no heartbeat for this long is shown as offline.
    offline_after_s: int = 30
    # A task whose lease is not renewed for this long goes back in the queue.
    lease_s: int = 60
    claim_wait_max_s: float = 25.0
    sweep_interval_s: float = 5.0
    upload_chunk_size: int = 8 * 1024 * 1024
    max_upload_bytes: int = 20 * 1024**3
    # Adaptive chunking aims for tasks of about this long (render + scene load).
    target_task_s: float = 300.0
    # Keep verified Blender builds on the coordinator so workers download them over the LAN.
    blender_cache: bool = True
    # Base URL used in notification links; default http://<hostname>:<port>.
    public_url: str | None = None
    notifications: bool = True
    # Storage policy defaults; the dashboard and API can change them (stored in the database).
    retention_days: float | None = None
    max_storage_gb: float | None = None
    blender_cache_gb: float | None = 30.0
    upload_expiry_h: float = 24.0  # unfinished uploads older than this are removed
    cleanup_interval_s: float = 600.0
    # Copy finished frames to this folder (e.g. a NAS share); the dashboard can change it.
    copy_dir: str | None = None
    copy_by_default: bool = True  # with copy_dir set: copy every job unless it opts out
    # HTTPS: certificate and key files (PEM). tls_self_signed makes them on first run.
    tls_cert: Path | None = None
    tls_key: Path | None = None

    @property
    def dashboard_url(self) -> str:
        import socket

        scheme = "https" if self.tls else "http"
        return (self.public_url or f"{scheme}://{socket.gethostname()}:{self.port}").rstrip("/")

    @property
    def tls(self) -> bool:
        return self.tls_cert is not None

    @property
    def db_path(self) -> Path:
        return self.data_dir / "blendstead.db"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def projects_dir(self) -> Path:
        return self.data_dir / "projects"

    @property
    def results_dir(self) -> Path:
        return self.data_dir / "results"

    @property
    def blender_cache_dir(self) -> Path:
        return self.data_dir / "blender-cache"

    @classmethod
    def load(
        cls,
        data_dir: Path | None = None,
        host: str | None = None,
        port: int | None = None,
    ) -> Settings:
        data_dir = Path(
            data_dir or os.environ.get("BLENDSTEAD_DATA") or user_data_dir() / "coordinator"
        )
        data_dir.mkdir(parents=True, exist_ok=True)
        return cls(
            data_dir=data_dir,
            token=load_or_create_token(data_dir),
            host=host or os.environ.get("BLENDSTEAD_HOST", "0.0.0.0"),
            port=int(port or os.environ.get("BLENDSTEAD_PORT", DEFAULT_PORT)),
            public_url=os.environ.get("BLENDSTEAD_PUBLIC_URL") or None,
            retention_days=_float_env("BLENDSTEAD_RETENTION_DAYS"),
            max_storage_gb=_float_env("BLENDSTEAD_MAX_STORAGE_GB"),
            blender_cache_gb=_float_env("BLENDSTEAD_BLENDER_CACHE_GB", 30.0),
            copy_dir=os.environ.get("BLENDSTEAD_COPY_DIR") or None,
            copy_by_default=os.environ.get("BLENDSTEAD_COPY_BY_DEFAULT", "1").lower() not in ("0", "false", "no"),
        )


def _float_env(name: str, default: float | None = None) -> float | None:
    """A positive number, or None for 0 / \"off\" / \"none\"."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    if raw.strip().lower() in ("0", "off", "none"):
        return None
    return float(raw)


def load_or_create_token(data_dir: Path) -> str:
    """BLENDSTEAD_TOKEN wins; otherwise read token.txt, creating it on first run."""
    if env := os.environ.get("BLENDSTEAD_TOKEN"):
        return env.strip()
    path = data_dir / TOKEN_FILE
    token = secrets.token_urlsafe(32)
    try:
        # O_EXCL: if two processes start at once, only one creates the token.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        existing = _read_token(path)
        if existing:
            return existing
        path.write_text(token + "\n", encoding="utf-8")  # empty file: replace it
        return token
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    return token


def _read_token(path: Path) -> str:
    # The creating process may still be writing; give it a moment.
    for _ in range(20):
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
        time.sleep(0.05)
    return ""
