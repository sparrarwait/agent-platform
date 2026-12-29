"""An agent's way to one outside host: a tunnel through Envoy's egress listener (B49, B51, B160).

Two layers of TLS. The outer one is the agent's own certificate to Envoy, which asks OPA
whether this agent may reach this host. Envoy then opens the tunnel, and the inner one is
ordinary TLS from here to the host itself, checked against its public certificate. So nothing
in between, Envoy and the watchman's proxy included, sees the request or the key in it.

Python can't wrap a TLS socket in TLS, so the inner layer runs over memory buffers.
"""

from __future__ import annotations

import http.client
import io
import socket
import ssl
from collections.abc import Callable

from agent_platform.agents.appliance import ENVOY, SERVER_NAME, ApplianceError, Identity

EGRESS_PORT = 10000
MAX_HEAD = 8192
MAX_ANSWER = 8_000_000
CHUNK = 16_384


class _InnerTLS(io.RawIOBase):
    """TLS to `host` over a socket that is already TLS. Just enough of a socket for http.client."""

    def __init__(self, outer: ssl.SSLSocket, host: str, context: ssl.SSLContext) -> None:
        self._outer = outer
        self._in, self._out = ssl.MemoryBIO(), ssl.MemoryBIO()
        self._tls = context.wrap_bio(self._in, self._out, server_hostname=host)
        self._pump(self._tls.do_handshake)

    def _pump(self, step: Callable[[], object]) -> object:
        """Run one TLS step, moving bytes to and from the outer socket until it finishes."""
        while True:
            try:
                done, result = True, step()
            except ssl.SSLWantReadError:
                done, result = False, None
            if self._out.pending:
                self._outer.sendall(self._out.read())
            if done:
                return result
            data = self._outer.recv(CHUNK)
            if data:
                self._in.write(data)
            else:
                self._in.write_eof()  # the next step then fails if the TLS session wasn't closed

    def sendall(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            view = view[self._pump(lambda: self._tls.write(view)):]  # noqa: B023 - run at once

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: memoryview) -> int:
        try:
            data = self._pump(lambda: self._tls.read(len(buffer)))
        except ssl.SSLZeroReturnError:
            return 0
        buffer[:len(data)] = data
        return len(data)

    def close(self) -> None:
        """Nothing yet. When the answer says "Connection: close", http.client closes its socket
        before it reads the body. `request` closes the real one when it is done."""

    def makefile(self, *_: object, **__: object) -> io.BufferedReader:
        return io.BufferedReader(self)


def _connect(outer: ssl.SSLSocket, host: str, port: int = 443) -> None:
    """Ask Envoy for the tunnel. Raises before anything has been sent to the host."""
    outer.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
    head = b""
    while not head.endswith(b"\r\n\r\n"):  # a byte at a time: what follows belongs to the inner TLS
        byte = outer.recv(1)
        if not byte or len(head) > MAX_HEAD:
            raise ApplianceError(f"no tunnel to {host}: the gateway closed the connection")
        head += byte
    status = head.split(b" ", 2)[1:2]
    if status != [b"200"]:
        code = int(status[0]) if status and status[0].isdigit() else 0
        raise ApplianceError(f"no tunnel to {host}: HTTP {code}", code)


def request(identity: Identity, host: str, method: str, path: str, headers: dict[str, str], body: bytes | None,
            *, timeout: float = 30, port: int = EGRESS_PORT, context: ssl.SSLContext | None = None) -> tuple[int, bytes]:
    """One HTTPS request to `host` through the gateway. Never retried here."""
    # Verified against the public CAs and the host's name.
    inner_context = context or ssl.create_default_context()
    with socket.create_connection((ENVOY, port), timeout) as raw, \
            identity.tls().wrap_socket(raw, server_hostname=SERVER_NAME) as outer:
        _connect(outer, host)
        conn = http.client.HTTPConnection(host, 443, timeout=timeout)
        conn.sock = _InnerTLS(outer, host, inner_context)  # already connected, so it is used as it is
        conn.request(method, path, body=body, headers={**headers, "Connection": "close"})
        response = conn.getresponse()
        answer = response.read(MAX_ANSWER + 1)
        if len(answer) > MAX_ANSWER:
            raise OSError(f"{host}: the answer is too big")
        return response.status, answer
