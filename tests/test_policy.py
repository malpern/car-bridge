from bridge.agent import split_spoken
from bridge.approvals import ApprovalQueue
from bridge.policy import classify


def test_reads_and_edits_are_allowed():
    assert classify("Read", {"file_path": "x.swift"}) == "allow"
    assert classify("Edit", {"file_path": "x.swift"}) == "allow"


def test_safe_commands_run_unattended():
    assert classify("Bash", {"command": "swift test"}) == "allow"
    assert classify("Bash", {"command": "git diff --stat"}) == "allow"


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
