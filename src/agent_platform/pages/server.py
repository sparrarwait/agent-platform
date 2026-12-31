"""The web service behind the Mac's own pages (decisions B232 and B240).

    python -m agent_platform.pages.server --items items.json --site DIR --state DIR --sign-in DIR --digest DIR \\
        --analyses DIR --learning FILE --outbox DIR --private DIR

It runs in a container of its own that only Envoy can reach, and Envoy publishes it on 127.0.0.1.
It has five doors. A browser treats each port as a separate site, so a page behind one can't read or
change what is behind the other:

- 8300, the roadmap. It needs a sign-in, and takes orders only from its own page.
- 8301, the home page and the learning area. No sign-in, and nothing there accepts an order.
- 8302, the weekly digest. It has a sign-in of its own, because it shows words from other people's
  sites, and all it can do is save a rating (B241).
- 8303, email waiting for your yes. A sign-in of its own, and all it can do is record a yes or no (B347).
- 8304, the one app (B380). It only shows things, and is reached only through the sign-in on 8310.

It uses only Python's standard library, and never fetches anything.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import threading
from html.parser import HTMLParser
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from agent_platform.pages import (
    APP_PORT, APP_ROUTES, DIGEST_PORT, DIGEST_ROUTES, HOME_PORT, HOME_ROUTES, MAIL_PORT, MAIL_ROUTES, ROADMAP_PORT, ROADMAP_ROUTES,
)
from agent_platform.pages.asks import Asks
from agent_platform.pages.digest import Digests
from agent_platform.pages.mail import Mail
from agent_platform.pages.roadmap import Refused, Roadmap, Stale
from agent_platform.pages.signin import IDLE, SignIn, TooMany
from agent_platform.pages.today import Today

WEB = Path(__file__).resolve().parent / "web"
MOST_BODY = 32_768
SAFE = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
    "Permissions-Policy": "camera=(), geolocation=(), microphone=(), payment=(), usb=()",
    "Cache-Control": "no-store",
}
CLOSED = "default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
PAGE_POLICY = f"{CLOSED}; script-src 'self'; style-src 'self'; connect-src 'self'"


class _Scripts(HTMLParser):
    """The scripts written in a page, exactly as a browser would read them."""

    def __init__(self) -> None:
        super().__init__()
        self.scripts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            self.scripts.append("")

    def handle_data(self, data: str) -> None:
        if self.cdata_elem == "script":
            self.scripts[-1] += data


def policy_for(page: str) -> str:
    """Lets a finished page run the script it was built with, and no other."""
    found = _Scripts()
    found.feed(page)
    allowed = " ".join(f"'sha256-{base64.b64encode(hashlib.sha256(s.encode()).digest()).decode()}'" for s in found.scripts)
    return f"{CLOSED}; style-src 'unsafe-inline'; script-src {allowed or chr(39) + 'none' + chr(39)}"


class Handler(BaseHTTPRequestHandler):
    timeout = 15  # seconds, for a caller that stops talking
    server: Door

    def version_string(self) -> str:
        return "pages"

    def log_message(self, format: str, *args: Any) -> None:
        """Nothing: a request line could hold anything, and Envoy counts the requests."""

    def send(self, status: int, body: bytes = b"", kind: str = "text/plain; charset=utf-8",
             policy: str = CLOSED, cookie: str | None = None) -> None:
        self.send_response(status)
        for name, value in {**SAFE, "Content-Security-Policy": policy}.items():
            self.send_header(name, value)
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def say(self, status: int, data: dict[str, Any], cookie: str | None = None) -> None:
        self.send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json", cookie=cookie)

    def only(self, name: str) -> str | None:
        """A header's value, unless it was sent twice: two readers could then disagree about it."""
        values = self.headers.get_all(name, [])
        return values[0] if len(values) == 1 else None

    def answer(self) -> None:
        # The address in the browser must be ours, or another website could point its own name at us.
        if self.only("Host") != f"localhost:{self.server.port}":
            return self.send(HTTPStatus.MISDIRECTED_REQUEST)
        if (self.command, self.path) not in self.server.routes:
            return self.send(HTTPStatus.NOT_FOUND)
        self.server.handle_page(self)

    do_GET = do_POST = answer


class Door(ThreadingHTTPServer):
    daemon_threads = True
    routes: frozenset[tuple[str, str]]

    def __init__(self, port: int, address: str = "0.0.0.0", bind: int | None = None) -> None:
        self.port = port  # what the browser asks for
        super().__init__((address, port if bind is None else bind), Handler)

    def handle_page(self, ask: Handler) -> None:
        raise NotImplementedError

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A caller that went away is not worth a page of log. Anything else is."""
        import sys
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)


class HomeDoor(Door):
    """Two finished pages, read once at the start. There is no way in for an order."""

    routes = frozenset(HOME_ROUTES)

    def __init__(self, site: Path, **where: Any) -> None:
        self.pages = {}
        for path, name in (("/", "home.html"), ("/learning", "learning.html")):
            text = (site / name).read_text()
            self.pages[path] = (text.encode(), policy_for(text))
        super().__init__(HOME_PORT, **where)

    def handle_page(self, ask: Handler) -> None:
        body, policy = self.pages[ask.path]
        ask.send(HTTPStatus.OK, body, "text/html; charset=utf-8", policy)


class AppDoor(Door):
    """The one app (B380). It only shows things. The sign-in in front of it is the front door's (B365)."""

    routes = frozenset(APP_ROUTES)
    files = {"/": ("app.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/app.css": ("app.css", "text/css")}

    def __init__(self, today: Today, **where: Any) -> None:
        self.today = today
        self.loaded = {path: ((WEB / name).read_bytes(), f"{kind}; charset=utf-8") for path, (name, kind) in self.files.items()}
        super().__init__(APP_PORT, **where)

    def handle_page(self, ask: Handler) -> None:
        if ask.path in self.loaded:
            body, kind = self.loaded[ask.path]
            return ask.send(HTTPStatus.OK, body, kind, PAGE_POLICY)
        return ask.say(HTTPStatus.OK, self.today.view())


class SignedInDoor(Door):
    """A page with a sign-in, one thing to read and one kind of order."""

    cookie_name: str  # its own at each door, because a browser sends a cookie to every port
    files: dict[str, tuple[str, str]]

    def __init__(self, port: int, sign_in: SignIn, **where: Any) -> None:
        self.sign_in = sign_in
        self.loaded = {path: ((WEB / name).read_bytes(), f"{kind}; charset=utf-8") for path, (name, kind) in self.files.items()}
        super().__init__(port, **where)

    def view(self) -> dict[str, Any]:
        raise NotImplementedError

    def do(self, ask: Handler, data: dict[str, Any]) -> None:
        raise NotImplementedError

    def token(self, ask: Handler) -> str | None:
        try:
            found = SimpleCookie(ask.only("Cookie") or "").get(self.cookie_name)
        except CookieError:
            return None
        return found.value if found else None

    def body(self, ask: Handler) -> dict[str, Any] | None:
        """The order, if it came from this page. Otherwise it answers for itself, and gives None."""
        if (ask.only("Origin") != f"http://localhost:{self.port}" or ask.only("Content-Type") != "application/json"
                or ask.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
            ask.say(HTTPStatus.FORBIDDEN, {"error": "That didn't come from this page."})
            return None
        length = ask.only("Content-Length") or ""
        if ask.headers.get("Transfer-Encoding") or not re.fullmatch(r"[0-9]{1,7}", length):
            ask.say(HTTPStatus.LENGTH_REQUIRED, {"error": "That isn't a request this page makes."})
            return None
        if int(length) > MOST_BODY:
            ask.say(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "That is too long."})
            return None
        try:
            data = json.loads(ask.rfile.read(int(length)))
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict):
            ask.say(HTTPStatus.BAD_REQUEST, {"error": "That isn't a request this page makes."})
            return None
        return data

    def handle_page(self, ask: Handler) -> None:
        if ask.path in self.loaded:
            body, kind = self.loaded[ask.path]
            return ask.send(HTTPStatus.OK, body, kind, PAGE_POLICY)
        token = self.token(ask)
        if ask.command == "GET":  # the only other page to read
            if not self.sign_in.known(token):
                return ask.say(HTTPStatus.UNAUTHORIZED, {"error": "Sign in first.", "ready": self.sign_in.ready()})
            return ask.say(HTTPStatus.OK, self.view())
        data = self.body(ask)
        if data is None:
            return None
        if ask.path == "/api/sign-in":
            return self.enter(ask, data)
        if not self.sign_in.known(token):
            return ask.say(HTTPStatus.UNAUTHORIZED, {"error": "Sign in first.", "ready": self.sign_in.ready()})
        if ask.path == "/api/sign-out":
            self.sign_in.leave(token)
            return ask.say(HTTPStatus.OK, {}, self.cookie("", 0))
        try:
            return self.do(ask, data)
        except Refused as e:
            return ask.say(HTTPStatus.BAD_REQUEST, {"error": str(e)})

    def enter(self, ask: Handler, data: dict[str, Any]) -> None:
        password = data.get("password")
        try:
            token = self.sign_in.enter(password) if isinstance(password, str) else None
        except TooMany as e:
            return ask.say(HTTPStatus.TOO_MANY_REQUESTS, {"error": f"Too many tries. Wait {e} seconds."})
        if token is None:
            return ask.say(HTTPStatus.UNAUTHORIZED, {"error": "That isn't the password.", "ready": self.sign_in.ready()})
        return ask.say(HTTPStatus.OK, {}, self.cookie(token, IDLE))

    def cookie(self, value: str, seconds: int) -> str:
        # Not marked Secure: Safari would then drop it, because this page is plain HTTP inside one Mac.
        return f"{self.cookie_name}={value}; Path=/api; Max-Age={seconds}; HttpOnly; SameSite=Strict"


class RoadmapDoor(SignedInDoor):
    routes = frozenset(ROADMAP_ROUTES)
    cookie_name = "roadmap"
    files = {"/": ("roadmap.html", "text/html"), "/roadmap.js": ("roadmap.js", "text/javascript"),
             "/roadmap.css": ("roadmap.css", "text/css")}

    def __init__(self, roadmap: Roadmap, sign_in: SignIn, **where: Any) -> None:
        self.roadmap = roadmap
        super().__init__(ROADMAP_PORT, sign_in, **where)

    def view(self) -> dict[str, Any]:
        return self.roadmap.view()

    def do(self, ask: Handler, data: dict[str, Any]) -> None:
        try:
            done = self.roadmap.change(data)
        except Stale as e:
            return ask.say(HTTPStatus.CONFLICT, {"error": str(e), "roadmap": self.view()})
        return ask.say(HTTPStatus.OK, {**done, "roadmap": self.view()})


class DigestDoor(SignedInDoor):
    routes = frozenset(DIGEST_ROUTES)
    cookie_name = "digest"
    files = {"/": ("digest.html", "text/html"), "/digest.js": ("digest.js", "text/javascript"),
             "/style.css": ("roadmap.css", "text/css")}

    def __init__(self, digests: Digests, sign_in: SignIn, **where: Any) -> None:
        self.digests = digests
        super().__init__(DIGEST_PORT, sign_in, **where)

    def view(self) -> dict[str, Any]:
        return self.digests.view()

    def do(self, ask: Handler, data: dict[str, Any]) -> None:
        return ask.say(HTTPStatus.OK, self.digests.rate(data))


class MailDoor(SignedInDoor):
    routes = frozenset(MAIL_ROUTES)
    cookie_name = "mail"
    files = {"/": ("mail.html", "text/html"), "/mail.js": ("mail.js", "text/javascript"),
             "/style.css": ("roadmap.css", "text/css")}

    def __init__(self, mail: Mail, sign_in: SignIn, **where: Any) -> None:
        self.mail = mail
        super().__init__(MAIL_PORT, sign_in, **where)

    def view(self) -> dict[str, Any]:
        return self.mail.view()

    def do(self, ask: Handler, data: dict[str, Any]) -> None:
        return ask.say(HTTPStatus.OK, self.mail.decide(data))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--items", type=Path, required=True, help="roadmap/items.yaml, as JSON")
    parser.add_argument("--site", type=Path, required=True, help="where home.html and learning.html are")
    parser.add_argument("--state", type=Path, required=True, help="the one folder this may write to")
    parser.add_argument("--sign-in", type=Path, required=True, help="where password.json is")
    parser.add_argument("--digest", type=Path, required=True, help="where the finished digests are")
    parser.add_argument("--analyses", type=Path, required=True, help="where the answers about Chris's ideas are")
    parser.add_argument("--learning", type=Path, required=True, help="the learning pages and ideas, as JSON")
    parser.add_argument("--outbox", type=Path, required=True, help="where email drafts wait")
    parser.add_argument("--today", type=Path, required=True, help="where the Mac writes what the Today screen shows")
    parser.add_argument("--private", type=Path, help="your details and the blank form for the Oracle notice")
    args = parser.parse_args()
    password = args.sign_in / "password.json"
    roadmap = Roadmap(json.loads(args.items.read_text()), args.state / "roadmap.json",
                      delivered=args.items.with_name("delivered.json"),
                      epics=json.loads(args.items.with_name("epics.json").read_text()),
                      security=args.items.with_name("security.json"),
                      learning=json.loads(args.learning.read_text()),
                      asks=Asks(args.state / "asks", args.analyses / "analyses.json"))
    digests = Digests(args.digest / "digests.json", args.state / "ratings.json")
    mail = Mail(args.outbox, args.state / "mail-decisions", args.private)
    today = Today(args.today / "status.json", lambda: sum(not d["approved"] for d in mail.view()["drafts"]))
    for door in (HomeDoor(args.site), AppDoor(today), DigestDoor(digests, SignIn(password)), MailDoor(mail, SignIn(password))):
        threading.Thread(target=door.serve_forever, daemon=True).start()
    print("ready", flush=True)
    RoadmapDoor(roadmap, SignIn(password)).serve_forever()


if __name__ == "__main__":
    main()
