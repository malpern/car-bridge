#!/usr/bin/env bash
# Start the bridge with settings from .env.  Usage:  scripts/run.sh
set -euo pipefail
cd "$(dirname "$0")/.."
set -a
# shellcheck disable=SC1091
[ -f .env ] && source .env
set +a
exec python -m bridge.app
