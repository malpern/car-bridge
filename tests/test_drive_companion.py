"""Staying signed in, phone pairing, the drive briefing and the parked summary."""

import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bridge.app import create_app
from bridge.config import Config
from bridge.journal import Journal
from bridge.sessions import PairingBook, SessionSigner

TOKEN = "test-token-0123456789abcdefghij"


@pytest.fixture
def worktree(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    run = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)
    run("init", "-q", "-b", "car/demo")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "Test")
    (repo / "KeyMapper.swift").write_text("let a = 1\n")
    run("add", ".")
    run("commit", "-qm", "Add key mapper")
    (repo / "KeyMapper.swift").write_text("let a = 2\n")
    return repo


def make_cfg(worktree: Path, state_dir: Path | None) -> Config:
    return Config(token=TOKEN, worktree=worktree, agent="fake", brain="scripted",
                  secure_cookies=False, state_dir=state_dir)


def login(c: TestClient, **extra):
    return c.post("/login", data={"token": TOKEN, **extra}, follow_redirects=False)


# ---- sessions --------------------------------------------------------------

def test_signed_session_round_trip_and_tampering():
    signer = SessionSigner(TOKEN, None)
    value = signer.issue(now=1000)
    assert signer.issued_at(value, now=1000 + 3600) == 1000
    assert signer.issued_at(value[:-2] + "xx", now=1001) is None
    assert signer.issued_at("v1.1000.abc.def", now=1001) is None
    assert signer.issued_at(None) is None


def test_sessions_expire():
    signer = SessionSigner(TOKEN, None, max_age_s=100)
    value = signer.issue(now=1000)
    assert signer.issued_at(value, now=1099) == 1000
    assert signer.issued_at(value, now=1101) is None


def test_changing_the_token_signs_everyone_out(tmp_path):
    value = SessionSigner(TOKEN, tmp_path).issue()
    assert SessionSigner(TOKEN, tmp_path).issued_at(value) is not None
    assert SessionSigner(TOKEN + "x", tmp_path).issued_at(value) is None


def test_secret_file_is_private(tmp_path):
    SessionSigner(TOKEN, tmp_path / "state")
    assert ((tmp_path / "state" / "session-key").stat().st_mode & 0o777) == 0o600


def test_a_restart_keeps_the_car_signed_in(worktree, tmp_path):
    state = tmp_path / "state"
    with TestClient(create_app(make_cfg(worktree, state))) as c:
        login(c)
        cookie = c.cookies.get("car_bridge_session")
    with TestClient(create_app(make_cfg(worktree, state))) as c:
        c.cookies.set("car_bridge_session", cookie)
        assert c.get("/api/state").status_code == 200


def test_login_only_follows_pairing_links(worktree):
    with TestClient(create_app(make_cfg(worktree, None))) as c:
        assert login(c, next="/pair/abcdefgh1234").headers["location"] == "/pair/abcdefgh1234"
        assert login(c, next="https://evil.example").headers["location"] == "/"
        assert login(c, next="//evil.example/pair/abcdefgh").headers["location"] == "/"


# ---- pairing ----------------------------------------------------------------

def test_pairing_book_limits_and_expiry():
    book = PairingBook(max_live=2)
    a, b = book.start(now=0), book.start(now=0)
    assert a and b and book.start(now=0) is None  # too many waiting
    assert book.status(a.pair_id, now=10) == "pending"
    assert book.status(a.pair_id, now=1000) == "expired"


def test_phone_signs_the_car_in(worktree):
    app = create_app(make_cfg(worktree, None))
    with TestClient(app) as car, TestClient(app) as phone:
        start = car.post("/pair/start", json={"origin": "https://mini.example.ts.net:10000"}).json()
        assert start["url"].startswith("https://mini.example.ts.net:10000/pair/")
        assert start["qr_svg"].lstrip().startswith("<?xml")
        code = start["url"].rsplit("/", 1)[1]
        assert car.get("/pair/status", params={"id": start["pair_id"]}).json() == {"status": "pending"}

        # The phone isn't signed in yet: the QR link sends it to sign in first, then back.
        r = phone.get(f"/pair/{code}", follow_redirects=False)
        assert r.headers["location"] == f"/?next=/pair/{code}"
        assert login(phone, next=f"/pair/{code}").headers["location"] == f"/pair/{code}"
        assert phone.get(f"/api/pair/{code}").json()["check"] == start["check"]
        assert phone.post(f"/api/pair/{code}").json() == {"approved": True}

        r = car.get("/pair/status", params={"id": start["pair_id"]})
        assert r.json() == {"status": "approved"}
        assert car.get("/api/state").status_code == 200
        # It can be claimed only once.
        assert car.get("/pair/status", params={"id": start["pair_id"]}).json() == {"status": "expired"}


def test_pairing_needs_a_signed_in_phone_and_a_sane_origin(worktree):
    with TestClient(create_app(make_cfg(worktree, None))) as c:
        start = c.post("/pair/start", json={"origin": "https://car.example"}).json()
        code = start["url"].rsplit("/", 1)[1]
        assert c.post(f"/api/pair/{code}").status_code == 401
        assert c.post("/pair/start", json={"origin": "javascript:alert(1)"}).status_code == 400


# ---- drives -----------------------------------------------------------------

def test_journal_survives_a_restart(tmp_path):
    j = Journal(tmp_path)
    j.add({"type": "drive_start"})
    j.add({"type": "task_done", "task": "fix", "ok": True, "spoken": "Fixed."})
    again = Journal(tmp_path)
    assert again.last_drive_start() is not None
    assert [t["task"] for t in again.tasks_since(None)] == ["fix"]
    assert ((tmp_path / "journal.jsonl").stat().st_mode & 0o777) == 0o600


def wait_for(predicate, timeout=10.0):
    import time
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def test_starting_a_drive_gets_a_welcome_and_parking_gets_a_summary(worktree, tmp_path):
    app = create_app(make_cfg(worktree, tmp_path / "state"))
    with TestClient(app) as c:
        login(c)
        # A task finished while nobody was driving.
        c.post("/api/text", json={"text": "fix the flicker when switching layers"})
        assert wait_for(lambda: any(e["type"] == "worker_done" for e in app.state.hub.history))

        assert c.post("/api/drive/start").json() == {"briefed": True}
        assert wait_for(lambda: any(
            e["type"] == "transcript" and e["text"].startswith("Welcome back")
            for e in app.state.hub.history))
        # Reloading the page a minute later is the same drive: no second welcome.
        assert c.post("/api/drive/start").json() == {"briefed": False}

        assert c.get("/api/drive/summary").status_code == 409  # not while driving
        summary = c.get("/api/drive/summary", headers={"X-Car-Mode": "parked"}).json()
        assert summary["started_at"] is not None
        assert summary["git"]["branch"] == "car/demo"
        assert "1 file changed" in summary["git"]["uncommitted"]
