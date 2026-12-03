"""Read the Blender version a .blend file was saved with, without starting Blender.

Two header layouts exist:

* Legacy (12 bytes), every Blender up to 4.x:
  ``BLENDER`` + pointer size (``_`` = 4 bytes, ``-`` = 8 bytes)
  + endianness (``v`` = little, ``V`` = big) + 3-digit version, e.g. ``BLENDER-v405``.

* Large (Blender 5.0+):
  ``BLENDER`` + 2-digit header size + ``-`` + 2-digit file-format version
  + endianness + 4-digit version, e.g. ``BLENDER17-01v0500``.
  Always 8-byte pointers.

Files may be compressed: zstd (Blender 3.0+) or gzip (older). Only the start
of the stream is decompressed.
"""

from __future__ import annotations

import gzip
import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
GZIP_MAGIC = b"\x1f\x8b"

_LEGACY_RE = re.compile(rb"^BLENDER([_-])([vV])(\d{3})")
_LARGE_RE = re.compile(rb"^BLENDER(\d{2})-(\d{2})([vV])(\d{4})")

_READ_SIZE = 64

Compression = Literal["none", "zstd", "gzip"]


class BlendHeaderError(ValueError):
    """The data is not a readable .blend file."""


@dataclass(frozen=True)
class BlendHeader:
    major: int
    minor: int
    pointer_size: int  # 4 or 8
    little_endian: bool
    compression: Compression
    layout: Literal["legacy", "large"]
    header_size: int
    file_format_version: int | None = None  # only in the large layout

    @property
    def version(self) -> str:
        """Major.minor series, e.g. ``"4.5"``. The header has no patch number."""
        return f"{self.major}.{self.minor}"


def parse_header(data: bytes, compression: Compression = "none") -> BlendHeader:
    """Parse the decompressed first bytes of a .blend file."""
    if m := _LARGE_RE.match(data):
        size, fmt, endian, ver = m.groups()
        number = int(ver)
        return BlendHeader(
            major=number // 100,
            minor=number % 100,
            pointer_size=8,
            little_endian=endian == b"v",
            compression=compression,
            layout="large",
            header_size=int(size),
            file_format_version=int(fmt),
        )
    if m := _LEGACY_RE.match(data):
        ptr, endian, ver = m.groups()
        number = int(ver)
        return BlendHeader(
            major=number // 100,
            minor=number % 100,
            pointer_size=4 if ptr == b"_" else 8,
            little_endian=endian == b"v",
            compression=compression,
            layout="legacy",
            header_size=12,
        )
    if data.startswith(b"BLENDER"):
        raise BlendHeaderError(f"unrecognised .blend header layout: {data[:24]!r}")
    raise BlendHeaderError("not a .blend file (missing BLENDER magic)")


def _read_exact(stream: BinaryIO, n: int) -> bytes:
    chunks: list[bytes] = []
    remaining = n
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            break
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _zstd_reader(raw: BinaryIO) -> BinaryIO:
    try:
        from compression import zstd  # Python 3.14+

        return zstd.ZstdFile(raw)  # type: ignore[return-value]
    except ImportError:
        import zstandard

        return zstandard.ZstdDecompressor().stream_reader(raw, read_across_frames=True)


def read_header_from(f: BinaryIO) -> BlendHeader:
    """Read the header from a seekable binary stream positioned at the file start.

    Compressed files are decompressed straight from the stream, so large files
    are never read into memory.
    """
    origin = f.tell()
    start = _read_exact(f, _READ_SIZE)
    if not (start.startswith(ZSTD_MAGIC) or start.startswith(GZIP_MAGIC)):
        return parse_header(start, "none")
    f.seek(origin)
    compression: Compression
    if start.startswith(ZSTD_MAGIC):
        stream, compression = _zstd_reader(f), "zstd"
    else:
        stream, compression = gzip.GzipFile(fileobj=f), "gzip"
    try:
        data = _read_exact(stream, _READ_SIZE)
    except Exception as exc:  # corrupt or truncated compressed data
        raise BlendHeaderError(f"could not decompress {compression} .blend: {exc}") from exc
    return parse_header(data, compression)


def read_header_bytes(data: bytes) -> BlendHeader:
    """Read the header from the bytes of a .blend file (or at least its start)."""
    return read_header_from(io.BytesIO(data))


def read_header(path: str | Path) -> BlendHeader:
    """Read the header of a .blend file on disk."""
    with open(path, "rb") as f:
        return read_header_from(f)
