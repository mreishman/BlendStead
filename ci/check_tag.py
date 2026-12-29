"""Fail a release tag if its version differs from any shipped package."""
import re
import sys
import tomllib
from pathlib import Path


def verify(tag):
    if not re.fullmatch(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", tag):
        raise SystemExit(f"Invalid release tag {tag!r}")
    versions = {}
    for name in ("cli", "coordinator", "core", "mcp", "worker"):
        path = Path("packages", name, "pyproject.toml")
        versions[name] = tomllib.loads(path.read_text(encoding="utf-8"))["project"]["version"]
    manifest = Path("addon/blendstead_submitter/blender_manifest.toml")
    versions["extension"] = tomllib.loads(manifest.read_text(encoding="utf-8"))["version"]
    mismatch = [f"{key}={value}" for key, value in versions.items() if value != tag[1:]]
    if mismatch:
        raise SystemExit(f"{tag} does not match " + ", ".join(mismatch))


if __name__ == "__main__":
    verify(sys.argv[1])
