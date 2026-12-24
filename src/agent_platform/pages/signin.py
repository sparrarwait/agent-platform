"""Signing in to the roadmap and the digest (decisions B232 and B241): one password, and sessions kept
in memory only. Each door has a `SignIn` of its own, so a session at one is no use at the other.

    python -m agent_platform.pages.signin --out password.json     asks for a password, twice

Only a scrypt hash of the password is stored. A restart, or a new password, signs everyone out.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from collections.abc import Callable
from pathlib import Path

LEAST, MOST = 12, 200
N, R, P = 2**14, 8, 5  # 16 MB for each try, inside a 64 MB container
IDLE = 12 * 3600
MOST_SESSIONS = 20
FREE_TRIES, LONGEST_WAIT = 5, 300
_ONE_AT_A_TIME = threading.Lock()  # across every door, because each try takes 16 MB


def _hash(password: str, salt: bytes) -> bytes:
    with _ONE_AT_A_TIME:
        return hashlib.scrypt(password.encode("utf-8", "surrogatepass"), salt=salt, n=N, r=R, p=P, maxmem=64 * 1024 * 1024, dklen=32)


def make(password: str) -> str:
    if not LEAST <= len(password) <= MOST:
        raise ValueError(f"use {LEAST} to {MOST} characters")
    salt = secrets.token_bytes(16)
    return json.dumps({"salt": base64.b64encode(salt).decode(), "hash": base64.b64encode(_hash(password, salt)).decode()})


class TooMany(Exception):
    """Too many wrong passwords. Holds the number of seconds to wait."""


class SignIn:
    def __init__(self, file: Path, clock: Callable[[], float] = time.monotonic) -> None:
        self.file, self.clock = file, clock
        self.lock = threading.Lock()
        self.sessions: dict[bytes, float] = {}
        self.wrong, self.wait_until = 0, 0.0
        self.stored = self._read()

    def _read(self) -> str | None:
        try:
            return self.file.read_text()
        except FileNotFoundError:
            return None

    def _refresh(self) -> None:
        """A new password signs everyone out, with no restart."""
        now = self._read()
        if now != self.stored:
            self.stored, self.wrong, self.wait_until = now, 0, 0.0
            self.sessions.clear()

    def ready(self) -> bool:
        with self.lock:
            self._refresh()
            return self.stored is not None

    def enter(self, password: str) -> str | None:
        """A new session's token, or None for a wrong password. One try at a time, so memory stays small."""
        with self.lock:
            self._refresh()
            now = self.clock()
            if now < self.wait_until:
                raise TooMany(int(self.wait_until - now) + 1)
            if self.stored is None or len(password) > MOST:
                return None
            kept = json.loads(self.stored)
            if not hmac.compare_digest(_hash(password, base64.b64decode(kept["salt"])), base64.b64decode(kept["hash"])):
                self.wrong += 1
                if self.wrong >= FREE_TRIES:
                    self.wait_until = now + min(LONGEST_WAIT, 5 * 2 ** (self.wrong - FREE_TRIES))
                return None
            self.wrong = 0
            self.sessions = {k: seen for k, seen in self.sessions.items() if now - seen < IDLE}
            while len(self.sessions) >= MOST_SESSIONS:
                del self.sessions[min(self.sessions, key=lambda key: self.sessions[key])]
            token = secrets.token_urlsafe(32)
            self.sessions[self._key(token)] = now
            return token

    @staticmethod
    def _key(token: str) -> bytes:
        return hashlib.sha256(token.encode()).digest()

    def known(self, token: str | None) -> bool:
        if not token:
            return False
        with self.lock:
            self._refresh()
            key, now = self._key(token), self.clock()
            if now - self.sessions.get(key, -IDLE) >= IDLE:
                self.sessions.pop(key, None)
                return False
            self.sessions[key] = now
            return True

    def leave(self, token: str | None) -> None:
        with self.lock:
            self.sessions.pop(self._key(token or ""), None)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True)
    out = parser.parse_args().out
    password = getpass.getpass(f"New password for the roadmap and the digest, {LEAST} characters or more (nothing shows as you type): ")
    if password != getpass.getpass("The same again: "):
        raise SystemExit("Those were different. Nothing was changed.")
    try:
        text = make(password)
    except ValueError as e:
        raise SystemExit(f"Nothing was changed: {e}.") from None
    fresh = out.with_suffix(".new")
    fresh.unlink(missing_ok=True)
    with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        file.write(text)
    fresh.replace(out)
    print("PASS  the roadmap password is set. Open http://localhost:8300 and sign in.")


if __name__ == "__main__":
    main()
