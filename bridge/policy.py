"""Which tool calls Claude may make on its own, and which wait for you.

The rule of thumb for the car: Claude may read, edit files in the worktree,
build and test. Anything that leaves the Mac (push, network) or destroys work
waits until you are parked and can look at it.

Files: Claude may read and edit only inside the worktree. Anything outside it
is refused outright, not queued: a refusal can't be approved by mistake, and
approvals are granted by whoever holds the car token.

Shell commands are matched as simple strings, so the rules are easy to read.
That part is a convenience layer, not a sandbox: an approved command can do
anything this Mac account can. The other safety nets are (1) Claude works in a
separate git worktree on its own branch and (2) nothing is ever pushed.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Literal

Decision = Literal["allow", "ask", "deny"]

# Tools that only look at things.
READ_ONLY_TOOLS = {"Read", "Glob", "Grep", "LS", "TodoWrite", "NotebookRead"}

# Tools that change files. In "acceptEdits" mode Claude Code already allows
# these inside the worktree; we list them so the policy is explicit.
EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}

# Which input field holds the path, for tools that touch files.
PATH_FIELDS = {
    "Read": "file_path", "Edit": "file_path", "MultiEdit": "file_path", "Write": "file_path",
    "NotebookRead": "notebook_path", "NotebookEdit": "notebook_path",
    "Glob": "path", "Grep": "path", "LS": "path",
}

# Shell commands that are fine to run unattended. Matched as a prefix. Reading
# files is left to the Read and Grep tools, which are kept inside the worktree;
# `cat ~/.ssh/...` would not be.
SAFE_BASH_PREFIXES = (
    "git status", "git diff", "git log", "git show", "git branch", "git add", "git commit",
    "pwd",
)

# Builds and tests run code from the worktree, which Claude can edit, so a test
# can do anything this Mac account can. Unattended only with
# CAR_BRIDGE_UNATTENDED_BUILDS=1; otherwise they wait for your approval.
BUILD_BASH_PREFIXES = (
    "swift build", "swift test", "xcodebuild build", "xcodebuild test", "xcodebuild -list",
    "make test", "make build", "pytest", "python -m pytest",
)

# Git options that reach outside the repository or change git's configuration,
# e.g. `git diff --no-index ~/.ssh/id_ed25519 /dev/null` prints any file.
GIT_ESCAPE_FLAGS = {"--no-index", "-C", "-c", "--git-dir", "--work-tree", "--exec-path", "--ext-diff"}

# Shell commands that are never run from the car, even with approval.
NEVER_BASH = (
    "git push", "git branch -D", "git branch -d", "git reset --hard", "git clean", "git checkout -- ", "rm -rf", "sudo ",
    "curl ", "wget ", "ssh ", "scp ", "launchctl ", "defaults write",
)

# Characters that chain or redirect commands. "git status && rm -rf ~" starts
# with a safe prefix, so any of these sends the command to you for review.
SHELL_META = (";", "&&", "||", "|", "`", "$(", ">", "<", "\n")


def inside(path: str, worktree: Path) -> bool:
    """True if `path` (absolute, ~, or relative to the worktree) is in the worktree.

    Symlinks are followed, so a link inside the worktree that points out of it
    counts as outside.
    """
    root = worktree.resolve()
    target = Path(path).expanduser()
    if not target.is_absolute():
        target = root / target
    return target.resolve().is_relative_to(root)


def _leaves(pattern: str) -> bool:
    """True if a glob pattern points outside wherever it is applied."""
    return pattern.startswith(("/", "~")) or ".." in Path(pattern).parts


def _uses_git_escape(command: str) -> bool:
    try:
        words = shlex.split(command)
    except ValueError:
        return True  # unbalanced quotes: let the driver look at it
    return any(w in GIT_ESCAPE_FLAGS or w.startswith(("--git-dir=", "--work-tree=")) for w in words)


def classify(
    tool: str, tool_input: dict, worktree: Path | None = None, unattended_builds: bool = False
) -> Decision:
    if tool in PATH_FIELDS:
        if worktree is None:
            return "ask"
        path = str(tool_input.get(PATH_FIELDS[tool]) or ".")
        # Glob's pattern and Grep's file filter are paths too, e.g. "/Users/**".
        # (Grep's own "pattern" is a regex, not a path.)
        filter_field = {"Glob": "pattern", "Grep": "glob"}.get(tool)
        if filter_field and _leaves(str(tool_input.get(filter_field) or "")):
            return "deny"
        if not inside(path, worktree):
            return "deny"
        return "allow"

    if tool == "Bash":
        command = str(tool_input.get("command", "")).strip()
        if any(bad in command for bad in NEVER_BASH):
            return "deny"
        if any(meta in command for meta in SHELL_META):
            return "ask"
        if command.startswith("git") and _uses_git_escape(command):
            return "ask"
        if command.startswith(SAFE_BASH_PREFIXES):
            return "allow"
        if unattended_builds and command.startswith(BUILD_BASH_PREFIXES):
            return "allow"
        return "ask"

    # Web access, MCP tools, sub-agents and anything new: ask.
    return "ask"


def describe(tool: str, tool_input: dict) -> str:
    """A short, speakable description of a tool call (no code, no long paths)."""
    if tool == "Bash":
        command = str(tool_input.get("command", ""))
        if "test" in command:
            return "Running tests"
        if "build" in command:
            return "Building"
        if command.startswith("git"):
            return "Checking git"
        return "Running a command"
    if tool in EDIT_TOOLS:
        name = str(tool_input.get("file_path", "a file")).rsplit("/", 1)[-1]
        return f"Editing {name}"
    if tool in {"Read", "Glob", "Grep", "LS"}:
        return "Reading code"
    if tool == "Task":
        return "Delegating to a helper"
    return f"Using {tool}"


def detail(tool: str, tool_input: dict) -> str:
    """The full detail shown on the parked screen."""
    if tool == "Bash":
        return str(tool_input.get("command", ""))
    return ", ".join(f"{k}={v!r}"[:200] for k, v in tool_input.items())
