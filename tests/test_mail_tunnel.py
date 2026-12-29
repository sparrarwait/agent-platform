"""Gmail through the gateway (B346): the gate's own SMTP over a tunnel, against a pretend gateway and server."""

import json
import socket
import ssl
import threading
from contextlib import suppress
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform.agents import tunnel
from agent_platform.agents.appliance import SERVER_NAME
from agent_platform.agents.mailgate import send


def certificate(folder, host):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, host)])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False)
            .sign(key, hashes.SHA256()))
    path = folder / f"{host}.pem"
    path.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return path


def server_tls(pem):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(pem)
    return context


def relay(src, dst):
    with suppress(OSError):
        while data := src.recv(65536):
            dst.sendall(data)
    with suppress(OSError):
        dst.shutdown(socket.SHUT_WR)


def smtp_server(listener, context, got):
    raw, _ = listener.accept()
    with context.wrap_socket(raw, server_side=True) as conn, conn.makefile("rb") as lines:
        conn.sendall(b"220 ready\r\n")
        while line := lines.readline():
            word = line.split()[0].upper()
            got.append(line)
            if word == b"DATA":
                conn.sendall(b"354 go\r\n")
                while (line := lines.readline()) not in (b".\r\n", b""):
                    got.append(line)
                conn.sendall(b"250 kept\r\n")
            elif word == b"EHLO":
                conn.sendall(b"250-hello\r\n250 AUTH PLAIN\r\n")
            else:
                conn.sendall({b"AUTH": b"235 ok\r\n", b"QUIT": b"221 bye\r\n"}.get(word, b"250 ok\r\n"))


@pytest.fixture
def world(tmp_path, monkeypatch):
    gate_pem, mail_pem = certificate(tmp_path, SERVER_NAME), certificate(tmp_path, send.GMAIL)
    gate, mail = socket.create_server(("127.0.0.1", 0)), socket.create_server(("127.0.0.1", 0))
    asked, got = [], []

    def gateway():
        raw, _ = gate.accept()
        conn = server_tls(gate_pem).wrap_socket(raw, server_side=True)
        head = b""
        while not head.endswith(b"\r\n\r\n"):
            head += conn.recv(1)
        asked.append(head.split()[1].decode())
        conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
        up = socket.create_connection(mail.getsockname())
        threading.Thread(target=relay, args=(conn, up), daemon=True).start()
        relay(up, conn)

    threading.Thread(target=gateway, daemon=True).start()
    threading.Thread(target=smtp_server, args=(mail, server_tls(mail_pem), got), daemon=True).start()
    monkeypatch.setattr(tunnel, "ENVOY", "127.0.0.1")
    monkeypatch.setattr(send, "ENVOY", "127.0.0.1")
    monkeypatch.setattr(tunnel, "EGRESS_PORT", gate.getsockname()[1])
    real = ssl.create_default_context
    monkeypatch.setattr(send.ssl, "create_default_context", lambda: real(cafile=str(mail_pem)))
    identity = type("I", (), {"tls": lambda self: real(cafile=str(gate_pem))})()
    (tmp_path / "gmail.json").write_text(json.dumps({"address": "a@example.org", "app_password": "abcdabcdabcdabcd"}))
    yield identity, tmp_path, asked, got
    gate.close()
    mail.close()


def test_gmail_is_reached_through_a_tunnel_on_its_sending_port(world):
    identity, keys, asked, got = world
    send.gmail(identity, keys, "someone@example.org", "A test", "Words.\n.\nMore.")
    assert asked == ["smtp.gmail.com:465"]
    said = b"".join(got)
    assert b"Subject: A test" in said and b"Words." in said and b"More." in said
