"""Answers one question for OPA: is the kill switch engaged right now? (B49, B151)

OPA used to watch the state file. The file is written on the Mac and read inside Colima's
VM, and a file event doesn't reliably cross that boundary, so OPA could have gone on using an
old answer. This reads the file afresh for every request instead. Anything but an explicit
`false` is engaged, and OPA treats no answer at all as engaged too.

Envoy asks as well, every second, to close tunnels that are already open (B242). It compares the
answer with render.SWITCH_OFF byte for byte, so change the two together.

Standard library only: it runs in the plain, pinned Python image with nothing installed.
"""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATE = Path(os.environ.get("KILLSWITCH_FILE", "/state/killswitch/data.json"))
PORT = 8090


def engaged(path: Path = STATE) -> bool:
    try:
        return json.loads(path.read_text())["engaged"] is not False
    except (OSError, ValueError, KeyError, TypeError):
        return True


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
        body = json.dumps({"engaged": engaged()}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass  # one line per request would drown the log


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()  # noqa: S104 - internal network only
