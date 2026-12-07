"""A small diary of drives and finished tasks, kept across restarts.

It answers two questions:

* "Welcome back": what happened since the last drive started?
* "You're parked": what happened during this drive?

Stored as one JSON object per line in the state folder (mode 600). Without a
state folder (tests, demos) it lives in memory only.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

KEEP = 500  # entries kept in the file


class Journal:
    def __init__(self, state_dir: Path | None) -> None:
        self.path = state_dir / "journal.jsonl" if state_dir else None
        self.entries: list[dict] = []
        if self.path and self.path.exists():
            for line in self.path.read_text().splitlines():
                try:
                    self.entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue  # a half-written last line after a crash
            self.entries = self.entries[-KEEP:]

    def add(self, entry: dict) -> None:
        entry = {"ts": time.time(), **entry}
        self.entries.append(entry)
        if len(self.entries) > KEEP * 2:
            self.entries = self.entries[-KEEP:]
            self._rewrite()
        elif self.path:
            self._append(entry)

    def _append(self, entry: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(json.dumps(entry) + "\n")

    def _rewrite(self) -> None:
        if not self.path:
            return
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.writelines(json.dumps(e) + "\n" for e in self.entries)
        os.replace(tmp, self.path)

    def last_drive_start(self) -> float | None:
        for e in reversed(self.entries):
            if e.get("type") == "drive_start":
                return e["ts"]
        return None

    def tasks_since(self, ts: float | None) -> list[dict]:
        return [e for e in self.entries if e.get("type") == "task_done" and (ts is None or e["ts"] >= ts)]
