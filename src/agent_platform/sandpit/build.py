"""Lay out the sandpit's folder from the repository (B419).

    python -m agent_platform.sandpit.build --repo . --out ~/sandpit

The folder is the only part of this Mac that the sandpit's virtual machine can see. It is made once,
so that what you change in it stays changed until `scripts/sandpit.sh reset`.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from agent_platform.appliance import killswitch, render
from agent_platform.identity import registry as registry_mod

# Where the sandpit's gateway looks for the Mac: the stand-in container, by the name the live
# settings already use (mac/sandpit/appliance.yaml gives it that name on the gateway's own network).
STAND_IN = f"http://{render.MAC}:{render.LOCAL_MODEL_PORT}"
# No watchman here. An address from the range reserved for examples, which goes nowhere.
NO_WATCHMAN = "192.0.2.1"
# Not a key. It only has to be there, because the live settings ask LiteLLM for one.
MADE_UP_KEY = "ANTHROPIC_API_KEY=sandpit-not-a-real-key\n"
AGENT_CONFIG = ("context.yaml", "ops-eval.yaml", "news.yaml", "crazy-dave.yaml",
                "architecture-scout.yaml", "model-scout.yaml", "models.yaml")


def models_stay_inside(config: dict) -> dict:
    """Point every Claude route at the stand-in. The local route already points at the Mac, which here is it."""
    for model in config["model_list"]:
        params = model["litellm_params"]
        if params["model"].startswith("anthropic/"):
            params["api_base"] = STAND_IN
    return config


def _root_key(folder: Path) -> None:
    """A made-up root key in a file, where the live side has one locked in the Mac's security chip."""
    key = ec.generate_private_key(ec.SECP256R1())  # the live root's curve, which the gateway's issuer insists on
    folder.mkdir(parents=True, exist_ok=True)
    pem = serialization.Encoding.PEM
    (folder / "root.key").write_bytes(key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    (folder / "root.pub").write_bytes(key.public_key().public_bytes(
        pem, serialization.PublicFormat.SubjectPublicKeyInfo))


def build(repo: Path, out: Path) -> None:
    registry_data = yaml.safe_load((repo / "config" / "agents.yaml").read_text())
    registry = registry_mod.parse(registry_data)
    appliance, agents = out / "appliance", out / "agents"
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "*_test.rego")

    for part in ("policy", "killswitch"):
        shutil.copytree(repo / "mac" / "appliance" / part, appliance / part, ignore=ignore, dirs_exist_ok=True)
    shutil.copy(repo / "mac" / "appliance" / "compose.yaml", appliance / "compose.yaml")
    shutil.copy(repo / "mac" / "sandpit" / "appliance.yaml", appliance / "compose.sandpit.yaml")
    render.write(appliance / "generated", registry, NO_WATCHMAN)
    config = models_stay_inside(render.litellm_config(registry))
    (appliance / "generated" / "litellm.yaml").write_text(yaml.safe_dump(config, sort_keys=False))
    (appliance / "secrets" / "broker").mkdir(parents=True, exist_ok=True)
    (appliance / "secrets" / "litellm.env").write_text(MADE_UP_KEY)
    (appliance / "trust").mkdir(exist_ok=True)
    switch = appliance / "state" / "killswitch" / "data.json"
    if not switch.exists():
        killswitch.set_state(switch, engaged=False)  # off, so that there is something to see

    runtime = agents / "runtime"
    shutil.copytree(repo / "src" / "agent_platform", runtime / "lib" / "agent_platform",
                    ignore=ignore, dirs_exist_ok=True)
    shutil.copytree(repo / "prompts", runtime / "prompts", dirs_exist_ok=True)
    (runtime / "config").mkdir(parents=True, exist_ok=True)
    for name in AGENT_CONFIG:
        shutil.copy(repo / "config" / name, runtime / "config" / name)
    (runtime / "config" / "agents.json").write_text(json.dumps(registry_data, default=str))
    shutil.copy(repo / "mac" / "agents" / "compose.yaml", agents / "compose.yaml")
    for name in registry.agents:
        for part in ("request", "issued"):
            (agents / name / "identity" / part).mkdir(parents=True, exist_ok=True)

    if not (out / "root" / "root.key").exists():
        _root_key(out / "root")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.sandpit.build", description=__doc__.splitlines()[0])
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    build(args.repo, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
