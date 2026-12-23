"""Tells this Mac's browser how to reach the reporting app (decision B178).

The reporting database only answers through the watchman's proxy (B38). Safari has no proxy
setting of its own, so macOS is given a rule instead: Oracle database addresses go to the
watchman and everything else goes out as it always did. macOS only reads a rule from a web
address, so this serves that one file, to this Mac alone.

    python -m agent_platform.reporting.browser_rule
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer

HOST, PORT = "127.0.0.1", 8765
PATH = "/report.pac"
RULE = """function FindProxyForURL(url, host) {
  return dnsDomainIs(host, ".oraclecloudapps.com") ? "PROXY watchman:3129" : "DIRECT";
}
"""


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def do_GET(self) -> None:
        if self.path != PATH:
            self.send_error(404)
            return
        body = RULE.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ns-proxy-autoconfig")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        """Every page load asks for the rule, so nothing is logged."""


if __name__ == "__main__":
    HTTPServer((HOST, PORT), Handler).serve_forever()
