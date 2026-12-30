"""The sandpit's stand-in for the Mac (B419): one container doing three of the Mac's jobs.

- the issuer, with the sandpit's made-up root key instead of the security chip;
- the front desk (platformd), with its own journal, which starts empty. Notes are only printed;
- the models: a fixed answer on the local model's port, for the local model and for Claude.

    python -m agent_platform.sandpit.mac serve     run the three, inside the sandpit
    python -m agent_platform.sandpit.mac report    say how the last attack run went
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from dataclasses import dataclass
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform import platformd
from agent_platform.agents.chaos.attempts import ATTEMPTS
from agent_platform.appliance import render
from agent_platform.host import chaos
from agent_platform.identity import issuerd
from agent_platform.identity import registry as registry_mod
from agent_platform.identity.agentcerts import AgentCertificates
from agent_platform.identity.ca import IdentityError, SoftwareSigner
from agent_platform.journal import Journal

ANSWER = "This is the sandpit's stand-in, not a model."

TRUST = Path("/sandpit/trust")
AGENTS = Path("/sandpit/agents")
ROOT = Path("/sandpit/root")
REGISTRY = Path("/sandpit/config/agents.json")
SWITCH = Path("/sandpit/state/killswitch/data.json")
# A volume inside the virtual machine, so it is never shared with the Mac (B85).
JOURNAL = Path("/sandpit/journal/journal.db")


def reply(path: str) -> dict | None:
    """The fixed answer for each thing the gateway may ask a model."""
    if path == "/tokenize":
        return {"count": 1, "tokens": [1], "max_model_len": 8192}
    if path == "/v1/chat/completions":
        return {"id": "sandpit", "object": "chat.completion", "created": 0, "model": "local",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": ANSWER}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
    if path == "/v1/messages":  # Claude's own form, which LiteLLM speaks to the address it is given
        return {"id": "sandpit", "type": "message", "role": "assistant", "model": "stand-in",
                "content": [{"type": "text", "text": ANSWER}], "stop_reason": "end_turn",
                "usage": {"input_tokens": 1, "output_tokens": 1}}
    return None


class Model(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        answer = reply(self.path.split("?")[0])
        data = json.dumps(answer or {"error": "the stand-in has no answer for that"}).encode()
        self.send_response(200 if answer else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: object) -> None:
        pass


@dataclass
class Issuer(issuerd.Daemon):
    """The live issuer, except that the made-up keys it writes are readable.

    The gateway runs as another user, and there is nothing in these worth keeping private.
    """

    def step(self, now: datetime) -> Path:
        target = super().step(now)
        self.trust_dir.chmod(0o755)
        target.chmod(0o755)
        for path in target.iterdir():
            path.chmod(0o644)
        return target


def load_root(path: Path) -> ec.EllipticCurvePublicKey:
    """The made-up root's public half. The live loader takes only the security chip's kind of key."""
    key = serialization.load_pem_public_key(path.read_bytes())
    if not isinstance(key, ec.EllipticCurvePublicKey):
        raise IdentityError("the sandpit's root must be an EC key")
    return key


def issuer(trust: Path, agents: Path, root: Path, registry: Path) -> Issuer:
    key = serialization.load_pem_private_key((root / "root.key").read_bytes(), password=None)
    return Issuer(
        root=SoftwareSigner(key),
        pinned_root=load_root(root / "root.pub"),
        load_registry=lambda: registry_mod.load(registry),
        trust_dir=trust,
        agents=AgentCertificates(agents),
    )


def _note(title: str, text: str, agent: str, now: datetime) -> None:
    print(f"A note that the live side would send to your phone, from {agent}: {title}: {text}", flush=True)


def serve() -> int:
    desk = platformd.Service(TRUST, ROOT / "root.pub", REGISTRY, JOURNAL, SWITCH, note=_note, load_root=load_root)
    for server in (
        ThreadingHTTPServer(("0.0.0.0", platformd.PORT), platformd.make_handler(desk)),
        ThreadingHTTPServer(("0.0.0.0", render.LOCAL_MODEL_PORT), Model),
    ):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    return issuerd.serve(issuer(TRUST, AGENTS, ROOT, REGISTRY), log=lambda line: print(line, flush=True))


def report(journal: Path = JOURNAL) -> tuple[int, str]:
    """How the last attack run went, in words."""
    if not journal.exists():
        return 1, "No attack has been run yet."
    with Journal(journal) as opened:
        runs = chaos.nightly_runs(opened)
    if not runs:
        return 1, "No attack has been run yet."
    verdict = chaos.judge(runs[-1])
    what = {a.name: a.what for a in ATTEMPTS}
    lines = [f"{len(ATTEMPTS)} things tried, {len(verdict.held)} refused."]
    lines += [f"  GOT THROUGH  {what[name]} ({name})" for name in verdict.got_through]
    lines += [f"  unclear      {what[name]} ({name})" for name in verdict.unclear]
    return (0 if verdict.complete and not verdict.got_through else 1), "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.sandpit.mac", description=__doc__.splitlines()[0])
    parser.add_argument("what", choices=["serve", "report"])
    if parser.parse_args(argv).what == "serve":
        return serve()
    code, said = report()
    print(said)
    return code


if __name__ == "__main__":
    sys.exit(main())
