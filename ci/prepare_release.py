"""Collect only checksum-verified distribution and native build artifacts."""
import hashlib
import subprocess
import sys
from pathlib import Path


def prepare(source, destination):
    groups = ("distributions", "native-Windows", "native-Linux", "native-macOS")
    files = {}
    for group in groups:
        folder = source / group
        subprocess.run([sys.executable, Path(__file__).with_name("check_hashes.py"), folder], check=True)
        for path in folder.iterdir():
            if path.name == "SHA256SUMS":
                continue
            if path.name in files:
                raise ValueError(f"Duplicate release filename {path.name}")
            files[path.name] = path.read_bytes()
    destination.mkdir()
    checksums = []
    for name, data in sorted(files.items()):
        (destination / name).write_bytes(data)
        checksums.append(f"{hashlib.sha256(data).hexdigest()}  {name}")
    (destination / "SHA256SUMS").write_text("\n".join(checksums) + "\n", encoding="utf-8")


if __name__ == "__main__":
    prepare(Path(sys.argv[1]), Path(sys.argv[2]))
