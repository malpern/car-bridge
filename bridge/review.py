"""Read-only git views of the worktree for the parked screen."""

from __future__ import annotations

import asyncio
from pathlib import Path

MAX_PATCH_CHARS = 200_000


async def _git(worktree: Path, *args: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", str(worktree), *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(err.decode(errors="replace").strip() or "git failed")
    return out.decode(errors="replace")


async def summary(worktree: Path, since: float | None) -> dict:
    """Branch, a one-line diff stat and the commits made since `since` (a Unix time)."""
    branch = (await _git(worktree, "rev-parse", "--abbrev-ref", "HEAD")).strip()
    stat = (await _git(worktree, "diff", "HEAD", "--shortstat")).strip()
    args = ["log", "--format=%s", "-n", "20"]
    if since is not None:
        args.append(f"--since=@{int(since)}")
    commits = [line for line in (await _git(worktree, *args)).splitlines() if line.strip()]
    return {"branch": branch, "uncommitted": stat, "commits": commits}


async def changes(worktree: Path) -> dict:
    """Uncommitted changes plus this branch's recent commits."""
    branch = (await _git(worktree, "rev-parse", "--abbrev-ref", "HEAD")).strip()
    status = await _git(worktree, "status", "--short")
    stat = await _git(worktree, "diff", "HEAD", "--stat")
    patch = await _git(worktree, "diff", "HEAD")
    log = await _git(worktree, "log", "--oneline", "-n", "10")
    truncated = len(patch) > MAX_PATCH_CHARS
    return {
        "branch": branch,
        "status": status,
        "stat": stat,
        "patch": patch[:MAX_PATCH_CHARS],
        "truncated": truncated,
        "log": log,
    }
