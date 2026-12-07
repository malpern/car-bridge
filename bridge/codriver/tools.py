"""What the co-driver can do with the worker. Both brains use these."""

from __future__ import annotations

from pathlib import Path

from .. import review
from ..approvals import ApprovalQueue
from ..worker import Worker

MAX_DIFF_CHARS = 15_000


class CoDriverTools:
    def __init__(self, worker: Worker, approvals: ApprovalQueue, worktree: Path) -> None:
        self.worker = worker
        self.approvals = approvals
        self.worktree = worktree

    async def start_coding_task(self, instructions: str) -> str:
        if self.worker.start(instructions):
            return "Started. You'll get a <worker_update> when Claude Code finishes."
        return "Not started: Claude Code is still busy with: " + self.worker.task_text

    async def check_progress(self) -> str:
        return self.worker.status_text()

    async def stop_coding_task(self) -> str:
        return "Stopping Claude Code." if await self.worker.stop() else "Nothing is running."

    async def describe_changes(self) -> str:
        try:
            data = await review.changes(self.worktree)
        except RuntimeError as exc:
            return f"Couldn't read git: {exc}"
        patch = data["patch"][:MAX_DIFF_CHARS]
        cut = "\n(diff truncated)" if len(data["patch"]) > MAX_DIFF_CHARS else ""
        return (
            f"Branch: {data['branch']}\nRecent commits:\n{data['log']}\n"
            f"Uncommitted changes:\n{data['stat'] or 'none'}\n{patch}{cut}"
        )

    async def list_waiting_approvals(self) -> str:
        items = self.approvals.pending()
        if not items:
            return "Nothing is waiting for approval."
        return "\n".join(f"- {a.summary}: {a.detail}" for a in items)

    async def call(self, name: str, args: dict) -> str:
        """Run a tool by name with already-validated arguments."""
        if name == "start_coding_task":
            return await self.start_coding_task(args["instructions"])
        if name == "check_progress":
            return await self.check_progress()
        if name == "stop_coding_task":
            return await self.stop_coding_task()
        if name == "describe_changes":
            return await self.describe_changes()
        if name == "list_waiting_approvals":
            return await self.list_waiting_approvals()
        raise KeyError(name)


def _schema(properties: dict | None = None) -> dict:
    properties = properties or {}
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


TOOL_DEFS = [
    {
        "name": "start_coding_task",
        "description": (
            "Hand a coding task to Claude Code, which works in the KeyPath git worktree on the "
            "driver's Mac: it reads code, edits files, builds and runs tests, but never pushes. "
            "Returns immediately; a <worker_update> arrives when it finishes. Claude Code cannot "
            "hear this conversation and keeps its own memory of earlier tasks, so write complete, "
            "specific instructions, including what the driver said and any decisions made."
        ),
        "input_schema": _schema({"instructions": {"type": "string"}}),
    },
    {
        "name": "check_progress",
        "description": "What Claude Code is doing right now, its recent steps, or its last result.",
        "input_schema": _schema(),
    },
    {
        "name": "stop_coding_task",
        "description": "Interrupt Claude Code's current task.",
        "input_schema": _schema(),
    },
    {
        "name": "describe_changes",
        "description": (
            "The worktree's branch, recent commits and the current diff. Use it to answer "
            "questions about what changed. Explain it in plain spoken words; never read code aloud."
        ),
        "input_schema": _schema(),
    },
    {
        "name": "list_waiting_approvals",
        "description": (
            "Actions Claude Code held back for the driver to approve on the car screen while parked."
        ),
        "input_schema": _schema(),
    },
]

for _tool in TOOL_DEFS:
    _tool["strict"] = True
    _tool["eager_input_streaming"] = True
