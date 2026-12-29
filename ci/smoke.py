"""Smoke-test the installed entry points without using a real farm."""
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import psutil


@contextmanager
def running(command, *args):
    process = subprocess.Popen([command, *args])
    try:
        yield process
    finally:
        # Windows entry-point launchers spawn a separate Python interpreter.
        if process.poll() is None:
            children = psutil.Process(process.pid).children(recursive=True)
            for child in reversed(children):
                if child.is_running():
                    child.terminate()
            process.terminate()
            _, alive = psutil.wait_procs(children, timeout=10)
            for child in alive:
                child.kill()
            psutil.wait_procs(alive, timeout=5)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def smoke(bin_dir, root):
    def exe(name):
        return bin_dir / (name + (".exe" if os.name == "nt" else ""))

    for name in ("blendstead", "blendstead-worker", "blendstead-coordinator", "blendstead-mcp"):
        subprocess.run([exe(name), "--help"], check=True, timeout=60, stdout=subprocess.DEVNULL)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    token = os.environ["BLENDSTEAD_TOKEN"] = secrets.token_hex(32)
    request = urllib.request.Request(url + "/api/workers", headers={"Authorization": f"Bearer {token}"})

    def wait_for(predicate, process):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"Early exit from {process.args[0]}")
            try:
                with urllib.request.urlopen(request, timeout=3) as response:
                    if predicate(json.load(response)):
                        return
            except OSError:
                pass
            time.sleep(.5)
        raise TimeoutError(f"Startup timed out for {process.args[0]}")

    with running(exe("blendstead-coordinator"), "--host", "127.0.0.1", "--port", str(port),
                 "--no-mdns", "--data-dir", root / "server") as server:
        wait_for(lambda workers: workers == [], server)
        with running(exe("blendstead-worker"), "--name", "ci-worker", "--coordinator", url,
                     "--state-dir", root / "worker", "--blender-dir", root / "blender") as worker:
            wait_for(lambda workers: any(w["name"] == "ci-worker" for w in workers), worker)
            print("Worker registered with isolated coordinator")


if __name__ == "__main__":
    os.environ.pop("SSLKEYLOGFILE", None)
    with tempfile.TemporaryDirectory() as temp:
        smoke(Path(sys.argv[1]).resolve(), Path(temp))
