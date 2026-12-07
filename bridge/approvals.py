"""The "wait until I'm parked" queue.

Design choice: when Claude wants to do something risky we do NOT make it sit
and wait (you might be driving for 40 minutes). We deny the call right away
with a note telling Claude to carry on with other work, and put the request
in this queue. When you approve it on the parked screen, we grant that exact
call once and ask Claude to go ahead.
"""

from __future__ import annotations

import itertools
import json
import time
from dataclasses import asdict, dataclass, field


@dataclass
class Approval:
    id: int
    tool: str
    summary: str  # short, speakable
    detail: str  # full command, shown only when parked
    tool_input: dict
    created: float = field(default_factory=time.time)
    status: str = "pending"  # pending | approved | denied

    def public(self) -> dict:
        data = asdict(self)
        data.pop("tool_input")
        return data


def _key(tool: str, tool_input: dict) -> str:
    # For shell commands only the command itself matters; Claude may add a
    # different "description" each time it asks.
    if tool == "Bash":
        return "Bash:" + str(tool_input.get("command", "")).strip()
    return tool + ":" + json.dumps(tool_input, sort_keys=True)


class ApprovalQueue:
    def __init__(self) -> None:
        self._items: dict[int, Approval] = {}
        self._ids = itertools.count(1)
        self._grants: set[str] = set()

    def add(self, tool: str, tool_input: dict, summary: str, detail: str) -> Approval:
        # Don't queue the same request twice.
        for item in self._items.values():
            if item.status == "pending" and _key(item.tool, item.tool_input) == _key(tool, tool_input):
                return item
        item = Approval(next(self._ids), tool, summary, detail, tool_input)
        self._items[item.id] = item
        return item

    def pending(self) -> list[Approval]:
        return [a for a in self._items.values() if a.status == "pending"]

    def resolve(self, approval_id: int, approved: bool) -> Approval:
        item = self._items[approval_id]  # KeyError -> 404 in the API
        if item.status != "pending":
            return item
        item.status = "approved" if approved else "denied"
        if approved:
            self._grants.add(_key(item.tool, item.tool_input))
        return item

    def consume_grant(self, tool: str, tool_input: dict) -> bool:
        """True once for a call you approved; the grant is then used up."""
        key = _key(tool, tool_input)
        if key in self._grants:
            self._grants.discard(key)
            return True
        return False
