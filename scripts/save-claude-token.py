#!/usr/bin/env python3
"""Make a long-lived Claude Code token for the bridge and save it, without showing it.

Usage:  scripts/save-claude-token.py [token file]

Runs `claude setup-token` in a pseudo-terminal, so you approve the sign-in in your browser as
usual. The token it prints is hidden on screen and written to a private file (mode 600,
default ~/.config/car-bridge/claude-oauth-token). scripts/run.sh reads that file and hands the
token to Claude Code as CLAUDE_CODE_OAUTH_TOKEN, so the worker keeps running after a normal
`claude auth login` expires. The token never appears in argv, logs or the terminal.
"""

from __future__ import annotations

import os
import pty
import re
import select
import subprocess
import sys
import termios
import tty
from pathlib import Path

DEFAULT_FILE = Path.home() / ".config" / "car-bridge" / "claude-oauth-token"
TOKEN = re.compile(rb"sk-ant-oat[0-9A-Za-z_\-]{20,}")
# The end of the screen output that could be the start of a token still arriving.
PARTIAL = re.compile(rb"s(k(-(a(n(t(-(o(a(t[0-9A-Za-z_\-]*)?)?)?)?)?)?)?)?)?$")
HIDDEN = b"sk-ant-oat... (hidden, saved to the token file)"


def run_setup_token() -> list[bytes]:
    found: list[bytes] = []
    pending = b""

    def show(final: bool) -> None:
        nonlocal pending
        out, keep = pending, b""
        if not final:
            m = PARTIAL.search(out)
            if m:
                out, keep = out[: m.start()], out[m.start():]
        found.extend(TOKEN.findall(out))
        os.write(sys.stdout.fileno(), TOKEN.sub(HIDDEN, out))
        pending = keep

    pid, fd = pty.fork()
    if pid == 0:
        os.execvp("claude", ["claude", "setup-token"])

    # A very wide pseudo-terminal, so the token is never wrapped across lines.
    import fcntl
    import struct

    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 1000, 0, 0))

    stdin = sys.stdin.fileno()
    saved = termios.tcgetattr(stdin) if os.isatty(stdin) else None
    try:
        if saved:
            tty.setraw(stdin)
        while True:
            ready, _, _ = select.select([fd, stdin] if saved else [fd], [], [], 0.2)
            if fd in ready:
                try:
                    data = os.read(fd, 4096)
                except OSError:
                    break
                if not data:
                    break
                pending += data
                show(final=False)
            elif pending:
                show(final=False)
            if saved and stdin in ready:
                os.write(fd, os.read(stdin, 1024))
        show(final=True)
    finally:
        if saved:
            termios.tcsetattr(stdin, termios.TCSADRAIN, saved)
        os.waitpid(pid, 0)
    return found


def works(token: str) -> bool:
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    try:
        result = subprocess.run(
            ["claude", "-p", "Reply with the single word ok"],
            env=env, cwd="/", capture_output=True, text=True, timeout=120,
        )
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0 and "ok" in result.stdout.lower()


def main() -> int:
    target = Path(sys.argv[1]).expanduser() if len(sys.argv) > 1 else DEFAULT_FILE
    tokens = run_setup_token()
    print()
    if not tokens:
        print("No token was printed, so nothing was saved. Run this again to retry.")
        return 1
    token = max(tokens, key=len).decode()
    print("Checking the token with one tiny request...")
    if not works(token):
        print("Claude Code did not accept the token, so nothing was saved.")
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(target.parent, 0o700)
    tmp = target.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(token + "\n")
    os.replace(tmp, target)
    print(f"Saved. The token works and is in {target} (only you can read it).")
    print("Restart the bridge to use it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
