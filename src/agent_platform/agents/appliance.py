"""An agent's only way out: mutual TLS to Envoy, with its own one-hour certificate (B49, B150).

The key is made here, in the container's memory-backed /tmp, and only the public half leaves.
The issuer on the Mac answers with a certificate and the CA to trust, and keeps renewing them;
both are read again before every connection, so a renewal needs no restart.

Calls to the platform services are also signed with the same key (B48).
"""

from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import tempfile
import time
import urllib.parse
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform.agents import trail
from agent_platform.identity.agentcerts import ISSUED, REQUEST
from agent_platform.identity.requests import sign_request

ENVOY = "envoy"
SERVER_NAME = "appliance"  # the name in Envoy's certificate, whatever address it is reached by
MODEL_PORT = 10001
SERVICE_PORT = 10002
BROKER_PORT = 10003
WEB_PORT = 10004
MAX_PAGE = 8_000_000
MAX_ANSWER = 2_000_000
# Too many events in a minute, or a gateway that couldn't reach the Mac. The waits outlast platformd's minute.
BUSY, WAITS = frozenset({429, 503}), (5.0, 20.0, 45.0)


class ApplianceError(Exception):
    """A request that got no usable answer. `status` is 0 when there was no answer at all."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def record_patiently(appliance: Appliance, kind: str, payload: dict[str, Any],
                     sleep: Callable[[float], None] = time.sleep) -> int:
    """Write one event, trying again when the journal is only busy.

    Only for an event that does no harm if it is written twice: a 503 can hide a write that worked.
    """
    for wait in WAITS:
        try:
            return appliance.record(kind, payload)
        except ApplianceError as exc:
            if exc.status not in BUSY:
                raise
        sleep(wait)
    return appliance.record(kind, payload)


class Identity:
    """This run's key, and whatever certificate the issuer has most recently given it."""

    def __init__(self, directory: Path, scratch: Path | None = None) -> None:
        self.issued = directory / "issued" / ISSUED
        self._scratch = Path(tempfile.mkdtemp(prefix="identity-", dir=scratch))
        self.key = ec.generate_private_key(ec.SECP384R1())
        spki = serialization.PublicFormat.SubjectPublicKeyInfo
        self._public = self.key.public_key().public_bytes(serialization.Encoding.PEM, spki)
        request = directory / "request" / REQUEST
        tmp = request.with_name(".tmp-key")
        tmp.write_bytes(self._public)
        os.replace(tmp, request)

    def current(self) -> tuple[x509.Certificate, str]:
        """Our certificate and the CA. Raises until the issuer has answered for this key."""
        try:
            data = json.loads(self.issued.read_text())
            cert, ca = x509.load_pem_x509_certificate(data["certificate"].encode()), data["ca"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ApplianceError(f"no certificate yet: {type(exc).__name__}") from exc
        spki = serialization.PublicFormat.SubjectPublicKeyInfo
        if cert.public_key().public_bytes(serialization.Encoding.PEM, spki) != self._public:
            raise ApplianceError("the certificate is for an earlier run's key")
        if cert.not_valid_after_utc <= datetime.now(UTC):
            raise ApplianceError("the certificate has expired")
        return cert, ca

    def wait(self, seconds: float, sleep: Callable[[float], None] = time.sleep) -> None:
        deadline = time.monotonic() + seconds
        while True:
            try:
                self.current()
                return
            except ApplianceError:
                if time.monotonic() >= deadline:
                    raise
            sleep(1)

    def tls(self) -> ssl.SSLContext:
        cert, ca = self.current()
        pair = self._scratch / "pair.pem"
        fd = os.open(pair, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(cert.public_bytes(serialization.Encoding.PEM))
            fh.write(self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption()))
        context = ssl.create_default_context(cadata=ca)  # today's intermediate and nothing else
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(pair)
        return context


class _Connection(http.client.HTTPSConnection):
    """TLS checked against Envoy's certificate name, not the address used to reach it."""

    def __init__(self, port: int, context: ssl.SSLContext, timeout: float) -> None:
        super().__init__(ENVOY, port, context=context, timeout=timeout)
        self._tls = context

    def connect(self) -> None:
        raw = socket.create_connection((self.host, self.port), self.timeout)
        self.sock = self._tls.wrap_socket(raw, server_hostname=SERVER_NAME)


def web_request(identity: Identity, host: str, path: str, *, timeout: float = 35) -> tuple[int, bytes]:
    """One page, fetched by the gateway (B350). A redirect comes back as it is and isn't followed.

    An ApplianceError means the gateway itself refused: the site isn't listed, the kill switch is
    on, or too much was asked for.
    """
    conn = _Connection(WEB_PORT, identity.tls(), timeout)
    try:
        conn.request("GET", path, headers={"Host": host})
        response = conn.getresponse()
        if response.status in (403, 429) and response.getheader("x-gateway"):
            raise ApplianceError(f"the gateway refused {host}: HTTP {response.status}", response.status)
        answer = response.read(MAX_PAGE + 1)
        if len(answer) > MAX_PAGE:
            raise OSError(f"{host}: the answer is too big")
        return response.status, answer
    finally:
        conn.close()


def broker_request(identity: Identity, method: str, path: str, headers: dict[str, str], body: bytes | None,
                   *, timeout: float = 35) -> tuple[int, bytes]:
    """One Trading 212 demo request for the gateway to check, add the key to and send (B163).

    Never retried here. Waits a little longer than the gateway does, so its answer arrives first.
    An OSError means the outcome is unknown.
    """
    conn = _Connection(BROKER_PORT, identity.tls(), timeout)
    try:
        conn.request(method, path, body=body, headers=headers)
        response = conn.getresponse()
        answer = response.read(MAX_ANSWER + 1)
    except http.client.HTTPException as exc:
        raise OSError(f"no usable answer from the gateway: {type(exc).__name__}") from exc
    finally:
        conn.close()
    if len(answer) > MAX_ANSWER:
        raise OSError("the answer is too big")
    return response.status, answer


def _step(method: str, target: str) -> str:
    """What a call to the gateway does, in a run's trail (B340). The query is never part of it."""
    path = target.split("?")[0]
    if path.endswith(("/tokenize", "/token_counter")):
        return "count tokens"
    if path.startswith("/platform/journal"):
        return "write journal" if method == "POST" else "read journal"
    for start, did in STEPS:
        if path.startswith(start):
            return did
    return "another call"


STEPS = (("/v1/chat", "ask model"), ("/prometheus", "read measurements"), ("/loki", "read logs"),
         ("/alertmanager", "read alerts"), ("/platform/notes", "send note"),
         ("/platform/killswitch", "engage kill switch"))


class Appliance:
    def __init__(self, identity: Identity) -> None:
        self.identity = identity

    def call(self, port: int, method: str, target: str, body: Any = None, *, signed: bool = False,
             timeout: float = 30) -> Any:
        """One request, one JSON answer. Never retried here: the caller knows what is safe to repeat."""
        with trail.step(_step(method, target)):
            return self._call(port, method, target, body, signed=signed, timeout=timeout)

    def _call(self, port: int, method: str, target: str, body: Any, *, signed: bool, timeout: float) -> Any:
        data = b"" if body is None else json.dumps(body).encode()
        headers = {"Accept": "application/json"}
        if data:
            headers["Content-Type"] = "application/json"
        conn = None
        try:
            if signed:
                cert, _ = self.identity.current()
                headers["X-Agent-Signature"] = sign_request(
                    self.identity.key, cert, method, target, data, datetime.now(UTC))
            conn = _Connection(port, self.identity.tls(), timeout)
            conn.request(method, target, body=data or None, headers=headers)
            response = conn.getresponse()
            answer = response.read(MAX_ANSWER + 1)
        except (OSError, http.client.HTTPException) as exc:
            raise ApplianceError(f"{method} {target.split('?')[0]}: {type(exc).__name__}: {exc}") from exc
        finally:
            if conn is not None:
                conn.close()
        if response.status != 200:
            raise ApplianceError(f"{method} {target.split('?')[0]}: HTTP {response.status}", response.status)
        if len(answer) > MAX_ANSWER:
            raise ApplianceError(f"{method} {target.split('?')[0]}: the answer is too big")
        try:
            return json.loads(answer)
        except ValueError as exc:
            raise ApplianceError(f"{method} {target.split('?')[0]}: the answer is not JSON") from exc

    def _get(self, path: str, params: dict[str, Any], *, signed: bool = False) -> Any:
        return self.call(SERVICE_PORT, "GET", f"{path}?{urllib.parse.urlencode(params)}", signed=signed)

    # --- platform services --------------------------------------------------------------------

    def metrics(self, promql: str, at: datetime) -> list[tuple[dict[str, str], float]]:
        """An instant query: each series' labels and value."""
        answer = self._get("/prometheus/api/v1/query", {"query": promql, "time": at.timestamp()})
        try:
            result = answer["data"]["result"]
            if answer["data"]["resultType"] == "scalar":
                return [({}, float(result[1]))]
            return [(r["metric"], float(r["value"][1])) for r in result]
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise ApplianceError("Prometheus gave a strange answer") from exc

    def logs(self, logql: str, start: datetime, end: datetime, limit: int) -> list[tuple[datetime, str]]:
        """The newest matching lines in a time window, oldest first."""
        answer = self._get("/loki/api/v1/query_range", {
            "query": logql, "start": int(start.timestamp() * 1e9), "end": int(end.timestamp() * 1e9),
            "limit": limit, "direction": "backward"})
        try:
            lines = [(int(ns), line) for stream in answer["data"]["result"] for ns, line in stream["values"]]
        except (KeyError, TypeError, ValueError) as exc:
            raise ApplianceError("Loki gave a strange answer") from exc
        return [(datetime.fromtimestamp(ns / 1e9, UTC), line) for ns, line in sorted(lines)[-limit:]]

    def alerts(self) -> list[dict[str, Any]]:
        answer = self._get("/alertmanager/api/v2/alerts",
                           {"active": "true", "silenced": "false", "inhibited": "false"})
        if not isinstance(answer, list) or not all(
                isinstance(a, dict) and isinstance(a.get("labels"), dict) and a["labels"].get("alertname")
                and a.get("startsAt") and a.get("fingerprint") for a in answer):
            raise ApplianceError("Alertmanager gave a strange answer")
        return answer

    def events(self, kind: str, since: datetime, limit: int = 50) -> tuple[list[dict[str, Any]], int]:
        """Journal events of one kind, and how many older ones didn't fit."""
        answer = self._get("/platform/journal/events",
                           {"kind": kind, "since": since.isoformat(), "limit": limit}, signed=True)
        return answer["events"], answer["left_out"]

    def record(self, kind: str, payload: dict[str, Any], timeout: float = 30) -> int:
        return self.call(SERVICE_PORT, "POST", "/platform/journal/events",
                         {"kind": kind, "payload": payload}, signed=True, timeout=timeout)["seq"]

    def note(self, title: str, text: str) -> None:
        self.call(SERVICE_PORT, "POST", "/platform/notes", {"title": title, "text": text}, signed=True)

    def engage_kill_switch(self, alert: str, reason: str) -> dict[str, Any]:
        return self.call(SERVICE_PORT, "POST", "/platform/killswitch/engage",
                         {"alert": alert, "reason": reason}, signed=True)

    # --- models ---------------------------------------------------------------------------------

    def count_tokens(self, model: str, system: str, user: str) -> int:
        """With the model's own tokenizer (B113). An estimate from somewhere else is refused."""
        if model == "local":
            answer = self.call(MODEL_PORT, "POST", "/tokenize", {
                "model": model, "add_generation_prompt": True, "chat_template_kwargs": {"enable_thinking": False},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
            count = answer.get("count")
        else:
            answer = self.call(MODEL_PORT, "POST", "/utils/token_counter?call_endpoint=true", {
                "model": model, "system": system, "messages": [{"role": "user", "content": user}]})
            # LiteLLM falls back to a general tokenizer without failing; only Claude's own counts.
            ok = answer.get("tokenizer_type") == "anthropic_api" and not answer.get("error")
            count = answer.get("total_tokens") if ok else None
        if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
            raise ApplianceError(f"no token count from {model}'s own tokenizer")
        return count

    def chat(self, body: dict[str, Any]) -> dict[str, Any]:
        return self.call(MODEL_PORT, "POST", "/v1/chat/completions", body, timeout=290)
