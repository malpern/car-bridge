#!/usr/bin/env bash
# Start the bridge with settings from .env.  Usage:  scripts/run.sh
set -euo pipefail
cd "$(dirname "$0")/.."
set -a
# shellcheck disable=SC1091
[ -f .env ] && source .env
set +a

# Optional: read ELEVENLABS_API_KEY from a sops-encrypted dotenv file, so the key
# never sits in .env in plain text. Set CAR_BRIDGE_SECRETS_FILE=/path/to/secrets.env.
# The key is only ever held in this process's environment; it is never printed.
if [ "${CAR_BRIDGE_TTS:-say}" = elevenlabs ] && [ -z "${ELEVENLABS_API_KEY:-}" ] \
  && [ -n "${CAR_BRIDGE_SECRETS_FILE:-}" ]; then
  secrets_file="${CAR_BRIDGE_SECRETS_FILE/#\~/$HOME}"
  # launchd does not tell sops where the age key is, so name the usual place.
  if [ -z "${SOPS_AGE_KEY_FILE:-}" ] && [ -f "$HOME/.config/sops/age/keys.txt" ]; then
    export SOPS_AGE_KEY_FILE="$HOME/.config/sops/age/keys.txt"
  fi
  # Run sops from / so a .sops.yaml in some parent directory cannot interfere.
  key="$(cd / && sops -d --input-type dotenv --output-type dotenv "$secrets_file" 2>/dev/null \
    | sed -n 's/^ELEVENLABS_API_KEY=//p' | head -n 1 || true)"
  if [ -n "$key" ]; then
    export ELEVENLABS_API_KEY="$key"
  else
    echo "car-bridge: could not read ELEVENLABS_API_KEY from $secrets_file; using the macOS voice" >&2
  fi
  unset key
fi

exec python -m bridge.app
