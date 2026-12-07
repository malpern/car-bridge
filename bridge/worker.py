"""The worker: Claude Code doing the actual coding, in the background.

The co-driver (the voice you talk to) hands tasks to the worker and asks it
for progress. The worker never talks to you directly; it reports events, and
the co-driver decides if and when to mention them.
"""

from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable

from .agent import AgentBackend

Listener = Callable[[dict], Awaitable[None]]


def _ago(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds} seconds"
    minutes = seconds // 60
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


class Worker:
    def __init__(self, publish: Listener, clock: Callable[[], float] = time.monotonic) -> None:
        self.publish = publish  # to the screens
        self.listeners: list[Listener] = []  # e.g. the co-driver
        self.clock = clock
        self.agent: AgentBackend | None = None
        self.busy = False
        self.task_text = ""
        self.started_at = 0.0
        self.steps: list[str] = []
        self.last_result: dict | None = None
        self.finished_at = 0.0
        self._task: asyncio.Task | None = None

    def attach(self, agent: AgentBackend) -> None:
        self.agent = agent

    # ---- called by the co-driver -------------------------------------------

    def start(self, instructions: str) -> bool:
        """Start a task. Returns False if one is already running."""
        if self.busy:
            return False
        self.busy = True
        self.task_text = instructions
        self.started_at = self.clock()
        self.steps = []
        self._task = asyncio.create_task(self._run(instructions))
        return True

    async def stop(self) -> bool:
        if not self.busy or self.agent is None:
            return False
        await self.agent.interrupt()
        return True

    def status_text(self) -> str:
        """Plain-text status for the co-driver to talk about."""
        if self.busy:
            recent = ", ".join(self.steps[-6:]) or "just starting"
            return (
                f"Working for {_ago(self.clock() - self.started_at)} on: {self.task_text}\n"
                f"Recent steps: {recent}"
            )
        if self.last_result:
            return (
                f"Idle. Last task finished {_ago(self.clock() - self.finished_at)} ago.\n"
                f"Task: {self.task_text}\nResult: {self.last_result['full'][:4000]}"
            )
        return "Idle. No tasks yet this session."

    # ---- events coming from the agent ---------------------------------------

    async def on_agent_event(self, event: dict) -> None:
        kind = event["type"]
        if kind == "status":
            self.steps.append(event["text"])
            await self._emit({"type": "worker_status", "text": event["text"]})
        elif kind == "reply":
            self.last_result = event
            self.finished_at = self.clock()
            await self._emit({
                "type": "worker_done",
                "task": self.task_text,
                "spoken": event.get("spoken", ""),
                "full": event.get("full", ""),
                "ok": event.get("ok", True),
            })
        elif kind == "approval":
            await self._emit(event)

    async def _emit(self, event: dict) -> None:
        await self.publish(event)
        for listener in self.listeners:
            await listener(event)

    async def _run(self, instructions: str) -> None:
        assert self.agent is not None
        await self.publish({"type": "worker_started", "task": instructions})
        try:
            await self.agent.run_turn(instructions)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # report, don't crash the server
            await self.on_agent_event({
                "type": "reply",
                "spoken": "Claude Code hit an error.",
                "full": f"Error: {exc!r}",
                "ok": False,
            })
        finally:
            self.busy = False
            await self.publish({"type": "worker_status", "text": "Idle"})
