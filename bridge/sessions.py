"""Staying signed in, and signing the car in from your phone.

Sessions are signed cookies, not a list in memory, so a restart of the bridge
no longer signs the car out. The signing key is derived from a random secret
kept in the state folder (mode 600) *and* from CAR_BRIDGE_TOKEN, so changing
the token, or deleting the secret file, signs every device out.

Pairing lets the car sign in without typing the long token on its touchscreen:

1. The car's login page asks for a pairing and shows a QR code plus a short
   check code.
2. You scan the QR code with a phone that is already signed in (on a phone,
   the password manager fills in the token). The phone shows the same check
   code and asks you to confirm.
3. The car, which has been asking "approved yet?" every two seconds with a
   secret only it knows, gets its session cookie.

Swift connection: `hmac.new(key, msg, sha256)` is CryptoKit's
`HMAC<SHA256>.authenticationCode(for:using:)`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

SESSION_DAYS = 90
REFRESH_AFTER_S = 24 * 3600  # re-issue the cookie at most once a day, so it slides
PAIRING_TTL_S = 300


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def load_or_create_secret(path: Path) -> bytes:
    """A 32-byte secret kept in a private file, created on first use."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        data = path.read_bytes()
        if len(data) >= 32:
            return data
        raise SystemExit(f"{path} is damaged. Delete it to sign every device out and start fresh.")
    with os.fdopen(fd, "wb") as f:
        data = secrets.token_bytes(32)
        f.write(data)
    return data


class SessionSigner:
    def __init__(self, token: str, state_dir: Path | None, max_age_s: int = SESSION_DAYS * 86400) -> None:
        secret = load_or_create_secret(state_dir / "session-key") if state_dir else secrets.token_bytes(32)
        self.key = hmac.new(secret, token.encode(), hashlib.sha256).digest()
        self.max_age_s = max_age_s

    def _sign(self, payload: str) -> str:
        return _b64(hmac.new(self.key, payload.encode(), hashlib.sha256).digest())

    def issue(self, now: float | None = None) -> str:
        issued = int(time.time() if now is None else now)
        payload = f"v1.{issued}.{secrets.token_urlsafe(9)}"
        return f"{payload}.{self._sign(payload)}"

    def issued_at(self, value: str | None, now: float | None = None) -> int | None:
        """When a valid cookie was issued, or None if it isn't valid."""
        if not value or value.count(".") != 3:
            return None
        payload, sig = value.rsplit(".", 1)
        if not hmac.compare_digest(sig, self._sign(payload)):
            return None
        try:
            issued = int(payload.split(".")[1])
        except ValueError:
            return None
        now = time.time() if now is None else now
        if issued > now + 60 or now - issued > self.max_age_s:
            return None
        return issued


@dataclass
class Pairing:
    pair_id: str  # only the car knows this; it claims the session with it
    code: str  # goes in the QR code's address; the phone approves with it
    check: str  # four digits shown on both screens, so you know they match
    created: float
    approved: bool = False


@dataclass
class PairingBook:
    ttl_s: float = PAIRING_TTL_S
    max_live: int = 20
    max_starts_per_10min: int = 30
    items: dict[str, Pairing] = field(default_factory=dict)  # by code
    starts: list[float] = field(default_factory=list)

    def _expire(self, now: float) -> None:
        for code in [c for c, p in self.items.items() if now - p.created > self.ttl_s]:
            del self.items[code]
        self.starts = [t for t in self.starts if now - t < 600]

    def start(self, now: float | None = None) -> Pairing | None:
        """A new pairing request, or None if too many were asked for (someone is poking at it)."""
        now = time.time() if now is None else now
        self._expire(now)
        if len(self.items) >= self.max_live or len(self.starts) >= self.max_starts_per_10min:
            return None
        self.starts.append(now)
        p = Pairing(
            pair_id=secrets.token_urlsafe(32),
            code=secrets.token_urlsafe(12),
            check=f"{secrets.randbelow(10000):04d}",
            created=now,
        )
        self.items[p.code] = p
        return p

    def by_code(self, code: str, now: float | None = None) -> Pairing | None:
        self._expire(time.time() if now is None else now)
        return self.items.get(code)

    def approve(self, code: str, now: float | None = None) -> bool:
        p = self.by_code(code, now)
        if p is None:
            return False
        p.approved = True
        return True

    def status(self, pair_id: str, now: float | None = None) -> str:
        """"pending", "approved" (and forgotten: it can be claimed once) or "expired"."""
        self._expire(time.time() if now is None else now)
        for code, p in self.items.items():
            if hmac.compare_digest(p.pair_id, pair_id):
                if p.approved:
                    del self.items[code]
                    return "approved"
                return "pending"
        return "expired"
