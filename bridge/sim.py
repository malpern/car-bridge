"""Scripted drives: test the co-driver's timing without a car, a mic or speakers.

A drive script is a list of timed driver lines. The simulator plays the car's
part: it "says" the driver's lines (and interrupts the co-driver if it's
mid-sentence), "plays" each co-driver sentence for as long as it would take
to speak, and reports back exactly like the real page does. It prints a
timeline in drive time, so you can judge the rhythm: how long you waited,
when it spoke up unprompted, and what happened when you cut it off.

Run it with:  python scripts/simulate_drive.py docs/drives/commute.txt
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

from .codriver.conductor import TalkPolicy
from .config import Config

WORDS_PER_SECOND = 2.6  # typical text-to-speech pace


def speech_seconds(text: str) -> float:
    return max(0.8, len(text.split()) / WORDS_PER_SECOND)


@dataclass
class Line:
    at: float  # drive-time seconds
    text: str


def load_script(path: Path) -> list[Line]:
    lines = []
    for raw in path.read_text().splitlines():
        raw = raw.split("#", 1)[0].strip()
        if not raw:
            continue
        stamp, text = raw.split(maxsplit=1)
        if ":" in stamp:
            minutes, seconds = stamp.split(":")
            at = int(minutes) * 60 + float(seconds)
        else:
            at = float(stamp)
        lines.append(Line(at, text.strip()))
    return sorted(lines, key=lambda l: l.at)


def make_demo_worktree() -> Path:
    """A throwaway git repo with one uncommitted change, standing in for KeyPath."""
    root = Path(tempfile.mkdtemp(prefix="keypath-demo-"))
    run = lambda *a: subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True)
    run("init", "-q", "-b", "car/demo")
    run("config", "user.email", "demo@example.com")
    run("config", "user.name", "Demo")
    (root / "KeyMapper.swift").write_text("struct KeyMapper {\n    func handle(_ key: Key) { switchLayer(key.layer) }\n}\n")
    run("add", ".")
    run("commit", "-qm", "Add KeyMapper")
    (root / "KeyMapper.swift").write_text(
        "struct KeyMapper {\n    private var lastSwitch = Date.distantPast\n"
        "    mutating func handle(_ key: Key) {\n"
        "        guard Date().timeIntervalSince(lastSwitch) > 0.05 else { return }\n"
        "        lastSwitch = Date()\n        switchLayer(key.layer)\n    }\n}\n"
    )
    return root


class SimCar:
    """Stands in for the browser: plays speech, reports playback, interrupts."""

    def __init__(self, speed: float) -> None:
        self.speed = speed
        self.conductor = None
        self.t0 = 0.0
        self.log: list[str] = []
        self.queue: list[tuple[int, str]] = []
        self.ends: dict[int, int] = {}
        self.heard: dict[int, int] = {}
        self.cancelled: set[int] = set()
        self.player: asyncio.Task | None = None
        self.current: int | None = None

    def now(self) -> float:
        return (asyncio.get_running_loop().time() - self.t0) * self.speed

    def write(self, who: str, text: str) -> None:
        t = self.now()
        line = f"{int(t // 60):2d}:{t % 60:04.1f}  {who:<10} {text}"
        self.log.append(line)
        print(line, flush=True)

    async def sleep(self, drive_seconds: float) -> None:
        await asyncio.sleep(drive_seconds / self.speed)

    # ---- events from the server --------------------------------------------

    async def on_event(self, event: dict) -> None:
        kind = event["type"]
        if kind == "say" and event["utterance_id"] not in self.cancelled:
            self.queue.append((event["utterance_id"], event["text"]))
            if not self.player or self.player.done():
                self.player = asyncio.create_task(self._play())
        elif kind == "say_end":
            self.ends[event["utterance_id"]] = event["count"]
            await self._maybe_played(event["utterance_id"])
        elif kind == "speech_cancel":
            self.cancelled.add(event["utterance_id"])
        elif kind == "worker_started":
            self.write("·", "Claude Code starts working")
        elif kind == "worker_status" and event["text"] != "Idle":
            self.write("·", f"Claude Code: {event['text']}")
        elif kind == "worker_done":
            self.write("·", "Claude Code finished")
        elif kind == "approval":
            self.write("·", f"Claude Code queued for approval: {event['approval']['detail']}")

    async def _play(self) -> None:
        while self.queue:
            utt, text = self.queue.pop(0)
            if utt in self.cancelled:
                continue
            self.current = utt
            self.write("CO-DRIVER", text)
            await self.sleep(speech_seconds(text))
            self.heard[utt] = self.heard.get(utt, 0) + 1
            self.current = None
            await self._maybe_played(utt)

    async def _maybe_played(self, utt: int) -> None:
        if utt in self.ends and self.heard.get(utt, 0) >= self.ends[utt] and utt not in self.cancelled:
            self.cancelled.add(utt)
            await self.conductor.on_played(utt)

    # ---- the driver -------------------------------------------------------------

    async def driver_says(self, text: str) -> None:
        utt = self.current if self.current is not None else (self.queue[0][0] if self.queue else None)
        if utt is not None:
            heard = self.heard.get(utt, 0)
            if self.player:
                self.player.cancel()
            self.queue.clear()
            self.cancelled.add(utt)
            self.current = None
            self.write("", "   ↳ (driver cuts in)")
            await self.conductor.on_user_started_speaking(utt, heard)
        else:
            await self.conductor.on_user_started_speaking()
        self.write("DRIVER", text)
        # Talking, then 0.8 s of silence before the mic decides you're done,
        # then about 0.7 s to transcribe on the Mac.
        await self.sleep(speech_seconds(text) + 1.5)
        await self.conductor.on_user_utterance(text)


async def simulate(script: list[Line], cfg: Config, speed: float, tail: float = 90.0) -> list[str]:
    from .app import build_codriver

    car = SimCar(speed)
    approvals, worker, agent, conductor = build_codriver(cfg, car.on_event, fake_delay=12 / speed)
    car.conductor = conductor
    conductor.policy = TalkPolicy().scaled(speed)
    worker.clock = car.now
    if hasattr(conductor.brain, "pause"):
        conductor.brain.pause = 1.0 / speed

    await agent.start()
    conductor.start()
    car.t0 = asyncio.get_running_loop().time()
    try:
        for line in script:
            wait = line.at - car.now()
            if wait > 0:
                await car.sleep(wait)
            await car.driver_says(line.text)
        # Let things finish: stop once everyone has been quiet for a while.
        deadline = car.now() + tail
        while car.now() < deadline:
            await car.sleep(2)
            idle = (
                not worker.busy and not conductor.worker_inbox and conductor.speaking_id is None
                and (conductor._gen is None or conductor._gen.done())
            )
            if idle and car.now() - script[-1].at > 20:
                break
    finally:
        await conductor.stop()
        await agent.stop()
    return car.log


def default_sim_config(worktree: Path | None, brain: str, agent: str) -> Config:
    return Config(
        token="simulation-token-not-used-anywhere",
        worktree=worktree or make_demo_worktree(),
        agent=agent,
        brain=brain,
        secure_cookies=False,
    )
