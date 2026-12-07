"""The conductor: decides WHEN the co-driver talks.

This is where the in-car experience lives. The brain decides what to say;
the conductor decides whether now is a good moment:

1. The driver always goes first. While they're talking, we never talk.
2. Barge-in: if they start talking while we're speaking, we stop at once
   and remember what they actually heard.
3. Worker news waits for a quiet moment: nobody spoke for `settle_s`, and
   at least `min_gap_s` since our last unprompted update. Several updates
   that pile up are delivered together.
4. Answers stream sentence by sentence, so speech starts quickly.
"""

from __future__ import annotations

import asyncio
import itertools
import re
import time
from dataclasses import dataclass, replace
from typing import Awaitable, Callable

from .brain import Brain, Input

Publish = Callable[[dict], Awaitable[None]]

SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


class SentenceSplitter:
    """Feed it streaming text; it hands back complete sentences."""

    def __init__(self) -> None:
        self.buffer = ""

    def feed(self, text: str) -> list[str]:
        self.buffer += text
        parts = SENTENCE_END.split(self.buffer)
        self.buffer = parts.pop()  # the last part may be unfinished
        return [p.strip() for p in parts if p.strip()]

    def flush(self) -> list[str]:
        rest, self.buffer = self.buffer.strip(), ""
        return [rest] if rest else []


@dataclass(frozen=True)
class TalkPolicy:
    settle_s: float = 2.0  # quiet time before an unprompted update
    min_gap_s: float = 20.0  # minimum time between unprompted updates
    max_speech_s: float = 45.0  # assume playback ended if the car never tells us
    max_user_speech_s: float = 30.0  # assume the driver stopped if no audio ever arrives

    def scaled(self, factor: float) -> "TalkPolicy":
        """Shrink every timing, for faster-than-real-time simulations."""
        return replace(self, **{k: v / factor for k, v in self.__dict__.items()})


class Conductor:
    def __init__(
        self,
        brain: Brain,
        publish: Publish,
        policy: TalkPolicy = TalkPolicy(),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.brain = brain
        self.publish = publish
        self.policy = policy
        self.clock = clock

        self.user_inbox: list[str] = []
        self.briefings: list[str] = []  # "welcome back" at the start of a drive
        self.worker_inbox: list[str] = []
        self.notes: list[str] = []

        self.user_speaking_since: float | None = None
        self.speaking_id: int | None = None  # utterance currently playing in the car
        self.speaking_deadline = 0.0
        self.sentences: dict[int, list[str]] = {}
        self.last_activity = -1e9  # last time anyone spoke
        self.last_unprompted = -1e9

        self._ids = itertools.count(1)
        self._gen: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._loop: asyncio.Task | None = None
        self.state = "idle"

    # ---- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        self._loop = asyncio.create_task(self._run())

    async def stop(self) -> None:
        for task in (self._gen, self._loop):
            if task:
                task.cancel()

    # ---- inputs from the car ------------------------------------------------

    async def on_user_started_speaking(self, utterance_id: int | None = None, heard: int | None = None) -> None:
        """The car's mic detected speech. If we were talking, that's a barge-in."""
        now = self.clock()
        self.user_speaking_since = now
        self.last_activity = now
        if self._gen and not self._gen.done():
            self._gen.cancel()
        if self.speaking_id is not None:
            await self._interrupted(self.speaking_id, heard)
        await self._set_state("listening")

    async def on_user_utterance(self, text: str) -> None:
        """A finished, transcribed utterance (may be empty if it was just noise)."""
        self.user_speaking_since = None
        self.last_activity = self.clock()
        text = text.strip()
        if text:
            self.user_inbox.append(text)
            await self.publish({"type": "transcript", "who": "driver", "text": text})
        if self.speaking_id is not None:  # typed on the parked screen while we talked
            await self._interrupted(self.speaking_id, None)
        self._wake.set()

    async def on_played(self, utterance_id: int) -> None:
        """The car finished playing an utterance."""
        if self.speaking_id == utterance_id:
            self.speaking_id = None
            self.last_activity = self.clock()
            await self._set_state("idle")
            self._wake.set()

    async def on_drive_start(self, briefing: str) -> None:
        """The driver started the co-driver for a new drive: say hello and where things stand."""
        self.briefings.append(briefing)
        self._wake.set()

    # ---- inputs from the worker ---------------------------------------------

    async def on_worker_event(self, event: dict) -> None:
        if event["type"] == "worker_done":
            self.worker_inbox.append(
                f"Finished task: {event['task']}\nSummary: {event['spoken']}\nDetails:\n{event['full'][:3000]}"
            )
        elif event["type"] == "approval":
            a = event["approval"]
            self.worker_inbox.append(f"Needs approval when parked: {a['summary']} ({a['detail']})")
        else:
            return  # progress steps are available on request, never announced
        self._wake.set()

    # ---- the loop ------------------------------------------------------------

    async def _run(self) -> None:
        while True:
            timeout = self._next_check()
            try:
                await asyncio.wait_for(self._wake.wait(), timeout)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()
            self._expire_stale_states()

            if self._gen and not self._gen.done():
                continue
            if self.user_speaking_since is not None:
                continue
            if self.user_inbox or self.briefings:
                inputs = [Input("note", n) for n in self.notes]
                inputs += [Input("drive_start", b) for b in self.briefings]
                inputs += [Input("driver", t) for t in self.user_inbox]
                inputs += [Input("worker", w) for w in self.worker_inbox]  # mention if relevant
                self.notes, self.user_inbox, self.worker_inbox, self.briefings = [], [], [], []
                self._gen = asyncio.create_task(self._speak(inputs))
            elif self.worker_inbox and self._good_moment():
                inputs = [Input("note", n) for n in self.notes]
                inputs += [Input("worker", w) for w in self.worker_inbox]
                self.notes, self.worker_inbox = [], []
                self.last_unprompted = self.clock()
                self._gen = asyncio.create_task(self._speak(inputs))

    def _good_moment(self) -> bool:
        now = self.clock()
        return (
            self.speaking_id is None
            and self.user_speaking_since is None
            and now - self.last_activity >= self.policy.settle_s
            and now - self.last_unprompted >= self.policy.min_gap_s
        )

    def _next_check(self) -> float | None:
        """Seconds until something time-based could change, or None to wait for an event."""
        now = self.clock()
        waits = []
        if self.worker_inbox:  # an update can go out once BOTH timers have passed
            waits.append(max(
                self.policy.settle_s - (now - self.last_activity),
                self.policy.min_gap_s - (now - self.last_unprompted),
            ))
        if self.speaking_id is not None:
            waits.append(self.speaking_deadline - now)
        if self.user_speaking_since is not None:
            waits.append(self.policy.max_user_speech_s - (now - self.user_speaking_since))
        return max(0.01, min(waits)) if waits else None

    def _expire_stale_states(self) -> None:
        now = self.clock()
        if self.speaking_id is not None and now > self.speaking_deadline:
            self.speaking_id = None
        if self.user_speaking_since is not None and now - self.user_speaking_since > self.policy.max_user_speech_s:
            self.user_speaking_since = None

    async def _speak(self, inputs: list[Input]) -> None:
        utt = next(self._ids)
        self.sentences[utt] = []
        splitter = SentenceSplitter()
        await self._set_state("thinking")
        cancelled = False
        try:
            async for chunk in self.brain.respond(inputs):
                for sentence in splitter.feed(chunk):
                    await self._say(utt, sentence)
            for sentence in splitter.flush():
                await self._say(utt, sentence)
        except asyncio.CancelledError:
            cancelled = True
            raise
        finally:
            said = self.sentences.get(utt, [])
            if said and not cancelled:
                await self.publish({"type": "say_end", "utterance_id": utt, "count": len(said)})
            if said:
                text = " ".join(said) + (" (interrupted)" if cancelled else "")
                await self.publish({"type": "transcript", "who": "codriver", "text": text})
            elif self.speaking_id is None and self.user_speaking_since is None:
                await self._set_state("idle")
            self._wake.set()

    async def _say(self, utt: int, sentence: str) -> None:
        if not self.sentences[utt]:
            self.speaking_id = utt
            await self._set_state("speaking")
        self.sentences[utt].append(sentence)
        self.speaking_deadline = self.clock() + self.policy.max_speech_s
        self.last_activity = self.clock()
        await self.publish({
            "type": "say", "utterance_id": utt,
            "seq": len(self.sentences[utt]) - 1, "text": sentence,
        })

    async def _interrupted(self, utt: int, heard: int | None) -> None:
        said = self.sentences.get(utt, [])
        self.speaking_id = None
        await self.publish({"type": "speech_cancel", "utterance_id": utt})
        if heard is None or heard < len(said):
            got = " ".join(said[: heard or 0]) if heard is not None else "(unknown)"
            self.notes.append(f'You were interrupted. The driver only heard: "{got}"')

    async def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            await self.publish({"type": "codriver_state", "state": state})
