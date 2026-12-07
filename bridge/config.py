"""Settings, read once from environment variables.

Beginner version: plain `os.environ.get(...)` calls collected in a dataclass.
(An advanced version would use pydantic-settings, which validates types for you.)

Swift connection: this dataclass is like a Swift `struct Config` with `let`
properties. `frozen=True` makes the fields read-only, the same as `let`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Config:
    # Shared secret you type into the car's browser once. Long and random.
    token: str
    # The git worktree Claude works in, e.g. ~/code/KeyPath-car (never your main checkout).
    worktree: Path
    # "claude" for the real agent, "fake" for UI development without spending tokens.
    agent: str = "fake"
    # Optional model override; empty means "use Claude Code's default".
    model: str = ""
    # Send cookies only over HTTPS. Turn off only for local http://localhost testing.
    secure_cookies: bool = True
    # The co-driver's brain: "claude" for real conversation, "scripted" for offline demos.
    brain: str = "scripted"
    # Model and effort for the co-driver. Low effort keeps spoken replies quick.
    codriver_model: str = "claude-opus-5-5"
    codriver_effort: str = "low"
    # macOS voice for `say`, e.g. "Ava (Premium)". Empty = system default.
    voice: str = ""
    # Whisper model size for speech-to-text on the Mac ("base.en" is fast, "small.en" is better).
    whisper_model: str = "base.en"
    # Speech out: "say" (macOS voice) or "elevenlabs" (natural; falls back to `say` on any error).
    tts: str = "say"
    # ElevenLabs voice id (default: "River", calm and conversational) and model.
    elevenlabs_voice: str = "SAz9YHcvj6GT2YYXdXww"
    elevenlabs_model: str = "eleven_flash_v2_5"
    # Read from ELEVENLABS_API_KEY. repr=False keeps it out of logs and error messages.
    elevenlabs_api_key: str = field(default="", repr=False)
    # Let builds and tests run without your approval. They run code Claude can
    # edit, so a test can do anything this Mac account can. Off by default.
    unattended_builds: bool = False
    # Where sign-ins and the drive diary are kept. None keeps them in memory only (tests, demos).
    state_dir: Path | None = None

    @classmethod
    def from_env(cls) -> "Config":
        token = os.environ.get("CAR_BRIDGE_TOKEN", "")
        if len(token) < 24:
            raise SystemExit(
                "CAR_BRIDGE_TOKEN must be set to a random string of 24+ characters.\n"
                "Generate one with:  python3 -c 'import secrets; print(secrets.token_urlsafe(32))'"
            )
        worktree = Path(os.environ.get("CAR_BRIDGE_WORKTREE", ".")).expanduser().resolve()
        return cls(
            token=token,
            worktree=worktree,
            agent=os.environ.get("CAR_BRIDGE_AGENT", "fake"),
            model=os.environ.get("CAR_BRIDGE_MODEL", ""),
            secure_cookies=_bool("CAR_BRIDGE_SECURE_COOKIES", True),
            whisper_model=os.environ.get("CAR_BRIDGE_WHISPER_MODEL", "base.en"),
            brain=os.environ.get("CAR_BRIDGE_BRAIN", "scripted"),
            codriver_model=os.environ.get("CAR_BRIDGE_CODRIVER_MODEL", "claude-opus-5-5"),
            codriver_effort=os.environ.get("CAR_BRIDGE_CODRIVER_EFFORT", "low"),
            voice=os.environ.get("CAR_BRIDGE_VOICE", ""),
            tts=os.environ.get("CAR_BRIDGE_TTS", "say"),
            elevenlabs_voice=os.environ.get("CAR_BRIDGE_ELEVENLABS_VOICE", "") or "SAz9YHcvj6GT2YYXdXww",
            elevenlabs_model=os.environ.get("CAR_BRIDGE_ELEVENLABS_MODEL", "") or "eleven_flash_v2_5",
            elevenlabs_api_key=os.environ.get("ELEVENLABS_API_KEY", ""),
            unattended_builds=_bool("CAR_BRIDGE_UNATTENDED_BUILDS", False),
            state_dir=Path(os.environ.get("CAR_BRIDGE_STATE_DIR", "~/.local/state/car-bridge")).expanduser(),
        )
