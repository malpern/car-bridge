"""The web server the Tesla browser talks to.

Routes at a glance:

    GET  /                  the car UI (or the login page)
    POST /login             exchange the shared token for a session cookie
    WS   /ws                live events: speech to play, states, worker progress
    POST /api/utterance     a recorded utterance (WAV) -> transcribe -> co-driver
    POST /api/text          typed or browser-recognized text -> co-driver
    POST /api/speaking      the mic heard the driver start talking (barge-in)
    POST /api/played        the car finished playing an utterance
    POST /api/interrupt     stop Claude Code's current task
    GET  /api/state         everything the page needs on load
    GET  /api/changes       git diff of the worktree        (parked only)
    POST /api/approvals/N   approve or deny a queued action (parked only)
    GET  /api/tts?text=     one sentence of speech from the Mac's voice

Swift connection: each `@app.get(...)` function is like a SwiftUI view's
`.task {}` that runs when a request arrives; `async def` / `await` work the
same way as Swift's `async func` / `await`.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import review
from .agent import ClaudeAgent, FakeAgent
from .approvals import ApprovalQueue
from .codriver.brain import ClaudeBrain, ScriptedBrain
from .codriver.conductor import Conductor
from .codriver.tools import CoDriverTools
from .config import Config
from .speech import FakeSpeechToText, SpeechToText, make_text_to_speech
from .worker import Worker

STATIC = Path(__file__).parent / "static"
COOKIE = "car_bridge_session"

class EventHub:
    """Fans events out to every open browser tab and remembers recent ones."""

    def __init__(self) -> None:
        self.sockets: set[WebSocket] = set()
        self.history: list[dict] = []  # transcript and worker results, for the parked view
        self.worker_status = "Idle"

    async def publish(self, event: dict) -> None:
        event = {**event, "ts": time.time()}
        if event["type"] == "worker_status":
            self.worker_status = event["text"]
        if event["type"] in {"transcript", "worker_done", "worker_started"}:
            self.history = (self.history + [event])[-200:]
        for ws in list(self.sockets):
            try:
                await ws.send_json(event)
            except Exception:
                self.sockets.discard(ws)


class Text(BaseModel):
    text: str


class Speaking(BaseModel):
    utterance_id: int | None = None  # what we were playing when the driver spoke
    heard: int | None = None  # how many of its sentences finished playing


class Played(BaseModel):
    utterance_id: int


class Decision(BaseModel):
    approve: bool


def build_codriver(cfg: Config, publish, fake_delay: float = 0.6):
    """Wire worker, agent, tools, brain and conductor together. Also used by the simulator."""
    approvals = ApprovalQueue()
    worker = Worker(publish)
    if cfg.agent == "claude":
        agent = ClaudeAgent(cfg, worker.on_agent_event, approvals)
    else:
        agent = FakeAgent(worker.on_agent_event, approvals, delay=fake_delay)
    worker.attach(agent)
    tools = CoDriverTools(worker, approvals, cfg.worktree)
    if cfg.brain == "claude":
        brain = ClaudeBrain(tools, model=cfg.codriver_model, effort=cfg.codriver_effort)
    else:
        brain = ScriptedBrain(tools)
    conductor = Conductor(brain, publish)
    worker.listeners.append(conductor.on_worker_event)
    return approvals, worker, agent, conductor


def create_app(cfg: Config) -> FastAPI:
    hub = EventHub()
    fake_lines = os.environ.get("CAR_BRIDGE_FAKE_STT")
    stt = FakeSpeechToText(fake_lines.split("|")) if fake_lines else SpeechToText(cfg.whisper_model)
    tts = make_text_to_speech(
        cfg.tts, cfg.voice, cfg.elevenlabs_api_key, cfg.elevenlabs_voice, cfg.elevenlabs_model
    )
    sessions: set[str] = set()
    failed_logins: list[float] = []
    approvals, worker, agent, conductor = build_codriver(cfg, hub.publish)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await agent.start()
        conductor.start()
        yield
        await conductor.stop()
        await agent.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.hub = hub
    app.state.approvals = approvals
    app.state.conductor = conductor
    app.state.worker = worker
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    # ---- auth ---------------------------------------------------------------

    def is_authed(session: str | None) -> bool:
        return session is not None and session in sessions

    def require_auth(request: Request) -> None:
        if not is_authed(request.cookies.get(COOKIE)):
            raise HTTPException(401, "Log in first")

    def require_parked(request: Request) -> None:
        # The page reports whether it thinks the car is parked (from GPS speed
        # plus your "I'm parked" tap). This is a guard rail for the UI, not a
        # security boundary: it keeps code off the screen while moving.
        if request.headers.get("X-Car-Mode") != "parked":
            raise HTTPException(409, "Only available while parked")

    @app.get("/")
    async def index(request: Request):
        page = "index.html" if is_authed(request.cookies.get(COOKIE)) else "login.html"
        return FileResponse(STATIC / page, headers={"Cache-Control": "no-store"})

    @app.get("/mic-test")
    async def mic_test():
        # Public on purpose: it sends nothing to the server, and you want it
        # before anything else is set up. It answers "will this car's browser
        # give a web page the microphone?"
        return FileResponse(STATIC / "mic-test.html", headers={"Cache-Control": "no-store"})

    @app.post("/login")
    async def login(token: str = Form(...)):
        now = time.time()
        failed_logins[:] = [t for t in failed_logins if now - t < 600]
        if len(failed_logins) >= 10:
            raise HTTPException(429, "Too many attempts; wait 10 minutes")
        if not secrets.compare_digest(token.encode(), cfg.token.encode()):
            failed_logins.append(now)
            await asyncio.sleep(1)  # slow down guessing
            return RedirectResponse("/?error=1", status_code=303)
        session = secrets.token_urlsafe(32)
        sessions.add(session)
        resp = RedirectResponse("/", status_code=303)
        resp.set_cookie(
            COOKIE, session, httponly=True, secure=cfg.secure_cookies,
            samesite="strict", max_age=60 * 60 * 24 * 30,
        )
        return resp

    @app.post("/logout")
    async def logout(request: Request):
        sessions.discard(request.cookies.get(COOKIE, ""))
        resp = RedirectResponse("/", status_code=303)
        resp.delete_cookie(COOKIE)
        return resp

    # ---- talking with the co-driver -----------------------------------------

    @app.post("/api/utterance", dependencies=[Depends(require_auth)])
    async def utterance(audio: UploadFile):
        data = await audio.read()
        if len(data) > 10 * 1024 * 1024:
            raise HTTPException(413, "Recording too long")
        if not stt.available:
            await conductor.on_user_utterance("")  # release the "driver is talking" state
            raise HTTPException(501, "Speech-to-text isn't installed on the Mac (pip install faster-whisper)")
        text = await stt.transcribe(data, ".wav")
        await conductor.on_user_utterance(text)
        return {"heard": text}

    @app.post("/api/text", dependencies=[Depends(require_auth)])
    async def text(body: Text):
        await conductor.on_user_utterance(body.text)
        return {"heard": body.text}

    @app.post("/api/speaking", dependencies=[Depends(require_auth)])
    async def speaking(body: Speaking):
        await conductor.on_user_started_speaking(body.utterance_id, body.heard)
        return {"ok": True}

    @app.post("/api/played", dependencies=[Depends(require_auth)])
    async def played(body: Played):
        await conductor.on_played(body.utterance_id)
        return {"ok": True}

    @app.post("/api/interrupt", dependencies=[Depends(require_auth)])
    async def interrupt():
        return {"stopped": await worker.stop()}

    @app.get("/api/state", dependencies=[Depends(require_auth)])
    async def get_state():
        return {
            "codriver_state": conductor.state,
            "worker_status": hub.worker_status,
            "worker_busy": worker.busy,
            "history": hub.history[-50:],
            "approvals": [a.public() for a in approvals.pending()],
            "capabilities": {"server_stt": stt.available, "server_tts": tts.available},
            "agent": cfg.agent,
            "brain": cfg.brain,
            "worktree": cfg.worktree.name,
        }

    # ---- parked-only review -------------------------------------------------

    @app.get("/api/changes", dependencies=[Depends(require_auth), Depends(require_parked)])
    async def get_changes():
        try:
            return await review.changes(cfg.worktree)
        except RuntimeError as exc:
            raise HTTPException(500, str(exc))

    @app.post("/api/approvals/{approval_id}", dependencies=[Depends(require_auth), Depends(require_parked)])
    async def decide(approval_id: int, body: Decision):
        try:
            item = approvals.resolve(approval_id, body.approve)
        except KeyError:
            raise HTTPException(404, "No such approval")
        await hub.publish({"type": "approval_resolved", "approval": item.public()})
        if body.approve:
            follow_up = (
                f"The driver approved this action you asked for earlier: {item.detail}. "
                "Run it now (exactly as written), then continue."
            )
            started = worker.start(follow_up)
            return {"approval": item.public(), "started": started}
        return {"approval": item.public()}

    # ---- speech out ----------------------------------------------------------

    @app.get("/api/tts", dependencies=[Depends(require_auth)])
    async def speak(text: str):
        if not tts.available:
            raise HTTPException(501, "No server voice; the browser will speak instead")
        audio, media_type = await tts.synthesize(text)
        return Response(audio, media_type=media_type, headers={"Cache-Control": "no-store"})

    # ---- live events ---------------------------------------------------------

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        if not is_authed(websocket.cookies.get(COOKIE)):
            await websocket.close(code=4401)
            return
        await websocket.accept()
        hub.sockets.add(websocket)
        try:
            while True:
                await websocket.receive_text()  # we only use this for keep-alive pings
        except WebSocketDisconnect:
            pass
        finally:
            hub.sockets.discard(websocket)

    return app


def main() -> None:
    import uvicorn

    cfg = Config.from_env()
    host = os.environ.get("CAR_BRIDGE_HOST", "127.0.0.1")
    port = int(os.environ.get("CAR_BRIDGE_PORT", "8787"))
    print(f"car-bridge: brain={cfg.brain} agent={cfg.agent} worktree={cfg.worktree} on http://{host}:{port}")
    uvicorn.run(create_app(cfg), host=host, port=port)


if __name__ == "__main__":
    main()
