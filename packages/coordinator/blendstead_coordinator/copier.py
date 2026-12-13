"""Copy finished frames (and videos) to a folder such as a NAS share.

The copy folder is set once for the farm (dashboard Storage page, API or
``BLENDSTEAD_COPY_DIR``); each job copies into its own sub-folder of it. Copies run
on a background thread after each upload, so a slow or offline NAS never holds up
rendering. A failed copy is reported on the job and can be repeated with the
"copy-again" job action. Files are written under a temporary name and renamed when
complete, so a half-copied frame never looks finished.
"""

from __future__ import annotations

import logging
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlmodel import Session, select

from blendstead_core.paths import replace_path
from blendstead_core.schemas import CopySettings, scene_folder

from .config import Settings
from .models import FarmSetting, Job, Output

log = logging.getLogger("blendstead.copier")
COPY_KEY = "copy"


def load_copy_settings(session: Session, settings: Settings) -> CopySettings:
    row = session.get(FarmSetting, COPY_KEY)
    if row is not None:
        return CopySettings.model_validate_json(row.value_json)
    return CopySettings(folder=settings.copy_dir, by_default=bool(settings.copy_dir and settings.copy_by_default))


def save_copy_settings(session: Session, value: CopySettings) -> None:
    row = session.get(FarmSetting, COPY_KEY) or FarmSetting(key=COPY_KEY, value_json="{}")
    row.value_json = value.model_dump_json()
    session.add(row)


def check_folder(folder: str) -> str | None:
    """A problem with the copy folder, or None if the coordinator can write there."""
    path = Path(folder)
    if not path.is_absolute():
        return "use a full path, e.g. \\\\nas\\renders on Windows or /mnt/nas/renders"
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".blendstead-write-test-{uuid.uuid4().hex[:8]}"
        probe.write_bytes(b"ok")
        probe.unlink()
    except OSError as exc:
        return f"the coordinator cannot write to {folder}: {exc.strerror or exc}"
    return None


def subfolder(requested: str | None, job_name: str, job_id: str) -> Path:
    """A relative folder inside the copy folder: the request's parts made safe, or "<job name> (<id>)"."""
    if requested:
        parts = [scene_folder(p) for p in re.split(r"[\\/]+", requested) if p.strip(" .")]
        if parts:
            return Path(*parts)
    return Path(f"{scene_folder(job_name)} ({job_id[:6]})")


def relative_name(output: Output) -> str:
    """The output's path inside its job folder: "frame_0001.png" or "<scene>/frame_0001.png"."""
    parts = Path(output.path).parts  # {job}/frames/[{scene}/]{file}
    return "/".join(parts[2:]) if len(parts) > 2 else output.filename


class Copier:
    def __init__(self, engine, settings: Settings, *, workers: int = 2):
        self.engine = engine
        self.settings = settings
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="copy")
        self._lock = threading.Lock()
        self._pending: set[str] = set()

    def submit(self, output_id: str) -> None:
        with self._lock:
            if output_id in self._pending:
                return
            self._pending.add(output_id)
        self._pool.submit(self._run, output_id)

    def copy_all(self, job_id: str) -> int:
        """Queue every finished frame and video of the job; returns how many."""
        with Session(self.engine) as session:
            ids = session.exec(select(Output.id).where(
                Output.job_id == job_id, Output.kind.in_(("frame", "video")))).all()  # type: ignore[attr-defined]
        for oid in ids:
            self.submit(oid)
        return len(ids)

    def wait(self) -> None:
        """Block until queued copies are done (tests)."""
        while True:
            with self._lock:
                if not self._pending:
                    return
            threading.Event().wait(0.02)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _run(self, output_id: str) -> None:
        try:
            self._copy(output_id)
        except Exception:  # never let one copy stop the pool
            log.exception("copying output %s failed", output_id)
        finally:
            with self._lock:
                self._pending.discard(output_id)

    def _copy(self, output_id: str) -> None:
        with Session(self.engine) as session:
            out = session.get(Output, output_id)
            if out is None or out.kind not in ("frame", "video"):
                return
            job = session.get(Job, out.job_id)
            if job is None or not job.copy_dir:
                return
            src = self.settings.results_dir / out.path
            dest = Path(job.copy_dir) / relative_name(out)
            tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex[:8]}.part")
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, tmp)
                replace_path(tmp, dest, timeout_s=5)
            except OSError as exc:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                job.copy_error = f"could not copy {relative_name(out)} to {job.copy_dir}: {exc.strerror or exc}"
                log.warning("%s", job.copy_error)
                session.add(job)
                session.commit()
                return
            out.copied_at = time.time()
            session.add(out)
            session.commit()
