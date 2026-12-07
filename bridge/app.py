"""The web server the Tesla browser talks to.

Routes at a glance:

    GET  /                 the car UI (or the login page)
    POST /login            exchange the shared token for a session cookie
    WS   /ws               live events: status, replies, approvals
    POST /api/voice        audio in -> transcribe -> run as a request
    POST /api/turn         text in  -> run as a request
    POST /api/interrupt    stop the current request
    GET  /api/state        everything the page needs on load
    GET  /api/changes      git diff of the worktree        (parked only)
    POST /api/approvals/N  approve or deny a queued action (parked only)
    GET  /api/tts?text=    spoken audio from the Mac's voice

Swift connection: each `@app.get(...)` function is like a SwiftUI view's
`.task {}` that runs when a request arrives; `async def` / `await` work the
same way as Swift's `async func` / `await`.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import review
from .agent import AgentBackend, ClaudeAgent, FakeAgent
from .approvals import ApprovalQueue
from .config import Config
from .speech import SpeechToText, TextToSpeech

STATIC = Path(__file__).parent / "static"
COOKIE = "car_bridge_session"

# Phrases handled right here, without asking Claude. Fast and free.
STOP_WORDS = {"stop", "cancel", "never mind", "nevermind", "abort"}
STATUS_WORDS = {"status", "what are you doing", "how's it going", "progress"}
REPEAT_WORDS = {"repeat", "say that again", "what did you say", "repeat that"}


class EventHub:
    """Fans events out to every open browser tab and remembers recent ones."""

    def __init__(self) -> None:
        self.sockets: set[WebSocket] = set()
        self.history: list[dict] = []
        self.status = "Ready"
        self.busy = False
        self.last_spoken = ""

    async def publish(self, event: dict) -> None:
        event = {**event, "ts": time.time()}
        if event["type"] == "status":
            self.status = event["text"]
        if event["type"] == "reply":
            self.last_spoken = event.get("spoken", "")
        self.history = (self.history + [event])[-200:]
        for ws in list(self.sockets):
            try:
                await ws.send_json(event)
            except Exception:
                self.sockets.discard(ws)


class Turn(BaseModel):
    text: str


class Decision(BaseModel):
    approve: bool


def normalize(text: str) -> str:
    return " ".join(text.lower().strip(" .!?").split())


def create_app(cfg: Config, agent: AgentBackend | None = None) -> FastAPI:
    hub = EventHub()
    approvals = ApprovalQueue()
    stt = SpeechToText(cfg.whisper_model)
    tts = TextToSpeech()
    sessions: set[str] = set()
    failed_logins: list[float] = []

    if agent is None:
        if cfg.agent == "claude":
            agent = ClaudeAgent(cfg, hub.publish, approvals)
        else:
            agent = FakeAgent(hub.publish, approvals)

    state = {"task": None}  # the running asyncio.Task, if any

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await agent.start()
        yield
        await agent.stop()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.hub = hub
    app.state.approvals = approvals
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

    # ---- running requests ---------------------------------------------------

    async def _run(prompt: str) -> None:
        hub.busy = True
        await hub.publish({"type": "turn_started", "text": prompt})
        try:
            await agent.run_turn(prompt)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # report, don't crash the server
            await hub.publish({
                "type": "reply",
                "spoken": "Something went wrong. Details are on the parked screen.",
                "full": f"Error: {exc!r}",
            })
        finally:
            hub.busy = False
            await hub.publish({"type": "status", "text": "Ready"})

    async def handle_text(text: str) -> dict:
        """Run local voice commands, or hand the request to Claude."""
        said = normalize(text)
        if not said:
            return {"handled": "empty", "speak": "I didn't catch that."}
        if said in STOP_WORDS:
            if hub.busy:
                await agent.interrupt()
                return {"handled": "stop", "speak": "Stopping."}
            return {"handled": "stop", "speak": "Nothing is running."}
        if said in STATUS_WORDS:
            waiting = len(approvals.pending())
            extra = f" {waiting} item{'s' if waiting != 1 else ''} waiting for you when parked." if waiting else ""
            current = hub.status if hub.busy else "Idle"
            return {"handled": "status", "speak": f"{current}.{extra}"}
        if said in REPEAT_WORDS:
            return {"handled": "repeat", "speak": hub.last_spoken or "Nothing to repeat yet."}
        if hub.busy:
            return {"handled": "busy", "speak": "Still working on the last request. Say stop to cancel it."}
        state["task"] = asyncio.create_task(_run(text))
        return {"handled": "agent", "speak": "On it."}

    @app.post("/api/turn", dependencies=[Depends(require_auth)])
    async def turn(body: Turn):
        return {"heard": body.text, **(await handle_text(body.text))}

    @app.post("/api/voice", dependencies=[Depends(require_auth)])
    async def voice(audio: UploadFile):
        if not stt.available:
            raise HTTPException(501, "Speech-to-text isn't installed on the Mac (pip install faster-whisper)")
        data = await audio.read()
        if len(data) > 10 * 1024 * 1024:
            raise HTTPException(413, "Recording too long")
        suffix = ".mp4" if "mp4" in (audio.content_type or "") else ".webm"
        text = await stt.transcribe(data, suffix)
        return {"heard": text, **(await handle_text(text))}

    @app.post("/api/interrupt", dependencies=[Depends(require_auth)])
    async def interrupt():
        await agent.interrupt()
        return {"ok": True}

    @app.get("/api/state", dependencies=[Depends(require_auth)])
    async def get_state():
        return {
            "status": hub.status,
            "busy": hub.busy,
            "last_spoken": hub.last_spoken,
            "history": hub.history[-50:],
            "approvals": [a.public() for a in approvals.pending()],
            "capabilities": {"server_stt": stt.available, "server_tts": tts.available},
            "agent": cfg.agent,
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
            if hub.busy:
                return {"approval": item.public(), "queued": True}
            state["task"] = asyncio.create_task(_run(follow_up))
        return {"approval": item.public()}

    # ---- speech out ----------------------------------------------------------

    @app.get("/api/tts", dependencies=[Depends(require_auth)])
    async def speak(text: str):
        if not tts.available:
            raise HTTPException(501, "No server voice; the browser will speak instead")
        audio = await tts.synthesize(text)
        return Response(audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})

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
    import os

    import uvicorn

    cfg = Config.from_env()
    host = os.environ.get("CAR_BRIDGE_HOST", "127.0.0.1")
    port = int(os.environ.get("CAR_BRIDGE_PORT", "8787"))
    print(f"car-bridge: agent={cfg.agent} worktree={cfg.worktree} on http://{host}:{port}")
    uvicorn.run(create_app(cfg), host=host, port=port)


if __name__ == "__main__":
    main()
