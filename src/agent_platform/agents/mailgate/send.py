"""Handing one email to Gmail or to Microsoft, through the gateway (decision B346).

Neither way can read a mailbox: Gmail is reached only on its sending port, and the Microsoft
sign-in asks for permission to send and nothing else.

`NotSent` means nothing left. `Unsure` means it may have gone, so nobody may send it again by
itself.
"""

from __future__ import annotations

import base64
import json
import smtplib
import socket
import ssl
import urllib.parse
from collections.abc import Callable
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from agent_platform.agents import tunnel
from agent_platform.agents.appliance import ENVOY, SERVER_NAME, ApplianceError, Identity

GMAIL, GMAIL_PORT = "smtp.gmail.com", 465
LOGIN, GRAPH = "login.microsoftonline.com", "graph.microsoft.com"
TOKEN_PATH = "/consumers/oauth2/v2.0/token"
SCOPE = "https://graph.microsoft.com/Mail.Send offline_access"
Request = Callable[..., tuple[int, bytes]]


class NotSent(Exception):
    pass


class Unsure(Exception):
    pass


class _Tunnelled(smtplib.SMTP):
    """SMTP over our own tunnel, with TLS from the first byte to Gmail itself."""

    def __init__(self, identity: Identity) -> None:
        self._identity = identity
        self._context = ssl.create_default_context()  # checks Gmail's certificate and name
        self._context.minimum_version = ssl.TLSVersion.TLSv1_2
        self._open: list[socket.socket] = []
        super().__init__(local_hostname="localhost", timeout=60)

    def _get_socket(self, host: str, port: int, timeout: float) -> Any:
        raw = socket.create_connection((ENVOY, tunnel.EGRESS_PORT), timeout)
        self._open.append(raw)
        outer = self._identity.tls().wrap_socket(raw, server_hostname=SERVER_NAME)
        self._open.append(outer)
        tunnel._connect(outer, host, port)
        return tunnel._InnerTLS(outer, host, self._context)

    def close(self) -> None:
        super().close()
        while self._open:
            self._open.pop().close()


Attachment = tuple[str, bytes] | None  # a PDF's name and bytes


def _message(sender: str, to: str, subject: str, body: str, attachment: Attachment) -> EmailMessage:
    message = EmailMessage()
    message["From"], message["To"], message["Subject"] = sender, to, subject
    message.set_content(body)
    if attachment:
        message.add_attachment(attachment[1], maintype="application", subtype="pdf", filename=attachment[0])
    return message


def gmail(identity: Identity, keys: Path, to: str, subject: str, body: str, attachment: Attachment = None, *,
          client: Callable[[], smtplib.SMTP] | None = None) -> None:
    account = json.loads((keys / "gmail.json").read_text())
    smtp = client() if client else _Tunnelled(identity)
    handed_over = False
    try:
        code, _ = smtp.connect(GMAIL, GMAIL_PORT)
        if code != 220:
            raise NotSent("Gmail didn't answer")
        smtp.login(account["address"], account["app_password"])
        handed_over = True
        smtp.send_message(_message(account["address"], to, subject, body, attachment))
    except smtplib.SMTPAuthenticationError:
        raise NotSent("Gmail refused the app password") from None
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError) as exc:
        raise NotSent(f"Gmail refused it ({type(exc).__name__})") from None
    except (smtplib.SMTPException, ApplianceError, OSError) as exc:
        raise (Unsure if handed_over else NotSent)(f"the connection to Gmail failed ({type(exc).__name__})") from None
    finally:
        smtp.close()


def _keep(path: Path, data: dict[str, str]) -> None:
    fresh = path.with_suffix(".new")
    fresh.write_text(json.dumps(data))
    fresh.chmod(0o600)
    fresh.replace(path)


def outlook(identity: Identity, keys: Path, to: str, subject: str, body: str, attachment: Attachment = None, *,
            request: Request = tunnel.request) -> None:
    path = keys / "outlook.json"
    account = json.loads(path.read_text())
    form = urllib.parse.urlencode({"grant_type": "refresh_token", "client_id": account["client_id"],
                                   "refresh_token": account["refresh_token"], "scope": SCOPE}).encode()
    try:
        status, answer = request(identity, LOGIN, "POST", TOKEN_PATH,
                                 {"Content-Type": "application/x-www-form-urlencoded"}, form)
        token = json.loads(answer) if status == 200 else {}
    except (ApplianceError, OSError, ValueError) as exc:
        raise NotSent(f"the Microsoft sign-in couldn't be reached ({type(exc).__name__})") from None
    if "access_token" not in token:
        raise NotSent(f"the Microsoft sign-in was refused (HTTP {status}). Sign in again with scripts/mail-account.sh")
    if "refresh_token" in token:  # each use gives a newer one, which keeps the sign-in alive
        _keep(path, {**account, "refresh_token": token["refresh_token"]})
    message = {"subject": subject, "body": {"contentType": "Text", "content": body},
               "toRecipients": [{"emailAddress": {"address": to}}]}
    if attachment:
        message["attachments"] = [{"@odata.type": "#microsoft.graph.fileAttachment", "name": attachment[0],
                                   "contentType": "application/pdf",
                                   "contentBytes": base64.b64encode(attachment[1]).decode()}]
    try:
        status, _ = request(identity, GRAPH, "POST", "/v1.0/me/sendMail",
                            {"Authorization": f"Bearer {token['access_token']}", "Content-Type": "application/json"},
                            json.dumps({"message": message, "saveToSentItems": True}).encode())
    except ApplianceError as exc:  # the gateway refused the tunnel, before anything was sent
        raise NotSent(f"the gateway refused it (HTTP {exc.status})") from None
    except OSError as exc:
        raise Unsure(f"the connection to Microsoft failed ({type(exc).__name__})") from None
    if status != 202:
        raise (NotSent if 400 <= status < 500 else Unsure)(f"Microsoft answered HTTP {status}")


SENDERS: dict[str, Callable[..., None]] = {"gmail": gmail, "outlook": outlook}
