import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from blendstead_coordinator.app import create_app
from blendstead_coordinator.config import Settings

TOKEN = "test-token"


@pytest.fixture(autouse=True)
def isolate_tls_key_logging(monkeypatch):
    # Test clients must not write TLS secrets to a host-provided file or device.
    monkeypatch.delenv("SSLKEYLOGFILE", raising=False)


FAKE_BLENDER = Path(__file__).parent / "fakes" / "fake_blender.py"
PRIMARY = "https://download.blender.org/release/"
MIRROR_A = "https://mirror-a.example/blender/release/"
MIRROR_B = "https://mirror-b.example/blender/release/"

# A blender.org-style folder listing for the 4.5 series.
LISTING_45 = """<html><body><pre>
<a href="blender-4.5.8-windows-x64.zip">blender-4.5.8-windows-x64.zip</a>   21-Mar-2026 07:39   398000000
<a href="blender-4.5.9-linux-x64.tar.xz">blender-4.5.9-linux-x64.tar.xz</a>  21-Apr-2026 07:39   350000000
<a href="blender-4.5.9-macos-arm64.dmg">blender-4.5.9-macos-arm64.dmg</a>   21-Apr-2026 07:39   300000000
<a href="blender-4.5.9-windows-x64.zip">blender-4.5.9-windows-x64.zip</a>   21-Apr-2026 07:39   399051129
<a href="blender-4.5.9.sha256">blender-4.5.9.sha256</a>
</pre></body></html>"""
SHA_459 = "a" * 64
SHA_FILE_459 = f"{SHA_459}  blender-4.5.9-windows-x64.zip\n{'b' * 64}  blender-4.5.9-linux-x64.tar.xz\n"


class FakeClock:
    def __init__(self, start: float = 1_800_000_000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeWeb:
    """Serves release folders for chosen sources; everything else fails."""

    def __init__(self, sources: list[str]):
        self.pages: dict[str, str] = {}
        self.requests: list[str] = []
        for source in sources:
            self.add(source)

    def add(self, source: str, sha_file: str = SHA_FILE_459) -> None:
        self.pages[source + "Blender4.5/"] = LISTING_45
        self.pages[source + "Blender4.5/blender-4.5.9.sha256"] = sha_file

    def __call__(self, url: str) -> str:
        self.requests.append(url)
        if url not in self.pages:
            raise RuntimeError(f"404 {url}")
        return self.pages[url]


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path / "coordinator", token=TOKEN, blender_cache=False)


@pytest.fixture
def web() -> FakeWeb:
    return FakeWeb([PRIMARY])


@pytest.fixture
def app(settings, clock, web):
    # A real database file (as in production): an in-memory SQLite database is one
    # connection shared by every thread, so concurrent requests would interleave.
    return create_app(settings, clock=clock, fetch=web, blender_sources=[PRIMARY])


@pytest.fixture
def http(app) -> TestClient:
    with TestClient(app) as client:
        yield client


@pytest.fixture
def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def fake_blender_cmd() -> list[str]:
    return [sys.executable, str(FAKE_BLENDER)]


def capabilities(**overrides):
    data = {
        "os": "windows",
        "arch": "x64",
        "cpu": "Test CPU",
        "cpu_cores": 8,
        "ram_gb": 32.0,
        "free_disk_gb": 100.0,
    }
    data.update(overrides)
    return data


def fake_blend(version: bytes = b"405", body: bytes = b"") -> bytes:
    return b"BLENDER-v" + version + b"\x00" * 64 + body
