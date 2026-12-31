"""Set up the one sign-in on the Mac (B365): the password, three keys and the address.

    python -m agent_platform.pages.front_door --dir /Users/platform/data/front-door --address hub.tail1234.ts.net

It asks for the password twice and keeps only a scrypt hash, in the form Authelia reads. Run again
to change the password. The three keys are made once and kept. Nothing here leaves the Mac.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import os
import secrets
from pathlib import Path

from agent_platform.pages import APP_ADDRESS

LEAST, MOST = 12, 200
USER = "owner"
LN, R, P = 16, 8, 1  # 64 MB for each try


def hashed(password: str) -> str:
    def plain(data: bytes) -> str:
        return base64.b64encode(data).decode().rstrip("=")

    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**LN, r=R, p=P, maxmem=128 * 1024 * 1024, dklen=32)
    return f"$scrypt$ln={LN},r={R},p={P}${plain(salt)}${plain(key)}"


def _put(path: Path, text: str) -> None:
    fresh = path.with_name(path.name + ".new")
    fresh.unlink(missing_ok=True)
    with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        file.write(text)
    fresh.replace(path)


def write(folder: Path, address: str, password: str) -> None:
    if not APP_ADDRESS.fullmatch(address):
        raise ValueError("the address should be the Mac's full Tailscale name, such as hub7.tail1234.ts.net")
    if not LEAST <= len(password) <= MOST:
        raise ValueError(f"use {LEAST} to {MOST} characters")
    store = folder / "secrets"
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in ("session", "storage", "reset"):
        if not (store / name).exists():
            _put(store / name, secrets.token_hex(32))
    # Authelia wants an email for each user. Nothing is ever sent to it.
    _put(store / "users.yml", f"users:\n  {USER}:\n    displayname: 'Owner'\n    email: '{USER}@localhost'\n"
                              f"    password: '{hashed(password)}'\n")
    _put(folder / "address", address)


def main() -> None:
    parser = argparse.ArgumentParser(prog="agent_platform.pages.front_door")
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--address", required=True)
    args = parser.parse_args()
    password = getpass.getpass(f"New password for the one sign-in, {LEAST} characters or more (nothing shows as you type): ")
    if password != getpass.getpass("The same again: "):
        raise SystemExit("Those were different. Nothing was changed.")
    try:
        write(args.dir, args.address, password)
    except ValueError as e:
        raise SystemExit(f"Nothing was changed: {e}.") from None
    print(f"PASS  set for https://{args.address}  Your user name is: {USER}")
    print("Now run the install again. It starts the sign-in.")


if __name__ == "__main__":
    main()
