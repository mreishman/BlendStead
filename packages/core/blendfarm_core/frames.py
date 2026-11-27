"""Frame lists: splitting into chunks and formatting for Blender's ``-f``."""

from __future__ import annotations

import re

_RANGE_RE = re.compile(r"^\s*(-?\d+)\s*(?:-\s*(-?\d+)\s*)?$")


def frame_list(start: int, end: int, step: int = 1) -> list[int]:
    if step < 1:
        raise ValueError("step must be >= 1")
    if end < start:
        raise ValueError(f"end frame {end} is before start frame {start}")
    return list(range(start, end + 1, step))


def chunk(frames: list[int], size: int) -> list[list[int]]:
    if size < 1:
        raise ValueError("chunk size must be >= 1")
    return [frames[i : i + size] for i in range(0, len(frames), size)]


def parse_frame_range(text: str) -> tuple[int, int]:
    """``"1-250"`` → (1, 250); ``"12"`` → (12, 12)."""
    m = _RANGE_RE.match(text)
    if not m:
        raise ValueError(f"not a frame range: {text!r}")
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) is not None else start
    if end < start:
        raise ValueError(f"end frame {end} is before start frame {start}")
    return start, end


def blender_frame_arg(frames: list[int]) -> str:
    """Format frames for ``blender -f``: runs become ``a..b``, e.g. ``1..4,7,9..10``."""
    if not frames:
        raise ValueError("no frames")
    ordered = sorted(set(frames))
    parts: list[str] = []
    run_start = prev = ordered[0]
    for f in [*ordered[1:], None]:
        if f is not None and f == prev + 1:
            prev = f
            continue
        parts.append(str(run_start) if run_start == prev else f"{run_start}..{prev}")
        if f is not None:
            run_start = prev = f
    return ",".join(parts)
