from pathlib import Path

import pytest

from bridge.agent import split_spoken
from bridge.approvals import ApprovalQueue
from bridge.policy import classify


@pytest.fixture
def worktree(tmp_path: Path) -> Path:
    tree = tmp_path / "KeyPath-car"
    (tree / "Sources").mkdir(parents=True)
    (tree / "Sources" / "x.swift").write_text("let a = 1\n")
    (tmp_path / "secret.txt").write_text("not for the car\n")
    return tree


def test_reads_and_edits_inside_the_worktree_are_allowed(worktree):
    assert classify("Read", {"file_path": "Sources/x.swift"}, worktree) == "allow"
    assert classify("Read", {"file_path": str(worktree / "Sources/x.swift")}, worktree) == "allow"
    assert classify("Edit", {"file_path": "Sources/x.swift"}, worktree) == "allow"
    assert classify("Write", {"file_path": "Sources/new.swift"}, worktree) == "allow"
    assert classify("Grep", {"pattern": "let", "path": "Sources"}, worktree) == "allow"
    assert classify("Glob", {"pattern": "**/*.swift"}, worktree) == "allow"
    assert classify("LS", {}, worktree) == "allow"


@pytest.mark.parametrize("tool, tool_input", [
    ("Read", {"file_path": "~/.ssh/id_ed25519"}),
    ("Read", {"file_path": "../secret.txt"}),
    ("Read", {"file_path": "/etc/hosts"}),
    ("Write", {"file_path": "~/Library/LaunchAgents/evil.plist"}),
    ("Edit", {"file_path": "../secret.txt"}),
    ("NotebookEdit", {"notebook_path": "/tmp/x.ipynb"}),
    ("Grep", {"pattern": "KEY", "path": "~/.config"}),
    ("Grep", {"pattern": "KEY", "glob": "../**"}),
    ("Glob", {"pattern": "/Users/**/*.pem"}),
    ("Glob", {"pattern": "../../**"}),
    ("LS", {"path": "/"}),
])
def test_files_outside_the_worktree_are_refused(worktree, tool, tool_input):
    assert classify(tool, tool_input, worktree) == "deny"


def test_a_symlink_out_of_the_worktree_is_outside(worktree):
    (worktree / "link").symlink_to(worktree.parent / "secret.txt")
    assert classify("Read", {"file_path": "link"}, worktree) == "deny"


def test_without_a_worktree_file_tools_ask(worktree):
    assert classify("Read", {"file_path": "x.swift"}) == "ask"


def test_safe_commands_run_unattended():
    assert classify("Bash", {"command": "git diff --stat"}) == "allow"
    assert classify("Bash", {"command": "git status"}) == "allow"


def test_builds_and_tests_ask_unless_allowed():
    assert classify("Bash", {"command": "swift test"}) == "ask"
    assert classify("Bash", {"command": "swift test"}, unattended_builds=True) == "allow"


def test_shell_file_reads_go_through_the_read_tool():
    assert classify("Bash", {"command": "cat ~/.ssh/id_ed25519"}) == "ask"
    assert classify("Bash", {"command": "grep -r KEY ~/.config"}) == "ask"


@pytest.mark.parametrize("command", [
    "git diff --no-index ~/.ssh/id_ed25519 /dev/null",
    "git -C ~/dotfiles log",
    "git -c core.pager=sh log",
    "git log --git-dir=/tmp/x",
    'git commit -m "unbalanced',
])
def test_git_options_that_leave_the_repo_ask(command):
    assert classify("Bash", {"command": command}) == "ask"


def test_chained_commands_need_approval_even_with_a_safe_prefix():
    assert classify("Bash", {"command": "git status && echo hi"}) == "ask"
    assert classify("Bash", {"command": "ls; cat secrets"}) == "ask"


def test_dangerous_commands_are_refused():
    assert classify("Bash", {"command": "git push origin main"}) == "deny"
    assert classify("Bash", {"command": "git status && git push"}) == "deny"
    assert classify("Bash", {"command": "rm -rf build"}) == "deny"
    assert classify("Bash", {"command": "git branch -D main"}) == "deny"


def test_unknown_things_need_approval():
    assert classify("Bash", {"command": "brew install ffmpeg"}) == "ask"
    assert classify("WebFetch", {"url": "https://example.com"}) == "ask"


def test_grant_is_single_use_and_ignores_description():
    q = ApprovalQueue()
    item = q.add("Bash", {"command": "swift package update"}, "Update", "swift package update")
    q.resolve(item.id, approved=True)
    asked_again = {"command": "swift package update", "description": "Update deps"}
    assert q.consume_grant("Bash", asked_again) is True
    assert q.consume_grant("Bash", asked_again) is False


def test_duplicate_requests_are_queued_once():
    q = ApprovalQueue()
    a = q.add("Bash", {"command": "make deps"}, "s", "d")
    b = q.add("Bash", {"command": "make deps"}, "s", "d")
    assert a.id == b.id and len(q.pending()) == 1


def test_split_spoken_extracts_the_tag():
    spoken, full = split_spoken("Changed files.\n\n<spoken>Done. Tests pass.</spoken>")
    assert spoken == "Done. Tests pass."
    assert full == "Changed files."


def test_split_spoken_falls_back_to_first_sentence():
    spoken, _ = split_spoken("All good. Here are details.")
    assert spoken == "All good."
