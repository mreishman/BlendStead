"""Phase 6: retention and storage limits, HTTPS, service files, and the Blender add-on's
standard-library side (client, mDNS, packing, submit pipeline) against a real HTTP server."""

import importlib
import os
import plistlib
import socket
import ssl
import struct
import sys
import threading
import time
import types
import uuid
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest
import uvicorn
from sqlmodel import Session, select
from typer.testing import CliRunner

from blendstead_cli import main as cli
from blendstead_cli import service
from blendstead_coordinator.models import Job, Project, Task, Upload
from blendstead_coordinator.storage import GB
from blendstead_coordinator.tls import ensure_self_signed, fingerprint
from blendstead_core import net
from blendstead_core.client import FarmClient
from blendstead_core.schemas import ProbeResult, WorkerCapabilities
from blendstead_worker.agent import WorkerAgent
from blendstead_worker.config import WorkerConfig
from conftest import TOKEN, capabilities, fake_blend

DAY = 86400


# --------------------------------------------------------------------------- the add-on's pure-Python modules

ADDON = Path(__file__).resolve().parents[2] / "addon" / "blendstead_submitter"


@pytest.fixture(scope="module")
def addon():
    """Import farm/packing/jobs without the package __init__ (which needs bpy)."""
    pkg = types.ModuleType("bf_addon")
    pkg.__path__ = [str(ADDON)]
    sys.modules["bf_addon"] = pkg
    mods = types.SimpleNamespace(**{m: importlib.import_module(f"bf_addon.{m}") for m in ("farm", "packing", "jobs")})
    yield mods
    for name in [n for n in sys.modules if n == "bf_addon" or n.startswith("bf_addon.")]:
        del sys.modules[name]


# --------------------------------------------------------------------------- storage helpers


def add_project(session, settings, *, created_at, size=1000, status="ready"):
    sha = uuid.uuid4().hex + uuid.uuid4().hex
    folder = settings.projects_dir / sha
    folder.mkdir(parents=True)
    (folder / "original.blend").write_bytes(b"x" * size)
    project = Project(id=uuid.uuid4().hex, sha256=sha, filename=f"p{sha[:4]}.blend", kind="blend",
                      main_blend="p.blend", stored_name="original.blend", size=size, blender_series="4.5",
                      status=status, created_at=created_at)
    session.add(project)
    session.add(Task(id=uuid.uuid4().hex, kind="inspect", project_id=project.id, blender_version="4.5.9",
                     settings_json="{}", status="done", created_at=created_at))
    session.flush()
    return project


def add_job(session, settings, project, *, status="done", finished_at=None, created_at=None, keep=False, size=1000):
    t = finished_at or created_at or 0
    job = Job(id=uuid.uuid4().hex, project_id=project.id, name=f"job-{status}", status=status,
              blender_version="4.5.9", frame_start=1, frame_end=1, chunk_size=1, settings_json="{}",
              created_at=created_at or t, finished_at=finished_at if status in ("done", "failed", "cancelled") else None,
              keep=keep)
    session.add(job)
    folder = settings.results_dir / job.id / "frames"
    folder.mkdir(parents=True)
    (folder / "frame_0001.png").write_bytes(b"x" * size)
    return job


def ids(session, model):
    return {row.id for row in session.exec(select(model))}


# --------------------------------------------------------------------------- retention


def test_retention_removes_old_finished_jobs_and_unused_projects(app, http, auth, settings, clock):
    now = clock()
    with Session(app.state.engine) as s:
        p_old = add_project(s, settings, created_at=now - 40 * DAY)
        p_shared = add_project(s, settings, created_at=now - 40 * DAY)
        p_new = add_project(s, settings, created_at=now - 1 * DAY)
        old_done = add_job(s, settings, p_old, finished_at=now - 31 * DAY)
        old_kept = add_job(s, settings, p_shared, finished_at=now - 60 * DAY, keep=True)
        old_running = add_job(s, settings, p_shared, status="running", created_at=now - 50 * DAY)
        recent = add_job(s, settings, p_new, finished_at=now - 2 * DAY)
        s.commit()
        p_old_id, p_shared_id, p_new_id = p_old.id, p_shared.id, p_new.id
        old_done_id, keep_ids = old_done.id, {old_kept.id, old_running.id, recent.id}

    assert http.put("/api/storage/policy", json={"retention_days": 30}, headers=auth).status_code == 200
    dry = http.post("/api/storage/cleanup", params={"dry_run": True}, headers=auth).json()
    assert dry["dry_run"] and len(dry["jobs"]) == 1 and len(dry["projects"]) == 1
    with Session(app.state.engine) as s:
        assert old_done_id in ids(s, Job)  # a dry run removes nothing
    assert (settings.results_dir / old_done_id).is_dir()

    report = http.post("/api/storage/cleanup", headers=auth).json()
    assert report["jobs"] == [f"job-done ({old_done_id[:8]})"] and len(report["projects"]) == 1
    assert report["freed_bytes"] >= 2000
    with Session(app.state.engine) as s:
        assert ids(s, Job) == keep_ids
        assert ids(s, Project) == {p_shared_id, p_new_id}
        assert not s.exec(select(Task).where(Task.project_id == p_old_id)).first()  # its inspection went too
    assert not (settings.results_dir / old_done_id).exists()
    assert len(list(settings.projects_dir.iterdir())) == 2

    info = http.get("/api/storage", headers=auth).json()
    assert info["policy"]["retention_days"] == 30 and info["last_cleanup"]["jobs"] == report["jobs"]
    assert info["farm_bytes"] == info["usage"]["results_bytes"] + info["usage"]["projects_bytes"] + info["usage"]["uploads_bytes"]


def test_size_limit_removes_oldest_finished_first(app, http, auth, settings, clock):
    now = clock()
    mb = 1024 * 1024
    with Session(app.state.engine) as s:
        p = add_project(s, settings, created_at=now, size=10)
        oldest = add_job(s, settings, p, finished_at=now - 3 * DAY, size=2 * mb)
        middle = add_job(s, settings, p, finished_at=now - 2 * DAY, size=2 * mb)
        newest = add_job(s, settings, p, finished_at=now - 1 * DAY, size=2 * mb)
        kept = add_job(s, settings, p, finished_at=now - 9 * DAY, size=2 * mb, keep=True)
        s.commit()
        oldest_id, middle_id, keep_ids = oldest.id, middle.id, {newest.id, kept.id}

    # 8 MB of results; allow 4.5 MB: the two oldest unkept jobs go, the kept one stays.
    http.put("/api/storage/policy", json={"max_storage_gb": 4.5 * mb / GB}, headers=auth)
    report = http.post("/api/storage/cleanup", headers=auth).json()
    assert [j.split(" (")[1][:8] for j in report["jobs"]] == [oldest_id[:8], middle_id[:8]]
    assert not report["over_limit"] and report["projects"] == []  # the project is still used
    with Session(app.state.engine) as s:
        assert ids(s, Job) == keep_ids

    # A limit nothing can meet: report it instead of touching kept work.
    http.put("/api/storage/policy", json={"max_storage_gb": 0.5 * mb / GB}, headers=auth)
    report = http.post("/api/storage/cleanup", headers=auth).json()
    assert report["over_limit"] and len(report["jobs"]) == 1  # only the unkept newest one


def test_keep_action_and_policy_off_by_default(app, http, auth, settings, clock):
    with Session(app.state.engine) as s:
        p = add_project(s, settings, created_at=clock() - 400 * DAY)
        job = add_job(s, settings, p, finished_at=clock() - 400 * DAY)
        s.commit()
        job_id = job.id
    assert http.get("/api/storage", headers=auth).json()["policy"] == {
        "retention_days": None, "max_storage_gb": None, "blender_cache_gb": 30.0}
    assert http.post("/api/storage/cleanup", headers=auth).json()["jobs"] == []  # no limits, nothing removed
    assert http.post(f"/api/jobs/{job_id}/keep", headers=auth).json()["keep"] is True
    http.put("/api/storage/policy", json={"retention_days": 1}, headers=auth)
    assert http.post("/api/storage/cleanup", headers=auth).json()["jobs"] == []
    assert http.post(f"/api/jobs/{job_id}/unkeep", headers=auth).json()["keep"] is False
    assert len(http.post("/api/storage/cleanup", headers=auth).json()["jobs"]) == 1


def test_stale_uploads_and_blender_cache_trimmed(app, http, auth, settings, clock):
    with Session(app.state.engine) as s:
        s.add(Upload(id="old", filename="a.blend", size=5, chunk_size=5, created_at=clock() - 2 * DAY))
        s.add(Upload(id="new", filename="b.blend", size=5, chunk_size=5, created_at=clock() - 60))
        s.commit()
    for up in ("old", "new"):
        (settings.uploads_dir / up).mkdir(parents=True)
        (settings.uploads_dir / up / "data.part").write_bytes(b"12345")
    cache = settings.blender_cache_dir
    cache.mkdir(parents=True)
    for i, name in enumerate(["blender-4.5.8-windows-x64.zip", "blender-4.5.9-windows-x64.zip"]):
        (cache / name).write_bytes(b"b" * 1000)
        (cache / f"{name}.sha256").write_text("a" * 64)
        os.utime(cache / name, (1_000_000 + i, 1_000_000 + i))  # 4.5.8 used longest ago
    http.put("/api/storage/policy", json={"blender_cache_gb": 1500 / GB}, headers=auth)
    report = http.post("/api/storage/cleanup", headers=auth).json()
    assert report["uploads"] == 1 and report["blender_builds"] == ["blender-4.5.8-windows-x64.zip"]
    assert not (settings.uploads_dir / "old").exists() and (settings.uploads_dir / "new").exists()
    assert sorted(p.name for p in cache.iterdir()) == ["blender-4.5.9-windows-x64.zip", "blender-4.5.9-windows-x64.zip.sha256"]


def test_cli_storage_and_keep(http, auth, app, settings, clock, monkeypatch):
    monkeypatch.setitem(cli._state, "client", FarmClient("http://testserver", TOKEN, http=http))
    runner = CliRunner()
    out = runner.invoke(cli.app, ["storage", "policy", "--days", "14", "--max-gb", "100"])
    assert out.exit_code == 0, out.output
    assert "after 14 days" in out.output and "of 100 GB allowed" in out.output
    out = runner.invoke(cli.app, ["storage", "cleanup", "--dry-run"])
    assert out.exit_code == 0 and out.output.startswith("Would remove 0 jobs")


# --------------------------------------------------------------------------- HTTPS


def test_self_signed_certificate_and_pinning(tmp_path, monkeypatch):
    monkeypatch.setattr("socket.gethostname", lambda: "x" * 63)
    cert, key = ensure_self_signed(tmp_path / "tls")
    assert ensure_self_signed(tmp_path / "tls") == (cert, key)  # made once
    fp = fingerprint(cert)
    pem = cert.read_text()
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(cert, key)

    def handshake(client_ctx) -> None:
        """TLS entirely in memory: no socket, so nothing on this machine (antivirus) can intercept it."""
        c_in, c_out, s_in, s_out = (ssl.MemoryBIO() for _ in range(4))
        client = client_ctx.wrap_bio(c_in, c_out, server_hostname="whatever.example")
        server = server_ctx.wrap_bio(s_in, s_out, server_side=True)
        done = {"client": False, "server": False}
        for _ in range(20):
            for name, obj, out, peer_in in (("client", client, c_out, s_in), ("server", server, s_out, c_in)):
                if not done[name]:
                    try:
                        obj.do_handshake()
                        done[name] = True
                    except ssl.SSLWantReadError:
                        pass
                    except ssl.SSLError:
                        if name == "server":  # the client rejected us; let it raise its own error
                            done[name] = True
                        else:
                            raise
                if data := out.read():
                    peer_in.write(data)
            if all(done.values()):
                return
        raise AssertionError("handshake did not finish")

    pinned = None

    def fake_fetch(addr, timeout=None):
        return pem

    import unittest.mock as mock

    with mock.patch.object(ssl, "get_server_certificate", fake_fetch):
        pinned = net.pinned_context("farm", 8420, fp.upper())  # case and colons do not matter
        handshake(pinned)  # verifies against the pinned certificate (no hostname check)
        with pytest.raises(net.CertificateMismatch):
            net.pinned_context("farm", 8420, "00" * 32)
    with pytest.raises(ssl.SSLCertVerificationError):
        handshake(ssl.create_default_context())  # not trusted without the pin
    assert net.coordinator_verify("http://farm:8420") is True


def test_mdns_advertises_https_fingerprint(addon):
    # Parse a response like zeroconf sends: PTR + SRV + TXT + A.
    farm = addon.farm

    def name(n):
        return farm._encode_name(n)

    inst = "BlendStead on box._blendstead._tcp.local"
    txt = b"".join(bytes([len(e)]) + e for e in (b"version=0.6", b"tls=1", b"sha256=" + b"ab" * 32))
    records = [
        (name("_blendstead._tcp.local"), 12, name(inst)),
        (name(inst), 33, struct.pack("!HHH", 0, 0, 8420) + name("box.local")),
        (name(inst), 16, txt),
        (name("box.local"), 1, socket.inet_aton("192.168.1.20")),
    ]
    msg = struct.pack("!HHHHHH", 0, 0x8400, 0, 1, 0, 3) + b"".join(
        n + struct.pack("!HHIH", t, 1, 120, len(r)) + r for n, t, r in records)
    found = farm._collect([msg])
    assert len(found) == 1
    f = found[0]
    assert f.urls == ["https://192.168.1.20:8420"] and f.props["sha256"] == "ab" * 32
    assert farm.build_query(7)[12:] == name("_blendstead._tcp.local") + struct.pack("!HH", 12, 1)


def test_local_addresses(addon):
    farm = addon.farm
    assert all(farm.is_local_address(h) for h in ("192.168.1.5", "10.0.0.2", "127.0.0.1", "box.local", "box"))
    assert not farm.is_local_address("8.8.8.8")


# --------------------------------------------------------------------------- services


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_service_files(platform, tmp_path):
    s = service.Service("worker", "boot", ["/opt/bf/blendstead-worker", "--name", "gpu box"],
                        {"BLENDSTEAD_TOKEN": "t0k%en", "BLENDSTEAD_URL": "http://farm:8420"},
                        platform=platform, user="ren", home=tmp_path / "home", data_dir=tmp_path / "data")
    files = s.files()
    if platform == "win32":
        launcher, xml = files.values()
        assert 'set "BLENDSTEAD_TOKEN=t0k%%en"' in launcher and '"--name" "gpu box"' in launcher
        assert launcher.rstrip().endswith('2>&1')
        root = ElementTree.fromstring(xml.split("?>", 1)[1])
        ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
        assert root.find(".//t:BootTrigger", ns) is not None
        assert root.find(".//t:LogonType", ns).text == "S4U"
        assert root.find(".//t:ExecutionTimeLimit", ns).text == "PT0S"
        logon = service.Service("worker", "logon", ["x"], {}, platform="win32", user="ren", data_dir=tmp_path)
        assert "<LogonTrigger>" in logon.files()[tmp_path / "services" / "blendstead-worker.xml"]
    elif platform == "linux":
        env, unit = files.values()
        assert 'BLENDSTEAD_TOKEN="t0k%en"' in env
        assert 'ExecStart=/opt/bf/blendstead-worker --name "gpu box"' in unit and "Restart=always" in unit
        assert str(tmp_path / "home" / ".config" / "systemd" / "user") in str(list(files)[1])
    else:
        plist = plistlib.loads(next(iter(files.values())).encode())
        assert plist["ProgramArguments"][-1] == "gpu box" and plist["RunAtLoad"]
        assert plist["EnvironmentVariables"]["BLENDSTEAD_TOKEN"] == "t0k%en"


def test_service_env_needs_a_worker_token(monkeypatch):
    for k in [k for k in os.environ if k.startswith("BLENDSTEAD_")]:
        monkeypatch.delenv(k)
    with pytest.raises(service.ServiceError, match="token"):
        service.service_env("worker", None, {})
    monkeypatch.setenv("BLENDSTEAD_RETENTION_DAYS", "30")
    assert service.service_env("worker", "tok", {}) == {"BLENDSTEAD_RETENTION_DAYS": "30", "BLENDSTEAD_TOKEN": "tok"}
    assert "BLENDSTEAD_TOKEN" not in service.service_env("coordinator", "tok", {})


def test_cli_service_print_hides_token(monkeypatch):
    monkeypatch.setenv("BLENDSTEAD_TOKEN", "super-secret-token")
    out = CliRunner().invoke(cli.app, ["service", "install", "worker", "--print", "--", "--name", "box"])
    assert out.exit_code == 0, out.output
    assert "super-secret-token" not in out.output and "<token>" in out.output and "box" in out.output


# --------------------------------------------------------------------------- add-on packing


def test_plan_zip_relative_outside_missing_and_patterns(addon, tmp_path):
    proj = tmp_path / "proj"
    (proj / "tex").mkdir(parents=True)
    (proj / "cache").mkdir()
    blend = proj / "shot.blend"
    blend.write_bytes(b"blend")
    (proj / "tex" / "wood.png").write_bytes(b"1")
    for tile in ("1001", "1002"):
        (proj / "tex" / f"skin.{tile}.png").write_bytes(b"1")
    (proj / "cache" / "sim_0001.bphys").write_bytes(b"1")
    outside = tmp_path / "elsewhere.png"
    outside.write_bytes(b"1")
    deps = [str(proj / "tex" / "wood.png"), str(proj / "tex" / "skin.<UDIM>.png"), str(proj / "cache"),
            str(outside), str(proj / "gone.png"), "C:/Program Files/Blender/5.3/datafiles/assets/brushes/b.blend"]
    files, out, missing = addon.packing.plan_zip(str(blend), deps)
    assert sorted(files) == ["cache/sim_0001.bphys", "shot.blend", "tex/skin.1001.png", "tex/skin.1002.png",
                             "tex/wood.png"]
    assert out == [str(outside)] and missing == [str(proj / "gone.png")]

    zpath = tmp_path / "p.zip"
    addon.packing.write_zip(files, str(zpath))
    dest = tmp_path / "unzipped"
    assert sorted(addon.packing.safe_extract(str(zpath), str(dest))) == sorted(files)
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("../escape.txt", "x")
    with pytest.raises(addon.packing.PackError):
        addon.packing.safe_extract(str(bad), str(tmp_path / "x"))


# --------------------------------------------------------------------------- add-on against a real server


@pytest.fixture
def live_url(app):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    server.should_exit = True
    thread.join(10)


@pytest.fixture
def live_worker(live_url, tmp_path, fake_blender_cmd):
    class StubBlender:
        def ensure(self, version):
            return fake_blender_cmd

        def installed(self, version):
            return fake_blender_cmd

    config = WorkerConfig(coordinator_url=live_url, token=TOKEN, name="addon-worker",
                          state_dir=tmp_path / "w", blender_dir=tmp_path / "w" / "blender")
    client = FarmClient(live_url, TOKEN)
    agent = WorkerAgent(config, client, capabilities=lambda: WorkerCapabilities.model_validate(capabilities()),
                        blender=StubBlender(), claim_wait_s=0.2,
                        prober=lambda cmd, v: (ProbeResult(blender_version=v, engines=["CYCLES", "EEVEE"]), True))
    agent._sleep = lambda s: time.sleep(0.05)
    agent.register()
    thread = threading.Thread(target=agent.run_forever, daemon=True)
    thread.start()
    yield agent
    agent.stopped = True
    thread.join(10)
    client.close()


def wait_for(cond, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.05)
    raise AssertionError("timed out")


def test_addon_submit_follow_download(addon, live_url, live_worker, tmp_path, monkeypatch):
    """The add-on's background pipeline: zip, upload, wait for inspection, submit, poll, download."""
    monkeypatch.setenv("FAKE_BLENDER_FRAMES", "1-6")
    jobs, farm = addon.jobs, addon.farm
    proj = tmp_path / "addon_proj"
    (proj / "tex").mkdir(parents=True)
    (proj / "shot.blend").write_bytes(fake_blend(body=b"addon"))
    (proj / "tex" / "a.png").write_bytes(b"png")
    files, _, _ = addon.packing.plan_zip(str(proj / "shot.blend"), [str(proj / "tex" / "a.png")])
    settings = jobs.FarmSettings(live_url, TOKEN)

    # Bad token: a clear message, not a traceback.
    with pytest.raises(farm.FarmError, match="token was not accepted"):
        jobs.FarmSettings(live_url, "wrong").connect().workers()

    spec = jobs.SubmitSpec(farm=settings, scene="Scene", method="ZIP", blend_path=str(proj / "shot.blend"),
                           blender="unused", job={"name": "addon test", "chunk_size": 2, "output_format": "PNG", "worker_os": "windows"},
                           zip_files=files, main_blend="shot.blend")
    activity = jobs.start_submit(spec)
    wait_for(lambda: activity.finished)
    assert activity.error is None, activity.error
    job = activity.job
    assert job["settings"]["worker_os"] == "windows"
    assert job["name"] == "addon test" and job["frames_total"] == 6 and job["chunk_size"] == 2

    jobs.STATE.polled_at.clear()
    wait_for(lambda: (jobs.poll(settings, job["id"], every_s=0.1) or
                      jobs.STATE.jobs.get(job["id"], {}).get("status") == "done"))
    jobs.check_farm(settings)
    wait_for(lambda: jobs.STATE.farm_status.startswith("Connected: 1 of 1"))

    dest = tmp_path / "results"
    dl = jobs.start_download(settings, job["id"], str(dest))
    wait_for(lambda: dl.finished)
    assert dl.error is None, dl.error
    assert sorted(p.name for p in dest.iterdir()) == [f"frame_000{i}.png" for i in range(1, 7)]


def test_addon_reports_missing_files(addon, live_url, live_worker, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_BLENDER_MISSING", "//textures/gone.png")
    blend = tmp_path / "m.blend"
    blend.write_bytes(fake_blend(body=b"missing"))
    jobs = addon.jobs
    spec = jobs.SubmitSpec(farm=jobs.FarmSettings(live_url, TOKEN), scene="Scene", method="ZIP",
                           blend_path=str(blend), blender="unused", job={"name": "m"},
                           zip_files={"m.blend": str(blend)}, main_blend="m.blend")
    activity = jobs.start_submit(spec)
    wait_for(lambda: activity.finished)
    assert "missing on the farm" in (activity.error or "")


def test_storage_page_and_keep_button(app, http, settings, clock):
    with Session(app.state.engine) as s:
        p = add_project(s, settings, created_at=clock())
        job = add_job(s, settings, p, finished_at=clock(), keep=True)
        s.commit()
        job_id = job.id
    http.post("/login", data={"token": TOKEN, "next": "/"})
    http.put("/api/storage/policy", json={"max_storage_gb": 1e-9}, headers={"Authorization": f"Bearer {TOKEN}"})
    http.post("/api/storage/cleanup", headers={"Authorization": f"Bearer {TOKEN}"})
    page = http.get("/storage").text
    assert "Storage" in page and 'id="storage-form"' in page and "limit-mark" in page
    assert "Still over the limit" in page  # the only job is kept
    job_page = http.get(f"/jobs/{job_id}").text
    assert "Kept: cleanup leaves it alone" in job_page and "Stop keeping" in job_page
    assert "not encrypted" in http.get("/login").text


@pytest.mark.parametrize("health", [
    {"version": "0.9.0"}, {"capabilities": {"worker_os": False}},
    {"capabilities": {"worker_os": 1}}, {"capabilities": None},
])
def test_addon_rejects_unsupported_os_submission(addon, monkeypatch, health):
    farm = addon.farm.Farm("http://farm", TOKEN)
    monkeypatch.setattr(farm, "health", lambda: health)

    def no_submit(*args, **kwargs):
        pytest.fail("Unsupported restricted job must not be submitted")

    monkeypatch.setattr(farm, "request", no_submit)
    with pytest.raises(addon.farm.FarmError, match="does not advertise"):
        farm.submit({"project_id": "p", "worker_os": "linux"})


def test_addon_os_confirmation_and_legacy_default(addon, monkeypatch):
    farm = addon.farm.Farm("http://farm", TOKEN)
    calls = []
    monkeypatch.setattr(farm, "health", lambda: {"capabilities": {"worker_os": True}})

    def request(method, path, payload, **kwargs):
        calls.append(payload)
        return {"id": "job", "settings": {"worker_os": "linux"}}

    monkeypatch.setattr(farm, "request", request)
    assert farm.submit({"project_id": "p", "worker_os": "linux"})["id"] == "job"
    with pytest.raises(addon.farm.FarmError, match="job ID: job"):
        farm.submit({"project_id": "p", "worker_os": "windows"})
    assert len(calls) == 2
    monkeypatch.setattr(farm, "health", lambda: pytest.fail("Any OS needs no capability check"))
    assert farm.submit({"project_id": "p"})["id"] == "job"
