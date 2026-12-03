"""Run Blender in the background and follow its output."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import psutil

from blendstead_core.frames import blender_frame_arg
from blendstead_core.schemas import RenderSettings

log = logging.getLogger("blendstead.runner")

SCRIPTS = Path(__file__).parent / "scripts"
LOG_LINES = 400

FRA_RE = re.compile(r"\bFra:(\d+)\b")
CYCLES_SAMPLE_RE = re.compile(r"\bSample (\d+)/(\d+)")
EEVEE_SAMPLE_RE = re.compile(r"Rendering (\d+) / (\d+) samples")
SAVED_RE = re.compile(r"Saved: '(.+?)'")


class TaskCancelled(Exception):
    pass


class BlenderFailed(RuntimeError):
    def __init__(self, message: str, log_tail: str):
        super().__init__(message)
        self.log_tail = log_tail


@dataclass
class RenderProgress:
    """Turns Blender's output lines into a 0..1 progress value and saved-file events."""

    total_frames: int
    frames_saved: int = 0
    frame: int | None = None
    sample_fraction: float = 0.0
    saved: list[Path] = field(default_factory=list)

    def feed(self, line: str) -> Path | None:
        if m := FRA_RE.search(line):
            frame = int(m.group(1))
            if frame != self.frame:
                self.frame, self.sample_fraction = frame, 0.0
        if m := CYCLES_SAMPLE_RE.search(line) or EEVEE_SAMPLE_RE.search(line):
            done, total = int(m.group(1)), int(m.group(2))
            if total:
                self.sample_fraction = min(done / total, 1.0)
        if m := SAVED_RE.search(line):
            path = Path(m.group(1))
            self.saved.append(path)
            self.frames_saved += 1
            self.sample_fraction = 0.0
            return path
        return None

    @property
    def fraction(self) -> float:
        if not self.total_frames:
            return 0.0
        return min((self.frames_saved + self.sample_fraction) / self.total_frames, 1.0)


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        parent = psutil.Process(proc.pid)
        for child in parent.children(recursive=True):
            child.kill()
        parent.kill()
    except psutil.NoSuchProcess:
        pass


def run_blender(
    cmd: list[str],
    *,
    cwd: Path,
    on_line: Callable[[str], None],
    cancel: threading.Event,
) -> tuple[int, str]:
    """Run Blender, call ``on_line`` per output line, return (exit code, last lines)."""
    log.debug("running: %s", " ".join(cmd))
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    def watch() -> None:
        while proc.poll() is None:
            if cancel.wait(0.5):
                _kill_tree(proc)
                return

    threading.Thread(target=watch, daemon=True).start()
    tail: deque[str] = deque(maxlen=LOG_LINES)
    assert proc.stdout is not None
    for raw in proc.stdout:
        line = raw.rstrip("\r\n")
        tail.append(line)
        try:
            on_line(line)
        except Exception:
            _kill_tree(proc)
            raise
    code = proc.wait()
    if cancel.is_set():
        raise TaskCancelled()
    return code, "\n".join(tail)


class BlenderExecutor:
    """Builds the Blender command lines for inspect and render tasks."""

    def __init__(self, scripts_dir: Path = SCRIPTS):
        self.scripts_dir = scripts_dir

    @staticmethod
    def _base(blender_cmd: list[str], blend: Path, allow_scripts: bool) -> list[str]:
        # Order matters: options that affect loading come before the file;
        # everything after the file runs on the loaded scene, left to right.
        autoexec = "--enable-autoexec" if allow_scripts else "--disable-autoexec"
        return [*blender_cmd, "-b", autoexec, str(blend), "--python-exit-code", "1"]

    def inspect(
        self,
        blender_cmd: list[str],
        blend: Path,
        workdir: Path,
        *,
        allow_scripts: bool,
        cancel: threading.Event,
    ) -> tuple[dict, str]:
        out = workdir / "inspection.json"
        cmd = [
            *self._base(blender_cmd, blend, allow_scripts),
            "--python", str(self.scripts_dir / "inspect_scene.py"),
            "--", "--out", str(out),
        ]
        code, tail = run_blender(cmd, cwd=workdir, on_line=lambda _: None, cancel=cancel)
        if code != 0 or not out.is_file():
            raise BlenderFailed(f"inspection exited with code {code}", tail)
        return json.loads(out.read_text(encoding="utf-8")), tail

    def render(
        self,
        blender_cmd: list[str],
        blend: Path,
        workdir: Path,
        frames: list[int],
        settings: RenderSettings,
        *,
        cancel: threading.Event,
        on_progress: Callable[[float], None],
        on_saved: Callable[[Path], None],
        wrapper: list[str] | None = None,
        extra: dict | None = None,
        output_name: str = "frame_####",
    ) -> tuple[Path, str]:
        out_dir = workdir / "out"
        out_dir.mkdir(parents=True, exist_ok=True)
        settings_file = workdir / "settings.json"
        settings_file.write_text(json.dumps({**settings.model_dump(), **(extra or {})}), encoding="utf-8")
        cmd = [
            *(wrapper or []),  # e.g. xvfb-run for EEVEE on headless Linux
            *self._base(blender_cmd, blend, settings.allow_scripts),
            *(["-S", settings.scene] if settings.scene else []),  # the scene to render
            "--python", str(self.scripts_dir / "task_setup.py"),
            "-o", str(out_dir / output_name),
            "-x", "1",
            "-f", blender_frame_arg(frames),
            "--", "--settings", str(settings_file),
        ]
        progress = RenderProgress(total_frames=len(frames))

        def on_line(line: str) -> None:
            if line.startswith("BLENDSTEAD"):
                log.info("%s", line)
            saved = progress.feed(line)
            on_progress(progress.fraction)
            if saved is not None:
                on_saved(saved)

        code, tail = run_blender(cmd, cwd=workdir, on_line=on_line, cancel=cancel)
        if code != 0:
            raise BlenderFailed(f"Blender exited with code {code}", tail)
        return out_dir, tail

    def merge(
        self,
        blender_cmd: list[str],
        workdir: Path,
        spec: dict,
        out_path: Path,
        *,
        cancel: threading.Event,
    ) -> str:
        """Stitch tiles with Blender's bundled OpenImageIO; returns the log tail."""
        spec_file = workdir / "tiles.json"
        spec_file.write_text(json.dumps(spec), encoding="utf-8")
        cmd = [
            *blender_cmd, "-b", "--factory-startup", "--python-exit-code", "1",
            "--python", str(self.scripts_dir / "merge_tiles.py"),
            "--", "--spec", str(spec_file), "--out", str(out_path),
        ]
        code, tail = run_blender(cmd, cwd=workdir, on_line=lambda _: None, cancel=cancel)
        if code != 0 or not out_path.is_file():
            raise BlenderFailed(f"merging tiles exited with code {code}", tail)
        return tail

    def encode(
        self,
        blender_cmd: list[str],
        workdir: Path,
        frames: list[str],
        fps: float,
        out_path: Path,
        *,
        cancel: threading.Event,
    ) -> str:
        """Encode an image sequence to H.264 MP4 with Blender's sequencer; returns the log tail."""
        spec_file = workdir / "video.json"
        spec_file.write_text(json.dumps({"frames": frames, "fps": fps}), encoding="utf-8")
        cmd = [
            *blender_cmd, "-b", "--factory-startup", "--python-exit-code", "1",
            "--python", str(self.scripts_dir / "encode_video.py"),
            "--", "--spec", str(spec_file), "--out", str(out_path),
        ]
        code, tail = run_blender(cmd, cwd=workdir, on_line=lambda _: None, cancel=cancel)
        if code != 0 or not out_path.is_file():
            raise BlenderFailed(f"encoding the video exited with code {code}", tail)
        return tail
