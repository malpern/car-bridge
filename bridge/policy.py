"""Which tool calls Claude may make on its own, and which wait for you.

The rule of thumb for the car: Claude may read, edit files in the worktree,
build and test. Anything that leaves the Mac (push, network) or destroys work
waits until you are parked and can look at it.

This is deliberately simple string matching, so it is easy to read. It is a
convenience layer, not a sandbox: the real safety nets are (1) Claude works in
a separate git worktree on its own branch and (2) nothing is ever pushed.
"""

from __future__ import annotations

from typing import Literal

Decision = Literal["allow", "ask", "deny"]

# Tools that only look at things.
READ_ONLY_TOOLS = {"Read", "Glob", "Grep", "LS", "TodoWrite", "NotebookRead"}

# Tools that change files. In "acceptEdits" mode Claude Code already allows
# these inside the worktree; we list them so the policy is explicit.
EDIT_TOOLS = {"Edit", "MultiEdit", "Write", "NotebookEdit"}

# Shell commands that are fine to run unattended. Matched as a prefix.
SAFE_BASH_PREFIXES = (
    "git status", "git diff", "git log", "git show", "git branch", "git add", "git commit",
    "ls", "pwd", "cat ", "head ", "tail ", "wc ", "rg ", "grep ",
    "swift build", "swift test", "xcodebuild build", "xcodebuild test", "xcodebuild -list",
    "make test", "make build", "pytest", "python -m pytest",
)

# Shell commands that are never run from the car, even with approval.
NEVER_BASH = (
    "git push", "git branch -D", "git branch -d", "git reset --hard", "git clean", "git checkout -- ", "rm -rf", "sudo ",
    "curl ", "wget ", "ssh ", "scp ", "launchctl ", "defaults write",
)

# Characters that chain or redirect commands. "git status && rm -rf ~" starts
# with a safe prefix, so any of these sends the command to you for review.
SHELL_META = (";", "&&", "||", "|", "`", "$(", ">", "<", "\n")


def classify(tool: str, tool_input: dict) -> Decision:
    if tool in READ_ONLY_TOOLS or tool in EDIT_TOOLS:
        return "allow"

    if tool == "Bash":
        command = str(tool_input.get("command", "")).strip()
        if any(bad in command for bad in NEVER_BASH):
            return "deny"
        if any(meta in command for meta in SHELL_META):
            return "ask"
        if command.startswith(SAFE_BASH_PREFIXES):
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
