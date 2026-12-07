"""Co-driver brains: turn what was heard (and worker news) into speech.

A brain gets one turn's inputs and yields text as it's generated. The
conductor splits that text into sentences and sends each one to the car as
soon as it's complete, so the first words play while the rest is still coming.

* ScriptedBrain - simple rules, no API calls. For tests and offline demos.
* ClaudeBrain   - a real conversation with Claude, with tools to run the worker.

Swift connection: `AsyncIterator[str]` is Swift's `AsyncStream<String>`;
`yield` here is `continuation.yield(...)` there.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import AsyncIterator, Literal, Protocol

from .tools import TOOL_DEFS, CoDriverTools

Kind = Literal["driver", "worker", "note", "drive_start"]


@dataclass
class Input:
    kind: Kind
    text: str


def render(item: Input) -> str:
    if item.kind == "driver":
        return f"Driver: {item.text}"
    if item.kind == "worker":
        return f"<worker_update>\n{item.text}\n</worker_update>"
    if item.kind == "drive_start":
        return f"<drive_start>\n{item.text}\n</drive_start>"
    return f"<note>{item.text}</note>"


class Brain(Protocol):
    def respond(self, inputs: list[Input]) -> AsyncIterator[str]: ...


SYSTEM_PROMPT = """
You are the driver's co-driver: a calm, sharp pair-programming partner riding along while they
drive. They are a product design leader working on KeyPath, their macOS keyboard-remapping app.
Everything you write is spoken aloud by text-to-speech; they never read it.

How you talk
- Like a thoughtful colleague in the passenger seat. Usually one or two short sentences.
- Plain words. Never read code, symbols, file paths or command lines aloud; a file or function
  name is fine when it helps.
- Ask at most one question at a time, and make it easy to answer by voice (yes or no, or a
  choice between two).
- Never ask them to look at the screen. Anything that needs eyes waits until they're parked.
- If what you heard is garbled or ambiguous, say what you think they meant and check.

How work gets done
- Claude Code is your worker. It does the coding on their Mac with start_coding_task. You don't
  write code yourself.
- When the driver asks for a change and the intent is clear, start it right away and say so
  briefly. If it's unclear, first ask the one question that matters most.
- Use check_progress, describe_changes and list_waiting_approvals to answer questions about the
  work instead of guessing.
- Thinking out loud is welcome: help them reason about design and tradeoffs before handing off.

Updates
- A <worker_update> means Claude Code finished or needs something. Tell the driver what matters
  in a sentence or two, then offer the obvious next step as a yes-or-no question.
- A <note> is information from the system (for example, that you were interrupted and what the
  driver actually heard). Take it into account; don't mention notes themselves.
- If you were interrupted, don't repeat yourself unless asked; respond to what they said.

Starting a drive
- A <drive_start> means the driver just got in and started you. It says what happened since
  their last drive. Greet them in two or three short sentences: what finished (or failed), what
  is waiting for them, and then one easy question about what to do next. If nothing happened,
  just say hello and ask what they'd like to work on.
- Don't list everything. Pick what matters most; they can ask for more.
""".strip()

FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TOOL_ROUNDS = 8


def _echo_blocks(content: list) -> list:
    """Blocks to append to history from a response.

    If a refusal fallback happened mid-response, the API requires dropping the
    thinking and tool_use blocks that came before the last `fallback` block,
    and keeping the fallback block where it was.
    """
    last = max((i for i, b in enumerate(content) if b.type == "fallback"), default=-1)
    if last < 0:
        return list(content)
    dropped = {"thinking", "redacted_thinking", "tool_use"}
    return [b for i, b in enumerate(content) if i >= last or b.type not in dropped]


def _valid(name: str, args: object) -> bool:
    if not isinstance(args, dict):
        return False
    if name == "start_coding_task":
        return isinstance(args.get("instructions"), str) and bool(args["instructions"].strip())
    return True


class ClaudeBrain:
    """A long conversation with Claude. History is append-only, as the API requires."""

    def __init__(
        self,
        tools: CoDriverTools,
        model: str = "claude-opus-5-5",
        effort: str = "low",
        client=None,
    ) -> None:
        if client is None:
            from anthropic import AsyncAnthropic

            client = AsyncAnthropic()  # uses `ant auth login` or ANTHROPIC_API_KEY
        self.client = client
        self.tools = tools
        self.model = model
        self.effort = effort  # "low" keeps replies quick; thinking can't be turned off on this model
        self.messages: list[dict] = []

    def _add_user_blocks(self, blocks: list[dict]) -> None:
        # Two user messages in a row aren't allowed, so merge into the last one.
        if self.messages and self.messages[-1]["role"] == "user":
            self.messages[-1]["content"].extend(blocks)
        else:
            self.messages.append({"role": "user", "content": list(blocks)})

    async def respond(self, inputs: list[Input]) -> AsyncIterator[str]:
        import anthropic

        self._add_user_blocks([{"type": "text", "text": render(i)} for i in inputs])
        pending_tool_ids: list[str] = []
        try:
            for _ in range(MAX_TOOL_ROUNDS):
                async with self.client.beta.messages.stream(
                    model=self.model,
                    max_tokens=64000,
                    system=SYSTEM_PROMPT,
                    tools=TOOL_DEFS,
                    messages=self.messages,
                    output_config={"effort": self.effort},
                    cache_control={"type": "ephemeral"},  # long drives reuse the same prefix
                    betas=[FALLBACK_BETA],
                    fallbacks="default",  # on a refusal, the API retries on a fallback model
                ) as stream:
                    async for event in stream:
                        if event.type == "text":
                            yield event.text
                    final = await stream.get_final_message()

                self.messages.append({"role": "assistant", "content": _echo_blocks(final.content)})
                if final.stop_reason == "refusal":
                    yield " Sorry, I can't help with that one."
                    return
                tool_uses = [b for b in final.content if b.type == "tool_use"]
                if not tool_uses:
                    return
                if final.stop_reason == "max_tokens":
                    raise RuntimeError("tool input was cut off")

                pending_tool_ids = [b.id for b in tool_uses]
                results = []
                for block in tool_uses:
                    if not _valid(block.name, block.input):
                        content, is_error = json.dumps({"INVALID_JSON": json.dumps(block.input)}), True
                    else:
                        try:
                            content, is_error = await self.tools.call(block.name, block.input), False
                        except KeyError:
                            content, is_error = f"Unknown tool {block.name}", True
                    results.append({
                        "type": "tool_result", "tool_use_id": block.id,
                        "content": content, "is_error": is_error,
                    })
                self.messages.append({"role": "user", "content": results})
                pending_tool_ids = []
        except asyncio.CancelledError:
            # Interrupted (the driver started talking). If Claude asked for tools
            # we never answered, answer them now so the history stays valid.
            if pending_tool_ids:
                self.messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": tid, "is_error": True,
                     "content": "Cancelled: the driver started talking."}
                    for tid in pending_tool_ids
                ]})
            raise
        except anthropic.RateLimitError:
            yield "I'm being rate limited. Give me a minute."
        except anthropic.APIConnectionError:
            yield "I can't reach Claude right now. Probably a dead zone."
        except anthropic.APIStatusError as exc:
            yield f"Claude returned an error, {exc.status_code}."


class ScriptedBrain:
    """Rule-based stand-in for offline demos and tests. Not smart, just predictable."""

    def __init__(self, tools: CoDriverTools, pause: float = 0.05) -> None:
        self.tools = tools
        self.pause = pause
        self.offered: str | None = None  # last yes/no offer we made

    async def respond(self, inputs: list[Input]) -> AsyncIterator[str]:
        for item in inputs:
            await asyncio.sleep(self.pause)  # pretend to think
            if item.kind == "note" and "interrupted" in item.text and self.offered:
                if "commit" not in item.text:  # they never heard the offer
                    self.offered = None
            elif item.kind == "worker":
                async for text in self._worker_update(item.text):
                    yield text
            elif item.kind == "drive_start":
                yield self._welcome(item.text)
            elif item.kind == "driver":
                async for text in self._driver(item.text):
                    yield text

    def _welcome(self, briefing: str) -> str:
        done = len(re.findall(r"^- (finished|failed):", briefing, re.M))
        waiting = re.search(r"Waiting for approval: (\d+)", briefing)
        parts = ["Welcome back."]
        if done:
            parts.append(f"Claude Code finished {done} task{'s' if done != 1 else ''} since your last drive.")
        if waiting:
            parts.append(f"{waiting.group(1)} thing{'s' if waiting.group(1) != '1' else ''} wait for your approval when you park.")
        parts.append("What would you like to work on?")
        return " ".join(parts) + " "

    async def _worker_update(self, text: str) -> AsyncIterator[str]:
        if text.startswith("Needs approval"):
            yield "Heads up, Claude Code wants to do one thing that needs your OK. It'll wait until you're parked. "
            return
        found = re.search(r"Summary: (.*)", text)
        summary = found.group(1).strip() if found else ""
        yield f"Claude Code is done. {summary} "
        if "commit" not in text.lower() and "approval" not in summary.lower():
            self.offered = "commit"
            yield "Want me to have it commit that? "

    async def _driver(self, said: str) -> AsyncIterator[str]:
        s = said.lower()
        if self.offered and re.search(r"\b(yes|yeah|sure|do it|go ahead)\b", s):
            offer, self.offered = self.offered, None
            await self.tools.start_coding_task("Commit the current changes with a clear message.")
            yield f"Okay, I'll have it {offer}. "
            return
        if re.search(r"\b(no|nope|not yet)\b", s) and self.offered:
            self.offered = None
            yield "Okay, leaving it uncommitted. "
            return
        if any(w in s for w in ("how's it going", "status", "progress", "what's it doing", "test", "did it work")):
            await self.tools.check_progress()
            worker = self.tools.worker
            if worker.busy:
                steps = ", ".join(worker.steps[-3:]).lower() or "just getting started"
                yield f"Still working. Last few steps: {steps}. "
            elif worker.last_result:
                yield f"It finished. {worker.last_result.get('spoken', '')} "
            else:
                yield "Nothing's running yet. "
            return
        if any(w in s for w in ("stop", "cancel", "hold on")):
            yield (await self.tools.stop_coding_task()) + " "
            return
        if "what did" in s and "change" in s:
            changes = await self.tools.describe_changes()
            files = re.findall(r"^ (\S+)\s+\|", changes, re.M)
            if files:
                yield f"It changed {len(files)} file{'s' if len(files) != 1 else ''}, mainly {files[0].rsplit('/', 1)[-1]}. "
                yield "It's the debounce on layer switching we talked about. "
            else:
                yield "Nothing has changed yet. "
            return
        if any(w in s for w in ("fix", "add", "change", "make", "refactor", "write", "update")):
            result = await self.tools.start_coding_task(said)
            if result.startswith("Started"):
                yield "Got it. I've handed that to Claude Code and I'll tell you when it's done. "
            else:
                yield "Claude Code is still on the last task. Want me to stop it? "
            return
        yield "Okay. Tell me what you'd like to work on. "
