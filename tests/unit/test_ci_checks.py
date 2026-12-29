"""Exercise release checks with disposable packages."""
import hashlib
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from blendstead_core import __version__

CI = Path(__file__).resolve().parents[2] / "ci"


def run_check(script, arg, cwd):
    return subprocess.run([sys.executable, CI / script, arg], cwd=cwd, capture_output=True, text=True)


def test_workspace_release_versions():
    root = CI.parent
    workspace = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert workspace["project"]["version"] == __version__
    result = run_check("check_tag.py", f"v{__version__}", root)
    assert result.returncode == 0, result.stderr
    for name in ("cli", "coordinator", "mcp", "worker"):
        path = root / "packages" / name / "pyproject.toml"
        package = tomllib.loads(path.read_text(encoding="utf-8"))
        assert f"blendstead-core=={__version__}" in package["project"]["dependencies"]


def test_tag_requires_matching_package_and_extension_versions(tmp_path):
    for name in ("cli", "coordinator", "core", "mcp", "worker"):
        path = tmp_path / "packages" / name / "pyproject.toml"
        path.parent.mkdir(parents=True)
        path.write_text('[project]\nversion = "1.2.3"')
    manifest = tmp_path / "addon/blendstead_submitter/blender_manifest.toml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('version = "1.2.3"')
    assert run_check("check_tag.py", "v1.2.3", tmp_path).returncode == 0
    assert "Invalid release tag" in run_check("check_tag.py", "v1.02.3", tmp_path).stderr
    manifest.write_text('version = "1.2.4"')
    assert "extension=1.2.4" in run_check("check_tag.py", "v1.2.3", tmp_path).stderr


@pytest.mark.parametrize("change", ["missing", "changed", "extra"])
def test_checksum_manifest_requires_exact_contents(tmp_path, change):
    archive = tmp_path / "package.zip"
    archive.write_bytes(b"original")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (tmp_path / "SHA256SUMS").write_text(f"{digest}  package.zip\n")
    assert run_check("check_hashes.py", tmp_path, tmp_path).returncode == 0
    if change == "missing":
        archive.unlink()
    elif change == "changed":
        archive.write_bytes(b"changed")
    else:
        (tmp_path / "extra").touch()
    assert "differ from SHA256SUMS" in run_check("check_hashes.py", tmp_path, tmp_path).stderr
