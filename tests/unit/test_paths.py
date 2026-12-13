import os
import sys

import pytest

from blendstead_core.paths import long_path, replace_path

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows path rules")


@windows
def test_long_path_prefixes_drive_paths():
    assert long_path("C:\\a\\b") == "\\\\?\\C:\\a\\b"


@windows
def test_long_path_unc():
    assert long_path("\\\\srv\\share\\x") == "\\\\?\\UNC\\srv\\share\\x"


@windows
def test_long_path_is_idempotent():
    once = long_path("C:\\a")
    assert long_path(once) == once


@windows
def test_extract_past_260_characters(tmp_path):
    import zipfile

    from blendstead_core.safezip import safe_extract

    deep = "/".join(["d" * 40] * 8) + "/file.txt"  # well past 260 once under tmp_path
    archive = tmp_path / "deep.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(deep, b"ok")
    safe_extract(archive, tmp_path / "out")
    target = long_path(tmp_path / "out" / deep.replace("/", "\\"))
    with open(target, "rb") as f:
        assert f.read() == b"ok"


@pytest.mark.skipif(sys.platform == "win32", reason="non-Windows behaviour")
def test_long_path_unchanged_elsewhere():
    assert long_path("/tmp/x") == "/tmp/x"


@pytest.fixture
def locked(monkeypatch):
    """Make os.replace refuse the first ``locked["times"]`` calls, as Windows does during a scan."""
    real, state = os.replace, {"times": 0, "calls": 0}

    def replace(src, dest):
        state["calls"] += 1
        if state["calls"] <= state["times"]:
            raise PermissionError(13, "Access is denied")
        real(src, dest)

    monkeypatch.setattr("blendstead_core.paths.os.replace", replace)
    return state


def test_replace_path_waits_out_a_short_windows_lock(tmp_path, locked, monkeypatch):
    monkeypatch.setattr("blendstead_core.paths.sys.platform", "win32")
    (tmp_path / "new").mkdir()
    (tmp_path / "new" / "f").write_text("x")
    locked["times"] = 3
    replace_path(tmp_path / "new", tmp_path / "final")
    assert (tmp_path / "final" / "f").read_text() == "x" and locked["calls"] == 4


def test_replace_path_gives_up_after_the_timeout(tmp_path, locked, monkeypatch):
    monkeypatch.setattr("blendstead_core.paths.sys.platform", "win32")
    (tmp_path / "a").write_text("x")
    locked["times"] = 10**6
    with pytest.raises(PermissionError):
        replace_path(tmp_path / "a", tmp_path / "b", timeout_s=0.2)
    assert locked["calls"] > 1 and (tmp_path / "a").exists()


def test_replace_path_raises_at_once_elsewhere(tmp_path, locked, monkeypatch):
    monkeypatch.setattr("blendstead_core.paths.sys.platform", "linux")
    (tmp_path / "a").write_text("x")
    locked["times"] = 1
    with pytest.raises(PermissionError):
        replace_path(tmp_path / "a", tmp_path / "b")
    assert locked["calls"] == 1


@windows
def test_replace_path_with_a_file_really_held_open(tmp_path):
    import threading

    folder = tmp_path / "5.3.1.tmp"
    folder.mkdir()
    (folder / "blender.exe").write_bytes(b"x")
    held = open(folder / "blender.exe", "rb")
    with pytest.raises(PermissionError):
        os.replace(folder, tmp_path / "5.3.1")
    threading.Timer(0.5, held.close).start()
    replace_path(folder, tmp_path / "5.3.1")
    assert (tmp_path / "5.3.1" / "blender.exe").is_file()
