import pytest
from fastapi.testclient import TestClient

from blendfarm_coordinator.app import create_app
from blendfarm_coordinator.config import Settings

TOKEN = "test-token"


class FakeClock:
    def __init__(self, start: float = 1_800_000_000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path, token=TOKEN)


@pytest.fixture
def http(settings, clock) -> TestClient:
    app = create_app(settings, db_path=":memory:", clock=clock)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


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
