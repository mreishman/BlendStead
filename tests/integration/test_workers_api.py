import pytest

from conftest import capabilities


def register(http, auth, **body):
    payload = {
        "name": "box-1",
        "hostname": "box-1.local",
        "agent_version": "0.1.0",
        "capabilities": capabilities(),
    }
    payload.update(body)
    resp = http.post("/api/workers/register", json=payload, headers=auth)
    assert resp.status_code == 200, resp.text
    return resp.json()["worker_id"]


def test_health_needs_no_token(http):
    assert http.get("/api/health").json()["status"] == "ok"


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic test-token"}],
)
def test_rejects_missing_or_bad_token(http, headers):
    resp = http.get("/api/workers", headers=headers)
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"


def test_register_then_listed_online(http, auth):
    wid = register(http, auth)
    workers = http.get("/api/workers", headers=auth).json()
    assert [w["id"] for w in workers] == [wid]
    assert workers[0]["status"] == "online"
    assert workers[0]["capabilities"]["cpu_cores"] == 8


def test_reregister_keeps_id_and_flags(http, auth):
    wid = register(http, auth)
    http.patch(f"/api/workers/{wid}", json={"draining": True}, headers=auth)
    again = register(http, auth, worker_id=wid, name="renamed")
    assert again == wid
    w = http.get(f"/api/workers/{wid}", headers=auth).json()
    assert w["name"] == "renamed"
    assert w["draining"] is True
    assert len(http.get("/api/workers", headers=auth).json()) == 1


def test_register_with_unknown_id_creates_it(http, auth):
    assert register(http, auth, worker_id="my-box") == "my-box"


def test_invalid_worker_id_rejected(http, auth):
    resp = http.post(
        "/api/workers/register",
        json={
            "worker_id": "../etc",
            "name": "x",
            "hostname": "x",
            "agent_version": "0",
            "capabilities": capabilities(),
        },
        headers=auth,
    )
    assert resp.status_code == 422


def test_goes_offline_without_heartbeat_and_back(http, auth, clock):
    wid = register(http, auth)
    clock.advance(31)
    assert http.get(f"/api/workers/{wid}", headers=auth).json()["status"] == "offline"
    resp = http.post(f"/api/workers/{wid}/heartbeat", json={}, headers=auth)
    assert resp.status_code == 200
    assert http.get(f"/api/workers/{wid}", headers=auth).json()["status"] == "online"


def test_heartbeat_updates_busy_and_capabilities(http, auth):
    wid = register(http, auth)
    http.post(
        f"/api/workers/{wid}/heartbeat",
        json={"status": "busy", "progress": 0.5, "free_disk_gb": 42, "blender_versions": ["4.5.3"]},
        headers=auth,
    )
    w = http.get(f"/api/workers/{wid}", headers=auth).json()
    assert w["status"] == "busy"
    assert w["capabilities"]["free_disk_gb"] == 42
    assert w["capabilities"]["blender_versions"] == ["4.5.3"]


def test_heartbeat_unknown_worker_404(http, auth):
    assert http.post("/api/workers/nobody/heartbeat", json={}, headers=auth).status_code == 404


def test_commands_delivered_once(http, auth):
    wid = register(http, auth)
    for _ in range(2):  # queuing twice does not duplicate
        r = http.post(f"/api/workers/{wid}/commands", json={"command": "shutdown"}, headers=auth)
        assert r.status_code == 204
    first = http.post(f"/api/workers/{wid}/heartbeat", json={}, headers=auth).json()
    assert first["commands"] == ["shutdown"]
    second = http.post(f"/api/workers/{wid}/heartbeat", json={}, headers=auth).json()
    assert second["commands"] == []


def test_drain_sent_every_heartbeat_while_draining(http, auth):
    wid = register(http, auth)
    http.patch(f"/api/workers/{wid}", json={"draining": True}, headers=auth)
    for _ in range(2):
        hb = http.post(f"/api/workers/{wid}/heartbeat", json={}, headers=auth).json()
        assert hb["commands"] == ["drain"]
    assert http.get(f"/api/workers/{wid}", headers=auth).json()["status"] == "draining"


def test_disable_worker(http, auth):
    wid = register(http, auth)
    w = http.patch(f"/api/workers/{wid}", json={"enabled": False}, headers=auth).json()
    assert w["status"] == "disabled"
