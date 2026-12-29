"""Verify the exact set of downloaded build artifacts on any runner."""
import hashlib
import sys
from pathlib import Path

directory = Path(sys.argv[1])
manifest = directory / "SHA256SUMS"
expected = manifest.read_text(encoding="utf-8").splitlines()
actual = []
for path in directory.iterdir():
    if path != manifest:
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        actual.append(f"{digest}  {path.name}")
if not actual or sorted(actual) != sorted(expected):
    raise SystemExit("Build files differ from SHA256SUMS")
