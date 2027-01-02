"""Notifications and webhooks, video encoding, the CLI and the MCP server."""

import asyncio
import hashlib
import hmac
import json
import threading
import time
import zipfile

import httpx
import pytest
from typer.testing import CliRunner

from blendstead_cli import main as cli
from blendstead_coordinator.app import create_app
from blendstead_coordinator.models import Webhook
from blendstead_coordinator.notify import Notice, Notifier, build_request
from blendstead_core.client import FarmAPIError, FarmClient
from blendstead_core.schemas import JobCreate, JobStatus, ProbeResult, WorkerCapabilities
from blendstead_mcp.server import create_server
from blendstead_worker.agent import WorkerAgent
from blendstead_worker.config import WorkerConfig
from conftest import PRIMARY, TOKEN, capabilities, fake_blend


# --------------------------------------------------------------------------- fixtures
class Inbox:
    """Fake webhook receivers: records requests, can fail the first N."""

    def __init__(self, fail_first: int = 0):
        self.requests: list[httpx.Request] = []
        self.fail_first = fail_first

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if len(self.requests) <= self.fail_first:
            return httpx.Response(503)
        return httpx.Response(200)

    def factory(self):
        return lambda: httpx.AsyncClient(transport=httpx.MockTransport(self))

    def bodies(self):
        return [r.content for r in self.requests]


@pytest.fixture
def inbox():
    return Inbox()


@pytest.fixture
def app(settings, clock, web, inbox):
    settings.public_url = "http://farm.test:8420"
    return create_app(settings, clock=clock, fetch=web, blender_sources=[PRIMARY], notify_http=inbox.factory())


@pytest.fixture
def client(http):
    return FarmClient("http://testserver", TOKEN, http=http)


@pytest.fixture
def make_agent(http, tmp_path, fake_blender_cmd):
    class StubBlender:
        def ensure(self, version):
            return fake_blender_cmd

        def installed(self, version):
            return fake_blender_cmd

    def make(name="box-1", **caps):
        config = WorkerConfig(coordinator_url="http://testserver", token=TOKEN, name=name,
                              state_dir=tmp_path / name, blender_dir=tmp_path / name / "blender")
        agent = WorkerAgent(
            config, FarmClient("http://testserver", TOKEN, http=http),
            capabilities=lambda: WorkerCapabilities.model_validate(capabilities(**caps)),
            blender=StubBlender(), claim_wait_s=0,
            prober=lambda cmd, v: (ProbeResult(blender_version=v, engines=["CYCLES", "EEVEE", "WORKBENCH"]), True),
        )
        agent.register()
        return agent

    return make


def run_all(client, agent):
    while (a := client.claim(agent.worker_id, wait_s=0)) is not None:
        agent.run_task(a)


def ready_project(client, make_agent, tmp_path, monkeypatch, frames="1-4", res="64x36"):
    monkeypatch.setenv("FAKE_BLENDER_FRAMES", frames)
    monkeypatch.setenv("FAKE_BLENDER_RES", res)
    path = tmp_path / "shot.blend"
    path.write_bytes(fake_blend())
    project = client.upload_file(path)
    run_all(client, make_agent("inspector"))
    return client.get_project(project.id)


def eventually(check, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.05)
    return check()


# --------------------------------------------------------------------------- webhook formats
def hook(kind, secret=None):
    return Webhook(id="h", name="n", url="https://example.test/hook", kind=kind, secret=secret, created_at=0)


def notice():
    return Notice("job.done", "Shot finished", "24 frames rendered", "http://farm.test:8420/jobs/abc")


def test_json_webhook_is_signed():
    headers, body = build_request(hook("json", secret="s3cret"), notice())
    expected = hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert headers["X-BlendStead-Signature"] == f"sha256={expected}"
    data = json.loads(body)
    assert (data["event"], data["title"], data["url"]) == ("job.done", "Shot finished", "http://farm.test:8420/jobs/abc")


def test_ntfy_discord_slack_formats():
    headers, body = build_request(hook("ntfy"), notice())
    assert headers["Title"] == "Shot finished" and headers["Tags"] == "white_check_mark"
    assert headers["Click"].endswith("/jobs/abc") and body == b"24 frames rendered"
    _, body = build_request(hook("discord"), notice())
    assert "**Shot finished**" in json.loads(body)["content"]
    _, body = build_request(hook("slack"), notice())
    assert "<http://farm.test:8420/jobs/abc|Open in BlendStead>" in json.loads(body)["text"]


def test_delivery_retries_server_errors(app):
    flaky = Inbox(fail_first=2)
    notifier = Notifier(app, http_factory=flaky.factory(), retry_delays=(0, 0, 0))
    result = asyncio.run(notifier.deliver(notice(), hooks=[hook("json")]))
    assert result == {"h": "200"} and len(flaky.requests) == 3


# --------------------------------------------------------------------------- webhook API + end to end
def test_webhook_api_and_test_send(client, inbox):
    created = client._request("POST", "/api/webhooks", json={
        "name": "phone", "url": "https://ntfy.example/farm", "kind": "ntfy", "events": ["job.done"]})
    assert created["events"] == ["job.done"] and not created["has_secret"]
    with pytest.raises(FarmAPIError, match="unknown events"):
        client._request("POST", "/api/webhooks", json={"name": "x", "url": "https://a.test", "events": ["job.exploded"]})
    tested = client._request("POST", f"/api/webhooks/{created['id']}/test")
    assert tested["last_status"] == "200"
    assert inbox.requests[-1].headers["Title"] == "BlendStead test notification"
    client._request("PATCH", f"/api/webhooks/{created['id']}", json={"enabled": False})
    assert client._request("GET", "/api/webhooks")[0]["enabled"] is False
    client._request("DELETE", f"/api/webhooks/{created['id']}")
    assert client._request("GET", "/api/webhooks") == []


def test_job_done_reaches_subscribed_webhooks(app, client, make_agent, tmp_path, monkeypatch, inbox):
    client._request("POST", "/api/webhooks", json={
        "name": "ci", "url": "https://hooks.example/blendstead", "kind": "json", "secret": "k",
        "events": ["job.done", "job.failed"]})
    project = ready_project(client, make_agent, tmp_path, monkeypatch)
    job = client.submit_job(JobCreate(project_id=project.id, chunk_size=2))
    run_all(client, make_agent())
    assert client.get_job(job.id).status is JobStatus.DONE

    events = eventually(lambda: [json.loads(b) for b in inbox.bodies() if json.loads(b)["event"] == "job.done"])
    assert len(events) == 1
    assert events[0]["job"]["id"] == job.id and events[0]["url"] == f"http://farm.test:8420/jobs/{job.id}"
    assert "4 frames rendered" in events[0]["message"]
    req = next(r for r in inbox.requests if b'"job.done"' in r.content)
    assert req.headers["X-BlendStead-Signature"] == "sha256=" + hmac.new(b"k", req.content, hashlib.sha256).hexdigest()
    assert not any(json.loads(b)["event"] == "job.started" for b in inbox.bodies())  # not subscribed
    assert any(n.event == "job.started" for n in app.state.notifier.sent)  # but announced


def test_worker_offline_and_back(app, client, make_agent, clock):
    agent = make_agent("flaky-box")
    notifier = Notifier(app)  # separate from the app's own background notifier
    notifier.prime()
    clock.advance(31)
    assert [n.event for n in notifier.check_workers()] == ["worker.offline"]
    agent.heartbeat()
    assert [n.event for n in notifier.check_workers()] == ["worker.online"]
    assert notifier.check_workers() == []


# --------------------------------------------------------------------------- video
@pytest.mark.parametrize("worker_os", ["any", "windows"])
def test_video_after_all_frames(client, make_agent, tmp_path, monkeypatch, worker_os):
    project = ready_project(client, make_agent, tmp_path, monkeypatch, frames="1-5")
    job = client.submit_job(JobCreate(project_id=project.id, chunk_size=2, make_video=True, worker_os=worker_os))
    kinds = [t.kind.value for t in client.list_tasks(job.id)]
    assert kinds.count("encode") == 1 and kinds.count("render") == 3
    agent = make_agent()
    first = client.claim(agent.worker_id, wait_s=0)
    assert first.task.kind.value == "render"
    agent.run_task(first)
    wrong = make_agent("wrong-os", os="linux") if worker_os != "any" else None
    while (task := client.claim(agent.worker_id, wait_s=0)) is not None:
        if wrong:
            assert client.claim(wrong.worker_id, wait_s=0) is None
        assert task.settings.worker_os == worker_os
        agent.run_task(task)
    job = client.get_job(job.id)
    assert job.status is JobStatus.DONE and job.video_output_id
    video = tmp_path / "v.mp4"
    client.download_output(job.id, job.video_output_id, video)
    assert b"fake video of 5 frames" in video.read_bytes()
    with zipfile.ZipFile(client.download_job_zip(job.id, tmp_path / "f.zip")) as zf:
        assert all(n.endswith(".png") for n in zf.namelist()) and len(zf.namelist()) == 5


@pytest.mark.parametrize("body", [{"make_video": True, "output_format": "OPEN_EXR"},
                                  {"make_video": True, "tiles": "2x2"},
                                  {"make_video": True, "frame_start": 3, "frame_end": 3}])
def test_video_rules(client, make_agent, tmp_path, monkeypatch, body):
    project = ready_project(client, make_agent, tmp_path, monkeypatch)
    with pytest.raises(FarmAPIError) as exc:
        client.submit_job(JobCreate(project_id=project.id, **body))
    assert exc.value.status_code == 422


# --------------------------------------------------------------------------- CLI
@pytest.fixture
def cli_run(client):
    runner = CliRunner()

    def run(*args):
        cli._state.clear()
        cli._state["client"] = client
        return runner.invoke(cli.app, ["--token", "unused", *args])

    yield run
    cli._state.clear()


def test_cli_submit_wait_download(cli_run, http, make_agent, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_BLENDER_FRAMES", "1-3")
    blend = tmp_path / "cli.blend"
    blend.write_bytes(fake_blend(body=b"cli"))
    agent = make_agent("cli-worker")
    agent.claim_wait_s = 0.2
    agent._sleep = lambda s: time.sleep(0.05)
    worker = threading.Thread(target=agent.run_forever, daemon=True)
    worker.start()
    try:
        out = tmp_path / "frames.zip"
        result = cli_run("submit", str(blend), "--chunk", "2", "--worker-os", "windows", "--download", str(out))
        assert result.exit_code == 0, result.output
        assert "Started" in result.output and f"Saved {out}" in result.output
        with zipfile.ZipFile(out) as zf:
            assert len(zf.namelist()) == 3
    finally:
        agent.stopped = True
        worker.join(timeout=10)
    jobs = cli_run("jobs")
    assert "done" in jobs.output and "3/3 frames" in jobs.output
    job_prefix = jobs.output.split()[0]
    assert FarmClient("http://testserver", TOKEN, http=http).list_jobs()[0].settings.worker_os == "windows"
    status = cli_run("status", job_prefix)
    assert status.exit_code == 0 and "frames 1-2" in status.output
    assert "cli-worker" in cli_run("workers").output


def test_cli_webhooks(cli_run):
    added = cli_run("webhooks", "add", "phone", "https://ntfy.example/x", "--kind", "ntfy", "--events", "job.done")
    assert added.exit_code == 0, added.output
    listed = cli_run("webhooks", "list")
    assert "phone" in listed.output and "job.done" in listed.output
    hook_id = listed.output.split()[0]
    assert "200" in cli_run("webhooks", "test", hook_id).output
    assert cli_run("webhooks", "remove", hook_id).exit_code == 0


# --------------------------------------------------------------------------- MCP
@pytest.fixture
def background_worker(make_agent):
    agent = make_agent("mcp-worker")
    agent.claim_wait_s = 0.2
    agent._sleep = lambda s: time.sleep(0.05)
    thread = threading.Thread(target=agent.run_forever, daemon=True)
    thread.start()
    yield agent
    agent.stopped = True
    thread.join(timeout=10)


def tool_json(result):
    assert not result.is_error, result.content
    return result.structured_content if result.structured_content is not None else json.loads(result.content[0].text)


def test_mcp_agent_renders_previews_and_downloads(client, background_worker, tmp_path, monkeypatch):
    """What an AI agent does: render a still in tiles, wait, look at it, download it."""
    from mcp import Client

    monkeypatch.setenv("FAKE_BLENDER_RES", "96x54")
    blend = tmp_path / "agent.blend"
    blend.write_bytes(fake_blend(body=b"agent"))
    server = create_server(lambda: client)

    async def session():
        async with Client(server) as mcp:
            started = tool_json(await mcp.call_tool("render_file", {"path": str(blend), "tiles": "2x2", "worker_os": "windows"}))
            job_id = started["job"]["job_id"]
            assert started["job"]["worker_os"] == "windows"
            assert started["project"]["status"] == "ready" and started["job"]["mode"] == "tiled still"
            waited = tool_json(await mcp.call_tool("wait_for_job", {"job_id": job_id[:8], "timeout_s": 60}))
            assert waited["finished"] and waited["status"] == "done" and waited["stitched"]
            preview = await mcp.call_tool("get_preview", {"job_id": job_id})
            kinds = [c.type for c in preview.content]
            assert kinds == ["text", "image"] and preview.content[1].mime_type == "image/jpeg"
            saved = tool_json(await mcp.call_tool("download_results", {
                "job_id": job_id, "dest_dir": str(tmp_path / "results"), "what": "final"}))
            info = tool_json(await mcp.call_tool("get_job", {"job_id": job_id}))
            workers = await mcp.call_tool("list_workers", {})
            prompt = await mcp.get_prompt("diagnose_failed_job", {"job_id": job_id})
            return saved, info, workers, prompt

    saved, info, workers, prompt = asyncio.run(session())
    assert [p.rsplit("\\", 1)[-1].rsplit("/", 1)[-1] for p in saved["files"]] == ["frame_0001.png"]
    assert info["tasks"] == {"done": 5}
    assert "mcp-worker" in workers.content[0].text or "mcp-worker" in json.dumps(workers.structured_content)
    assert "BlendStead render job" in prompt.messages[0].content.text


def test_mcp_reports_failures_with_log_tail(client, make_agent, tmp_path, monkeypatch):
    from mcp import Client

    project = ready_project(client, make_agent, tmp_path, monkeypatch)
    job = client.submit_job(JobCreate(project_id=project.id, frame_start=1, frame_end=2, chunk_size=2, max_attempts=1))
    monkeypatch.setenv("FAKE_BLENDER_FAIL_FRAME", "2")
    run_all(client, make_agent())

    async def session():
        async with Client(create_server(lambda: client)) as mcp:
            return tool_json(await mcp.call_tool("get_job", {"job_id": job.id}))

    info = asyncio.run(session())
    assert info["status"] == "failed"
    problem = info["problems"][0]
    assert "exited with code 1" in problem["error"] and "simulated crash" in problem["log_tail"]


def test_mcp_has_no_delete_tool():
    from mcp import Client

    async def names():
        async with Client(create_server(lambda: None)) as mcp:
            return {t.name for t in (await mcp.list_tools()).tools}

    tools = asyncio.run(names())
    assert "render_file" in tools and not any("delete" in t for t in tools)


def test_mcp_zips_project_folders(client, background_worker, tmp_path):
    from mcp import Client

    folder = tmp_path / "proj"
    (folder / "textures").mkdir(parents=True)
    (folder / "shot.blend").write_bytes(fake_blend(body=b"folder"))
    (folder / "shot.blend1").write_bytes(b"backup")
    (folder / "textures" / "wood.png").write_bytes(b"png")

    async def session():
        async with Client(create_server(lambda: client)) as mcp:
            return tool_json(await mcp.call_tool("upload_project", {"path": str(folder)}))

    project = asyncio.run(session())
    assert project["status"] == "ready" and project["file"] == "proj.zip"



def test_mcp_submit_job_os_contract(client, make_agent, tmp_path, monkeypatch):
    from mcp import Client

    project = ready_project(client, make_agent, tmp_path, monkeypatch)

    async def session():
        async with Client(create_server(lambda: client)) as mcp:
            result = tool_json(await mcp.call_tool("submit_job", {
                "project_id": project.id, "worker_os": "linux"}))
            assert result["worker_os"] == "linux"
            assert client.get_job(result["job_id"]).settings.worker_os == "linux"
            monkeypatch.setattr(client, "health", lambda: {"version": "0.9.0"})
            refused = await mcp.call_tool("submit_job", {
                "project_id": project.id, "worker_os": "windows"})
            assert refused.is_error
            assert "does not advertise worker_os support" in str(refused.content)

    asyncio.run(session())
    assert len(client.list_jobs()) == 1
