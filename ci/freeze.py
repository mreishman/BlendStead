"""Freeze the tested wheels together so all four tools share one runtime."""
import os
import platform
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path


def freeze():
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir",
        "--distpath", "build/frozen", "--workpath", "build/work", "--specpath", "build",
        "--name", "blendstead", "--collect-data", "blendstead_coordinator",
        "--collect-all", "uvicorn", "--collect-all", "zeroconf",
        "--copy-metadata", "mcp", "--copy-metadata", "mcp-types",
        "--hidden-import", "sqlalchemy.dialects.sqlite",
        str(Path("ci/launcher.py").resolve()),
    ], check=True)
    bundle = Path("build/frozen/blendstead")
    shutil.copy2("LICENSE", bundle)
    scripts = Path(__import__("blendstead_worker").__file__).parent / "scripts"
    shutil.copytree(scripts, bundle / "_internal/blendstead_worker/scripts",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"), dirs_exist_ok=True)
    suffix = ".exe" if os.name == "nt" else ""
    for role in ("worker", "coordinator", "mcp"):
        shutil.copy2(bundle / f"blendstead{suffix}", bundle / f"blendstead-{role}{suffix}")
    return bundle


def archive(bundle):
    out = Path("artifacts")
    out.mkdir(exist_ok=True)
    name = f"blendstead-{os.environ['VERSION']}-{platform.system().lower()}-{platform.machine().lower()}"
    if os.name == "nt":
        shutil.make_archive(str(out / name), "zip", bundle.parent, bundle.name)
    else:
        with tarfile.open(out / f"{name}.tar.gz", "w:gz") as tar:
            tar.add(bundle, arcname=bundle.name)


if __name__ == "__main__":
    archive(freeze())
