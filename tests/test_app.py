import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bridge.agent import FakeAgent
from bridge.app import create_app
from bridge.config import Config

TOKEN = "test-token-0123456789abcdefghij"


@pytest.fixture
def worktree(tmp_path: Path) -> Path:
    run = lambda *a: subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)
    run("init", "-q", "-b", "car/demo")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "Test")
    (tmp_path / "KeyMapper.swift").write_text("let a = 1\n")
    run("add", ".")
    run("commit", "-qm", "init")
    (tmp_path / "KeyMapper.swift").write_text("let a = 2\n")
    return tmp_path


@pytest.fixture
def client(worktree: Path):
    cfg = Config(token=TOKEN, worktree=worktree, agent="fake", secure_cookies=False)
    app = create_app(cfg)
    # Make the fake agent fast for tests.
    with TestClient(app) as c:
        yield c


def login(c: TestClient):
    r = c.post("/login", data={"token": TOKEN}, follow_redirects=False)
    assert r.status_code == 303


def wait_for(predicate, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_api_requires_login(client):
    assert client.get("/api/state").status_code == 401
    assert "Log in" in client.get("/").text


def test_wrong_token_is_rejected(client):
    r = client.post("/login", data={"token": "nope"}, follow_redirects=False)
    assert r.headers["location"] == "/?error=1"
    assert client.get("/api/state").status_code == 401


def test_code_views_are_blocked_in_drive_mode(client):
    login(client)
    assert client.get("/api/changes", headers={"X-Car-Mode": "drive"}).status_code == 409
    r = client.get("/api/changes", headers={"X-Car-Mode": "parked"})
    assert r.status_code == 200
    assert r.json()["branch"] == "car/demo"
    assert "+let a = 2" in r.json()["patch"]


def test_local_voice_commands_dont_reach_the_agent(client):
    login(client)
    r = client.post("/api/turn", json={"text": "Status."}).json()
    assert r["handled"] == "status"
    r = client.post("/api/turn", json={"text": "repeat"}).json()
    assert r["handled"] == "repeat"


def test_full_turn_with_approval_flow(client):
    login(client)
    hub = client.app.state.hub
    with client.websocket_connect("/ws") as ws:
        r = client.post("/api/turn", json={"text": "fix the layer bug, needs approval"}).json()
        assert r["handled"] == "agent"
        types = []
        while "reply" not in types:
            types.append(ws.receive_json()["type"])
        assert types[0] == "turn_started"
        assert "status" in types and "approval" in types

    assert wait_for(lambda: not hub.busy)
    pending = client.get("/api/state").json()["approvals"]
    assert len(pending) == 1

    # Approving is refused while driving...
    blocked = client.post(f"/api/approvals/{pending[0]['id']}", json={"approve": True}, headers={"X-Car-Mode": "drive"})
    assert blocked.status_code == 409
    # ...and works when parked.
    ok = client.post(f"/api/approvals/{pending[0]['id']}", json={"approve": True}, headers={"X-Car-Mode": "parked"})
    assert ok.json()["approval"]["status"] == "approved"
    assert client.get("/api/state").json()["approvals"] == []


def test_websocket_rejects_logged_out_clients(client):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()
