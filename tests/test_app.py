import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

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
    cfg = Config(token=TOKEN, worktree=worktree, agent="fake", brain="scripted", secure_cookies=False)
    with TestClient(create_app(cfg)) as c:
        yield c


def login(c: TestClient):
    r = c.post("/login", data={"token": TOKEN}, follow_redirects=False)
    assert r.status_code == 303


def wait_for(predicate, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_api_requires_login(client):
    assert client.get("/api/state").status_code == 401
    assert client.post("/api/text", json={"text": "hi"}).status_code == 401
    assert "Sign in" in client.get("/").text


def test_wrong_token_is_rejected(client):
    r = client.post("/login", data={"token": "nope"}, follow_redirects=False)
    assert r.headers["location"] == "/?error=1"
    assert client.get("/api/state").status_code == 401


def test_code_views_are_blocked_in_drive_mode(client):
    login(client)
    assert client.get("/api/changes", headers={"X-Car-Mode": "drive"}).status_code == 409
    r = client.get("/api/changes", headers={"X-Car-Mode": "parked"})
    assert r.status_code == 200
    assert "+let a = 2" in r.json()["patch"]


def test_conversation_over_the_websocket(client):
    login(client)
    with client.websocket_connect("/ws") as ws:
        client.post("/api/text", json={"text": "Fix the flicker when switching layers"})
        said = []
        while True:
            event = ws.receive_json()
            if event["type"] == "say":
                said.append(event["text"])
            if event["type"] == "say_end":
                utt = event["utterance_id"]
                break
        assert said[0] == "Got it."
        assert client.post("/api/played", json={"utterance_id": utt}).json() == {"ok": True}

        # The worker finishes and the co-driver speaks up on its own.
        while True:
            event = ws.receive_json()
            if event["type"] == "say" and "done" in event["text"]:
                break
    state = client.get("/api/state").json()
    kinds = [e["type"] for e in state["history"]]
    assert "worker_done" in kinds and "transcript" in kinds


def test_barge_in_endpoint_cancels_speech(client):
    login(client)
    with client.websocket_connect("/ws") as ws:
        client.post("/api/text", json={"text": "Fix the flicker"})
        while (event := ws.receive_json())["type"] != "say":
            pass
        client.post("/api/speaking", json={"utterance_id": event["utterance_id"], "heard": 0})
        while (event := ws.receive_json())["type"] != "speech_cancel":
            pass


def test_approvals_only_when_parked(client):
    login(client)
    client.post("/api/text", json={"text": "Update the package dependencies, needs approval"})
    assert wait_for(lambda: client.get("/api/state").json()["approvals"])
    item = client.get("/api/state").json()["approvals"][0]
    blocked = client.post(f"/api/approvals/{item['id']}", json={"approve": True}, headers={"X-Car-Mode": "drive"})
    assert blocked.status_code == 409
    assert wait_for(lambda: not client.app.state.worker.busy)
    ok = client.post(f"/api/approvals/{item['id']}", json={"approve": True}, headers={"X-Car-Mode": "parked"})
    assert ok.json()["approval"]["status"] == "approved"
    assert ok.json()["started"] is True


def test_websocket_rejects_logged_out_clients(client):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()


def test_mic_test_page_needs_no_login(client):
    r = client.get("/mic-test")
    assert r.status_code == 200
    assert "Can this browser run Car Bridge?" in r.text
    assert client.get("/static/mic-test.js").status_code == 200
