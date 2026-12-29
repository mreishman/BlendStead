import hashlib
import io
import zipfile
from pathlib import Path

import httpx
import pytest

from blendstead_coordinator.api.jobs import iter_zip
from blendstead_core.download import ChecksumError, download
from blendstead_core.frames import blender_frame_arg, chunk, frame_list, parse_frame_range
from blendstead_core.safezip import (
    UnsafeArchiveError,
    check_members,
    pick_main_blend,
    safe_extract,
)
from blendstead_worker.runner import RenderProgress


# --- frames ---------------------------------------------------------------------------
def test_frame_list_and_chunks():
    frames = frame_list(1, 10, 2)
    assert frames == [1, 3, 5, 7, 9]
    assert chunk(frames, 2) == [[1, 3], [5, 7], [9]]


def test_frame_list_rejects_bad_ranges():
    with pytest.raises(ValueError):
        frame_list(5, 1)
    with pytest.raises(ValueError):
        frame_list(1, 5, 0)


@pytest.mark.parametrize(
    ("frames", "expected"),
    [([1], "1"), ([1, 2, 3, 4], "1..4"), ([1, 2, 3, 5, 7, 8], "1..3,5,7..8"), ([5, 3, 4], "3..5")],
)
def test_blender_frame_arg(frames, expected):
    assert blender_frame_arg(frames) == expected


def test_parse_frame_range():
    assert parse_frame_range("1-250") == (1, 250)
    assert parse_frame_range(" 12 ") == (12, 12)
    with pytest.raises(ValueError):
        parse_frame_range("9-3")


# --- safe zip ------------------------------------------------------------------------
def make_zip(entries: dict[str, bytes]) -> io.BytesIO:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    buf.seek(0)
    return buf


@pytest.mark.parametrize("bad", ["../evil.txt", "a/../../evil.txt", "/abs.txt", "C:/win.txt", "..\\evil.txt"])
def test_unsafe_paths_rejected(bad):
    with zipfile.ZipFile(make_zip({bad: b"x"})) as zf, pytest.raises(UnsafeArchiveError):
        check_members(zf)


def test_symlink_rejected():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "target")
    with zipfile.ZipFile(buf) as zf, pytest.raises(UnsafeArchiveError, match="symlink"):
        check_members(zf)


def test_size_limit():
    with zipfile.ZipFile(make_zip({"a": b"x" * 100})) as zf, pytest.raises(UnsafeArchiveError):
        check_members(zf, max_bytes=50)


def test_pick_main_blend():
    assert pick_main_blend(["shot.blend", "tex/a.png"]) == "shot.blend"
    assert pick_main_blend(["main.blend", "libs/chars.blend"]) == "main.blend"
    assert pick_main_blend(["a/x.blend", "a/y.blend"], "a/y.blend") == "a/y.blend"
    with pytest.raises(ValueError, match="choose main_blend"):
        pick_main_blend(["a/x.blend", "a/y.blend"])
    with pytest.raises(ValueError, match="no .blend"):
        pick_main_blend(["readme.txt"])


def test_safe_extract(tmp_path):
    archive = tmp_path / "p.zip"
    archive.write_bytes(make_zip({"scene.blend": b"B", "tex/wood.png": b"P"}).getvalue())
    safe_extract(archive, tmp_path / "out")
    assert (tmp_path / "out" / "tex" / "wood.png").read_bytes() == b"P"


# --- streaming zip ---------------------------------------------------------------------
def test_iter_zip_produces_valid_archive(tmp_path):
    files = []
    for i in range(3):
        p = tmp_path / f"frame_000{i}.png"
        p.write_bytes(bytes([i]) * (700_000 + i))
        files.append((p, p.name))
    data = b"".join(iter_zip(files))
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.testzip() is None
        assert zf.read("frame_0002.png") == bytes([2]) * 700_002


# --- resumable download ------------------------------------------------------------------
def range_server(payload: bytes):
    def handler(request: httpx.Request) -> httpx.Response:
        rng = request.headers.get("range")
        if rng:
            start = int(rng.removeprefix("bytes=").rstrip("-"))
            return httpx.Response(206, content=payload[start:])
        return httpx.Response(200, content=payload)

    return httpx.Client(transport=httpx.MockTransport(handler), base_url="http://t")


def test_download_resumes_partial_file(tmp_path):
    payload = bytes(range(256)) * 4000
    dest = tmp_path / "file.bin"
    (tmp_path / "file.bin.part").write_bytes(payload[:1000])
    download(range_server(payload), "/f", dest, sha256=hashlib.sha256(payload).hexdigest())
    assert dest.read_bytes() == payload
    assert not (tmp_path / "file.bin.part").exists()


def test_download_checksum_mismatch_removes_part(tmp_path):
    dest = tmp_path / "file.bin"
    with pytest.raises(ChecksumError):
        download(range_server(b"hello"), "/f", dest, sha256="0" * 64)
    assert not dest.exists() and not (tmp_path / "file.bin.part").exists()


# --- progress parsing --------------------------------------------------------------------
def test_render_progress():
    p = RenderProgress(total_frames=2)
    p.feed("Fra:1 Mem:12.3M | Time:00:01.0 | Sample 16/32")
    assert p.fraction == pytest.approx(0.25)
    expected = Path.cwd() / "out" / "frame_0001.png"
    saved = p.feed(f"Saved: '{expected}'")
    assert saved == expected
    assert p.fraction == pytest.approx(0.5)
    p.feed("Fra:2 Mem:12M | Rendering 32 / 64 samples")
    assert p.fraction == pytest.approx(0.75)
