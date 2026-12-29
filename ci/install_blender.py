"""Get a verified Linux Blender build from the farm's configured mirror list."""
import hashlib
import os
import subprocess
import tarfile
from pathlib import Path

from blendstead_core.net import DEFAULT_BLENDER_SOURCES

version = "5.0.1"
target = Path(os.environ["RUNNER_TEMP"])
folder = f"blender-{version}-linux-x64"
archive = target / f"{folder}.tar.xz"
checksum = target / f"blender-{version}.sha256"


def download(path):
    for source in DEFAULT_BLENDER_SOURCES:
        url = f"{source}Blender{version.rsplit('.', 1)[0]}/{path.name}"
        print(f"Fetching {url}", flush=True)
        if subprocess.run(["curl", "-fsSL", "--max-time", "240", "-o", path, url]).returncode == 0:
            return
    raise SystemExit(f"No mirror supplied {path.name}")


download(checksum)
expected = next(line.split()[0] for line in checksum.read_text().splitlines()
                if line.split() and line.split()[-1].lstrip("*") == archive.name)
download(archive)
with archive.open("rb") as stream:
    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
        raise SystemExit("Blender checksum mismatch")
with tarfile.open(archive) as tar:
    tar.extractall(target, filter="data")
with open(os.environ["GITHUB_PATH"], "a") as paths:
    print(target / folder, file=paths)
