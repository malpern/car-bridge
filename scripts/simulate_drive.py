#!/usr/bin/env python3
"""Run a scripted drive and print the conversation timeline.

Offline (no API calls, fast):
    python scripts/simulate_drive.py docs/drives/commute.txt

With the real co-driver and real Claude Code on your KeyPath worktree:
    python scripts/simulate_drive.py docs/drives/commute.txt \\
        --brain claude --agent claude --worktree ~/code/KeyPath-car --speed 1
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bridge.sim import default_sim_config, load_script, simulate  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("script", type=Path)
    parser.add_argument("--brain", default="scripted", choices=["scripted", "claude"])
    parser.add_argument("--agent", default="fake", choices=["fake", "claude"])
    parser.add_argument("--worktree", type=Path, help="defaults to a throwaway demo repo")
    parser.add_argument("--speed", type=float, default=None,
                        help="time compression; default 20 offline, 1 with real Claude")
    parser.add_argument("--out", type=Path, help="also save the timeline here")
    args = parser.parse_args()

    real = args.brain == "claude" or args.agent == "claude"
    speed = args.speed or (1.0 if real else 20.0)
    worktree = args.worktree.expanduser().resolve() if args.worktree else None
    cfg = default_sim_config(worktree, args.brain, args.agent)

    print(f"Drive: {args.script.name}  brain={args.brain}  worker={args.agent}  speed={speed}x\n")
    log = asyncio.run(simulate(load_script(args.script), cfg, speed))
    if args.out:
        args.out.write_text("\n".join(log) + "\n")
        print(f"\nSaved to {args.out}")


if __name__ == "__main__":
    main()
