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
    POST /api/drive/start   the co-driver was started: say where things stand
    GET  /api/drive/summary what happened during this drive      (parked only)
    POST /pair/start        the car asks to be signed in from a phone
    GET  /pair/status       the car asks whether the phone approved yet
    GET  /pair/CODE         the phone's confirm page (from the QR code)

Swift connection: each `@app.get(...)` function is like a SwiftUI view's
`.task {}` that runs when a request arrives; `async def` / `await` work the
same way as Swift's `async func` / `await`.
"""

from __future__ import annotations

import asyncio
import io
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import review
from .agent import ClaudeAgent, FakeAgent
from .approvals import ApprovalQueue
from .codriver.brain import ClaudeBrain, ScriptedBrain
from .codriver.conductor import Conductor
from .codriver.tools import CoDriverTools
from .config import Config
from .journal import Journal
from .sessions import REFRESH_AFTER_S, SESSION_DAYS, PairingBook, SessionSigner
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


class PairStart(BaseModel):
    origin: str  # the address the car is using, for the QR code


ORIGIN_RE = re.compile(r"^https?://[A-Za-z0-9.\-:\[\]]{1,200}$")
NEXT_RE = re.compile(r"^/pair/[A-Za-z0-9_\-]{8,64}$")
RESUME_WITHIN_S = 15 * 60  # a restart within this of the last drive start is the same drive


def qr_svg(text: str) -> str:
    import qrcode
    import qrcode.image.svg

    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, border=2)
    out = io.BytesIO()
    img.save(out)
    return out.getvalue().decode()


def _ago(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} minutes"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} hour{'s' if hours != 1 else ''}"
    return f"{hours // 24} days"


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
    signer = SessionSigner(cfg.token, cfg.state_dir)
    pairings = PairingBook()
    journal = Journal(cfg.state_dir)
    failed_logins: list[float] = []
    approvals, worker, agent, conductor = build_codriver(cfg, hub.publish)

    async def record(event: dict) -> None:
        if event["type"] == "worker_done":
            journal.add({
                "type": "task_done", "task": event["task"][:500], "ok": event.get("ok", True),
                "spoken": event["spoken"][:500], "full": event["full"][:4000],
            })

    worker.listeners.append(record)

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
        return signer.issued_at(session) is not None

    def set_session(resp: Response) -> None:
        # "lax", not "strict": the phone opens /pair/... from its camera, a link from
        # outside this site, and must arrive signed in. Every change is a POST, which
        # lax still refuses to send cross-site.
        resp.set_cookie(
            COOKIE, signer.issue(), httponly=True, secure=cfg.secure_cookies,
            samesite="lax", max_age=SESSION_DAYS * 86400,
        )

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
        issued = signer.issued_at(request.cookies.get(COOKIE))
        page = "index.html" if issued is not None else "login.html"
        resp = FileResponse(STATIC / page, headers={"Cache-Control": "no-store"})
        if issued is not None and time.time() - issued > REFRESH_AFTER_S:
            set_session(resp)  # slide: a car used every week never has to sign in again
        return resp

    @app.get("/mic-test")
    async def mic_test():
        # Public on purpose: it sends nothing to the server, and you want it
        # before anything else is set up. It answers "will this car's browser
        # give a web page the microphone?"
        return FileResponse(STATIC / "mic-test.html", headers={"Cache-Control": "no-store"})

    @app.post("/login")
    async def login(token: str = Form(...), next: str = Form("")):
        now = time.time()
        failed_logins[:] = [t for t in failed_logins if now - t < 600]
        if len(failed_logins) >= 10:
            raise HTTPException(429, "Too many attempts; wait 10 minutes")
        if not secrets.compare_digest(token.encode(), cfg.token.encode()):
            failed_logins.append(now)
            await asyncio.sleep(1)  # slow down guessing
            return RedirectResponse("/?error=1", status_code=303)
        resp = RedirectResponse(next if NEXT_RE.match(next) else "/", status_code=303)
        set_session(resp)
        return resp

    @app.post("/logout")
    async def logout():
        resp = RedirectResponse("/", status_code=303)
        resp.delete_cookie(COOKIE)
        return resp

    # ---- pairing: sign the car in from a phone --------------------------------

    @app.post("/pair/start")
    async def pair_start(body: PairStart):
        if not ORIGIN_RE.match(body.origin):
            raise HTTPException(400, "Bad origin")
        p = pairings.start()
        if p is None:
            raise HTTPException(429, "Too many pairing requests; wait a few minutes")
        url = f"{body.origin}/pair/{p.code}"
        return {"pair_id": p.pair_id, "check": p.check, "url": url, "qr_svg": qr_svg(url),
                "expires_in": int(pairings.ttl_s)}

    @app.get("/pair/status")
    async def pair_status(id: str):
        status = pairings.status(id)
        resp = JSONResponse({"status": status}, headers={"Cache-Control": "no-store"})
        if status == "approved":
            set_session(resp)
        return resp

    @app.get("/pair/{code}")
    async def pair_page(code: str, request: Request):
        if not NEXT_RE.match(f"/pair/{code}"):
            raise HTTPException(404)
        if not is_authed(request.cookies.get(COOKIE)):
            return RedirectResponse(f"/?next=/pair/{code}", status_code=303)
        return FileResponse(STATIC / "pair.html", headers={"Cache-Control": "no-store"})

    @app.get("/api/pair/{code}", dependencies=[Depends(require_auth)])
    async def pair_info(code: str):
        p = pairings.by_code(code)
        if p is None:
            raise HTTPException(404, "That pairing expired. Ask the car for a new code.")
        return {"check": p.check, "approved": p.approved}

    @app.post("/api/pair/{code}", dependencies=[Depends(require_auth)])
    async def pair_approve(code: str):
        if not pairings.approve(code):
            raise HTTPException(404, "That pairing expired. Ask the car for a new code.")
        return {"approved": True}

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

    # ---- drives ---------------------------------------------------------------

    async def git_summary(since: float | None) -> dict | None:
        try:
            return await review.summary(cfg.worktree, since)
        except RuntimeError:
            return None

    async def briefing(previous: float | None) -> str:
        lines = [f"Last drive started {_ago(time.time() - previous)} ago." if previous else "This is the first drive."]
        tasks = journal.tasks_since(previous)
        if tasks:
            lines.append("Claude Code tasks since then:")
            for t in tasks[-5:]:
                lines.append(f"- {'finished' if t['ok'] else 'failed'}: {t['task'][:200]} | {t['spoken'][:300]}")
        if worker.busy:
            lines.append(f"Claude Code is working right now on: {worker.task_text[:200]}")
        pending = approvals.pending()
        if pending:
            lines.append(f"Waiting for approval: {len(pending)} ("
                         + "; ".join(a.summary for a in pending[:3]) + ")")
        git = await git_summary(previous)
        if git:
            lines.append(f"Branch {git['branch']}. Uncommitted: {git['uncommitted'] or 'nothing'}.")
            if git["commits"]:
                lines.append(f"Commits since then: {len(git['commits'])} (latest: {git['commits'][0]})")
        return "\n".join(lines)

    @app.post("/api/drive/start", dependencies=[Depends(require_auth)])
    async def drive_start():
        previous = journal.last_drive_start()
        now = time.time()
        if previous is not None and now - previous < RESUME_WITHIN_S:
            return {"briefed": False}  # same drive: the page was reloaded or the Mac restarted
        text = await briefing(previous)
        journal.add({"type": "drive_start"})
        await conductor.on_drive_start(text)
        return {"briefed": True}

    @app.get("/api/drive/summary", dependencies=[Depends(require_auth), Depends(require_parked)])
    async def drive_summary():
        started = journal.last_drive_start()
        return {
            "started_at": started,
            "now": time.time(),
            "tasks": [{k: t[k] for k in ("ts", "task", "ok", "spoken")} for t in journal.tasks_since(started)][-20:],
            "worker_busy": worker.busy,
            "worker_task": worker.task_text if worker.busy else "",
            "approvals": [a.public() for a in approvals.pending()],
            "git": await git_summary(started),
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
