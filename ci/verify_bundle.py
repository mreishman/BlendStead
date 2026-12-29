"""Test a portable archive or installer output outside the source tree."""
import os
import shutil
import sys
import tempfile
from contextlib import chdir
from pathlib import Path

from smoke import smoke


def verify(folder):
    for resource in ("blendstead_worker/scripts/task_setup.py", "blendstead_worker/scripts/bf_common.py",
                     "blendstead_coordinator/web/templates/_job.html", "blendstead_coordinator/web/static/app.js"):
        path = folder / "_internal" / resource
        if not path.is_file():
            raise FileNotFoundError(path)
    with tempfile.TemporaryDirectory() as temp, chdir(temp):
        smoke(folder, Path(temp))


if __name__ == "__main__":
    os.environ.pop("SSLKEYLOGFILE", None)
    target = Path(sys.argv[1]).resolve()
    if target.is_dir():
        verify(target)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            shutil.unpack_archive(target, tmp)
            verify(Path(tmp) / "blendstead")
