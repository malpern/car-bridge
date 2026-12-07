"""Agent backends: the part that does the coding work on the Mac.

Two implementations share the same small interface (a "Protocol"):

* FakeAgent  - pretends to work. Use it to build the UI without spending tokens.
* ClaudeAgent - a real Claude Code session via the Claude Agent SDK.

Swift connection: `AgentBackend(Protocol)` is the same idea as a Swift
`protocol AgentBackend { func runTurn(...) async }`. Any class with matching
methods "conforms", but in Python nothing checks it until you call the method.
"""

from __future__ import annotations

import asyncio
import re
from typing import Awaitable, Callable, Protocol

from .approvals import ApprovalQueue
from .config import Config
from . import policy

# Every event sent to the car is a small dict like {"type": "status", "text": "Running tests"}.
Publish = Callable[[dict], Awaitable[None]]

# Appended to Claude Code's normal system prompt. This is the "narrator":
# instead of a second model call to summarize, Claude writes its own
# speakable summary at the end of every reply.
VOICE_PROMPT = """
Your tasks come from a voice co-driver relaying requests from a driver. The driver can't read
code while driving, so work autonomously in this repository's worktree: read, edit, build and
run tests as needed. Never push, and never touch other directories. If a tool call is denied as
"queued for approval", don't retry it: continue with the rest of the task and mention it at the end.

End EVERY reply with a <spoken>...</spoken> block: at most 2 short sentences, plain words,
no code, no symbols, no file paths (a file name is fine), suitable for text-to-speech.
Say what you did and the single most important thing the driver needs to decide, if any.
""".strip()

SPOKEN_RE = re.compile(r"<spoken>(.*?)</spoken>", re.S | re.I)


def split_spoken(text: str) -> tuple[str, str]:
    """Return (spoken summary, full text without the spoken block)."""
    match = SPOKEN_RE.search(text)
    if match:
        spoken = " ".join(match.group(1).split())
        full = SPOKEN_RE.sub("", text).strip()
        return spoken, full
    # Beginner fallback: no tag, so speak the first sentence (trimmed).
    first = re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0]
    return first[:240], text.strip()


class AgentBackend(Protocol):
    async def start(self) -> None: ...
    async def run_turn(self, prompt: str) -> None: ...
    async def interrupt(self) -> None: ...
    async def stop(self) -> None: ...


class FakeAgent:
    """Simulates a coding session so you can work on the car UI offline."""

    def __init__(self, publish: Publish, approvals: ApprovalQueue, delay: float = 0.6) -> None:
        self.publish = publish
        self.approvals = approvals
        self.delay = delay
        self._cancel = asyncio.Event()

    async def start(self) -> None:
        pass

    async def run_turn(self, prompt: str) -> None:
        self._cancel.clear()
        for step in ["Reading code", "Editing KeyMapper.swift", "Building", "Running tests"]:
            if self._cancel.is_set():
                await self.publish({"type": "reply", "spoken": "Stopped.", "full": "Interrupted."})
                return
            await self.publish({"type": "status", "text": step})
            await asyncio.sleep(self.delay)

        if "push" in prompt.lower() or "approval" in prompt.lower():
            tool_input = {"command": "swift package update"}
            item = self.approvals.add("Bash", tool_input, "Update package dependencies", tool_input["command"])
            await self.publish({"type": "approval", "approval": item.public()})

        spoken, detail = self._canned_result(prompt)
        await self.publish({
            "type": "reply",
            "spoken": spoken,
            "full": f"(fake agent) Task: {prompt}\n\n{detail}",
        })

    @staticmethod
    def _canned_result(prompt: str) -> tuple[str, str]:
        p = prompt.lower()
        if "commit" in p:
            return ("Committed it as one change on the car branch.",
                    "Created commit `Debounce rapid layer switches`.")
        if "dependenc" in p or "package" in p:
            return ("The package update is waiting for your approval; nothing else changed.",
                    "`swift package update` needs network access, so it is queued for approval.")
        if "setting" in p:
            return ("I added a debounce setting, defaulting to fifty milliseconds, and the tests pass.",
                    "Added `layerSwitchDebounce` to Preferences with a slider in Settings.")
        return ("I added a fifty millisecond debounce to layer switching, and all 42 tests pass.",
                "Changed `KeyMapper.swift` to ignore repeated layer switches within 50 ms; added a unit test.")

    async def interrupt(self) -> None:
        self._cancel.set()

    async def stop(self) -> None:
        pass


class ClaudeAgent:
    """A long-lived Claude Code session in your KeyPath worktree."""

    def __init__(self, cfg: Config, publish: Publish, approvals: ApprovalQueue) -> None:
        self.cfg = cfg
        self.publish = publish
        self.approvals = approvals
        self._client = None

    async def start(self) -> None:
        # Imported here so the fake agent and the tests work without the SDK installed.
        from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

        options = ClaudeAgentOptions(
            cwd=str(self.cfg.worktree),
            # Edits inside the worktree are auto-approved; everything else goes
            # through _can_use_tool below. Nothing is pre-approved with
            # allowed_tools: that would skip _can_use_tool, which is what keeps
            # reads inside the worktree.
            permission_mode="acceptEdits",
            allowed_tools=[],
            can_use_tool=self._can_use_tool,
            system_prompt={"type": "preset", "preset": "claude_code", "append": VOICE_PROMPT},
            # Load the repo's CLAUDE.md and .claude/settings.json, like Claude Code does.
            setting_sources=["project"],
            model=self.cfg.model or None,
        )
        self._client = ClaudeSDKClient(options=options)
        await self._client.connect()

    async def run_turn(self, prompt: str) -> None:
        from claude_agent_sdk import AssistantMessage, ResultMessage, ToolUseBlock

        assert self._client is not None, "call start() first"
        await self._client.query(prompt)
        async for message in self._client.receive_response():
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, ToolUseBlock):
                        await self.publish({
                            "type": "status",
                            "text": policy.describe(block.name, block.input),
                        })
            elif isinstance(message, ResultMessage):
                if message.is_error:
                    errors = "; ".join(message.errors or []) or message.subtype
                    await self.publish({
                        "type": "reply",
                        "spoken": "Something went wrong. Details are on the parked screen.",
                        "full": f"Error: {errors}",
                        "ok": False,
                    })
                    return
                spoken, full = split_spoken(message.result or "")
                await self.publish({
                    "type": "reply",
                    "spoken": spoken or "Done.",
                    "full": full,
                    "cost_usd": message.total_cost_usd,
                })

    async def _can_use_tool(self, tool: str, tool_input: dict, context):
        from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

        if self.approvals.consume_grant(tool, tool_input):
            return PermissionResultAllow()

        decision = policy.classify(
            tool, tool_input, self.cfg.worktree, unattended_builds=self.cfg.unattended_builds
        )
        if decision == "allow":
            return PermissionResultAllow()
        if decision == "deny":
            return PermissionResultDeny(
                message="Not allowed from the car. Do not retry; continue without it."
            )

        item = self.approvals.add(
            tool, tool_input, policy.describe(tool, tool_input), policy.detail(tool, tool_input)
        )
        await self.publish({"type": "approval", "approval": item.public()})
        return PermissionResultDeny(
            message=(
                "Queued for the driver's approval when they are parked. "
                "Do not retry it now; continue with other work and mention it in your summary."
            )
        )

    async def interrupt(self) -> None:
        if self._client is not None:
            await self._client.interrupt()

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.disconnect()
            self._client = None
