import sys

import pytest

from blendstead_core.paths import long_path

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
