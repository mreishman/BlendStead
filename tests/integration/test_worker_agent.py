"""Run the real worker agent against the real coordinator app (in memory)."""

import httpx
import pytest

from blendstead_core.client import FarmClient
from blendstead_core.schemas import WorkerCapabilities, WorkerCommand, WorkerUpdate
from blendstead_worker.agent import AuthError, WorkerAgent
from blendstead_worker.config import WorkerConfig
from conftest import TOKEN, capabilities


@pytest.fixture
def config(tmp_path):
    return WorkerConfig(
        coordinator_url="http://testserver",
        token=TOKEN,
        name="agent-box",
        state_dir=tmp_path / "worker",
        blender_dir=tmp_path / "blender",
    )


def make_agent(config, http, token=TOKEN, sleep=lambda s: None):
    client = FarmClient("http://testserver", token, http=http)
    caps = lambda: WorkerCapabilities.model_validate(capabilities())  # noqa: E731
    return WorkerAgent(config, client, capabilities=caps, sleep=sleep)


def test_agent_registers_and_persists_id(config, http):
    agent = make_agent(config, http)
    wid = agent.register()
    assert config.load_worker_id() == wid
    # A restarted agent reuses the saved id.
    assert make_agent(config, http).register() == wid
    workers = FarmClient("http://testserver", TOKEN, http=http).list_workers()
    assert [(w.id, w.name, w.status.value) for w in workers] == [(wid, "agent-box", "online")]


def test_agent_reports_installed_blender_versions(config, http):
    (config.blender_dir / "4.5.3").mkdir(parents=True)
    (config.blender_dir / "4.5.3" / ".blendstead-ok").write_text("blender.exe")
    (config.blender_dir / "5.0.1.tmp").mkdir()
    (config.blender_dir / "5.1.0").mkdir()  # no marker: unfinished install
    agent = make_agent(config, http)
    agent.register()
    agent.heartbeat()
    info = FarmClient("http://testserver", TOKEN, http=http).get_worker(agent.worker_id)
    assert info.capabilities.blender_versions == ["4.5.3"]


def test_run_forever_stops_on_shutdown_command(config, http):
    import threading

    agent = make_agent(config, http, sleep=lambda s: __import__("time").sleep(0.01))
    agent.claim_wait_s = 0
    agent.register()
    FarmClient("http://testserver", TOKEN, http=http).send_command(
        agent.worker_id, WorkerCommand.SHUTDOWN
    )
    runner = threading.Thread(target=agent.run_forever)
    runner.start()
    runner.join(timeout=10)
    assert not runner.is_alive()
    assert agent.stopped


def test_drain_command_sets_flag(config, http):
    agent = make_agent(config, http)
    agent.register()
    FarmClient("http://testserver", TOKEN, http=http).send_command(
        agent.worker_id, WorkerCommand.DRAIN
    )
    for _ in range(2):  # it lasts until someone undoes it
        assert agent.heartbeat() == [WorkerCommand.DRAIN]
        assert agent.draining


def test_claims_again_after_drain_is_undone(config, http):
    farm = FarmClient("http://testserver", TOKEN, http=http)
    agent = make_agent(config, http)
    agent.claim_wait_s = 0
    agent.register()
    farm.update_worker(agent.worker_id, WorkerUpdate(draining=True))
    agent.heartbeat()
    assert agent.draining
    farm.update_worker(agent.worker_id, WorkerUpdate(draining=False))

    claims = []

    def claim(worker_id, wait_s):
        claims.append(worker_id)
        agent.stopped = True

    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        __import__("time").sleep(0.01)
        if len(sleeps) > 300:
            agent.stopped = True  # give up: it never claimed

    agent.client.claim, agent._sleep = claim, sleep
    agent.run_forever()
    assert claims == [agent.worker_id]


def test_reregisters_when_coordinator_forgets(config, http):
    config.save_worker_id("stale-id")
    agent = make_agent(config, http)
    # Heartbeat with an id the coordinator never saw → 404 → register again.
    assert agent.heartbeat() == []
    assert agent.worker_id == "stale-id"
    assert FarmClient("http://testserver", TOKEN, http=http).get_worker("stale-id")


def test_bad_token_raises_auth_error(config, http):
    agent = make_agent(config, http, token="wrong")
    with pytest.raises(AuthError):
        agent.run_forever()


def test_backoff_while_coordinator_unreachable(config):
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        raise httpx.ConnectError("refused", request=request)

    http = httpx.Client(base_url="http://testserver", transport=httpx.MockTransport(handler))
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 7:
            agent.stopped = True

    agent = make_agent(config, http, sleep=sleep)
    agent.run_forever()
    assert sleeps == [1, 2, 4, 8, 16, 30, 30]
