#!/usr/bin/env bash
# Create a separate git worktree for car sessions, so Claude never touches
# your main checkout. Usage:  scripts/make-worktree.sh ~/code/KeyPath
set -euo pipefail

repo="${1:?usage: make-worktree.sh /path/to/repo}"
repo="$(cd "$repo" && pwd)"
name="$(basename "$repo")"
branch="car/$(date +%Y-%m-%d)"
target="$(dirname "$repo")/${name}-car"

if [ -d "$target" ]; then
  echo "Worktree already exists: $target"
else
  git -C "$repo" worktree add -b "$branch" "$target"
  echo "Created $target on branch $branch"
fi

echo
echo "Add this to your .env:"
echo "CAR_BRIDGE_WORKTREE=$target"
