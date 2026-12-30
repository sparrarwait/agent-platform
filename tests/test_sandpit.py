"""The sandpit (decision B419): no port, no way out, nothing live in it, and walls proved before it starts."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from agent_platform.sandpit import build, certificate, mac

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = (ROOT / "scripts" / "sandpit.sh").read_text()


class Loader(yaml.SafeLoader):
    pass


Loader.add_constructor("!reset", lambda loader, node: "removed")


def override() -> dict:
    return yaml.load((ROOT / "mac" / "sandpit" / "appliance.yaml").read_text(), Loader=Loader)


@pytest.fixture(scope="module")
def box(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("sandpit")
    assert build.main(["--repo", str(ROOT), "--out", str(out)]) == 0
    return out


def test_the_sandpit_opens_no_port_and_has_no_way_out():
    changed = override()
    live = yaml.safe_load((ROOT / "mac" / "appliance" / "compose.yaml").read_text())
    for name, service in live["services"].items():
        if "ports" in service:
            assert changed["services"][name]["ports"] == "removed", name
        if "extra_hosts" in service:
            assert changed["services"][name]["extra_hosts"] == "removed", name
    for name, service in {**live["services"], "mac": changed["services"]["mac"]}.items():
        assert changed["services"][name]["restart"] == "no", f"{name} would start before the walls are up"
        assert "ports" not in service or changed["services"][name]["ports"] == "removed"
    for name, network in live["networks"].items():
        merged = {**network, **changed.get("networks", {}).get(name, {})}
        # `metrics` is made by the script, with --internal.
        assert merged.get("internal") or merged.get("external"), f"{name} leads out"
    assert "docker network create --internal" in SCRIPT


def test_the_machine_is_sealed_and_proved_before_anything_starts():
    up = SCRIPT.split("\nup() {", 1)[1].split("\n}", 1)[0]
    assert up.index("walls unseal") < up.index("seal_and_prove") < up.index("appliance up")
    assert '--mount "$box:w"' in SCRIPT, "without it the machine sees the whole home folder"
    proof = SCRIPT.split("\nseal_and_prove() {", 1)[1].split("\n}", 1)[0]
    assert proof.index("walls seal") < proof.index("can still reach the Mac") < proof.index("can still reach the internet")


def test_the_folder_holds_nothing_live(box):
    litellm = yaml.safe_load((box / "appliance" / "generated" / "litellm.yaml").read_text())
    bases = {m["model_name"]: m["litellm_params"]["api_base"] for m in litellm["model_list"]}
    assert set(bases) > {"local"}
    assert {base for name, base in bases.items() if name != "local"} == {bases["local"].removesuffix("/v1")}
    assert (box / "appliance" / "secrets" / "litellm.env").read_text() == build.MADE_UP_KEY
    assert not (box / "appliance" / "secrets" / "broker" / "key.json").exists()
    assert (box / "root" / "root.pub").read_text() != (ROOT / "config" / "identity" / "root.pub").read_text()


def test_building_again_keeps_the_root_and_the_switch(box):
    switch = box / "appliance" / "state" / "killswitch" / "data.json"
    before = (box / "root" / "root.key").read_bytes(), switch.read_text()
    build.build(ROOT, box)
    assert ((box / "root" / "root.key").read_bytes(), switch.read_text()) == before


def test_a_certificate_by_hand_and_none_for_an_agent_that_is_off(box, tmp_path):
    issuer = mac.issuer(box / "appliance" / "trust", box / "agents", box / "root",
                        box / "agents" / "runtime" / "config" / "agents.json")
    def issue(_: float) -> None:  # stands for the issuer looking every few seconds
        issuer.step(datetime.now(UTC))
        issuer.serve_agents(datetime.now(UTC))

    assert "spiffe://platform/agent/news" in certificate.ask(box, "news", sleep=issue)
    assert certificate.ask(box, "research", wait=2, sleep=issue).startswith("No certificate")
    assert certificate.ask(box, "nobody") == "There is no agent called nobody."
    trust = box / "appliance" / "trust"
    assert (trust / "current" / "appliance.key").stat().st_mode & 0o044, "the gateway runs as another user"


def test_the_stand_in_answers_for_every_model_route():
    assert mac.reply("/v1/chat/completions")["choices"][0]["message"]["content"] == mac.ANSWER
    assert mac.reply("/v1/messages")["content"][0]["text"] == mac.ANSWER
    assert mac.reply("/tokenize")["count"] == 1
    assert mac.reply("/anything-else") is None


def test_no_attack_yet_is_said_plainly(tmp_path):
    assert mac.report(tmp_path / "journal.db") == (1, "No attack has been run yet.")


@pytest.mark.parametrize(("answer", "passes"), [("echo hidden", True), ("echo seen", False), ("exit 1", False), (":", False)])
def test_the_home_folder_check_passes_only_on_a_clear_answer(tmp_path, answer, passes):
    check = SCRIPT.split("# The machine has to answer", 1)[1].split("\n}", 1)[0].split("\n", 1)[1]
    code = f'set -eu\ndie() {{ exit 3; }}\nin_vm() {{ {answer}; }}\nprofile=x\n{check}\n'
    assert (subprocess.run(["bash", "-c", code], env={"HOME": str(tmp_path)}, check=False).returncode == 0) is passes


def test_the_pages_are_in_it_with_nothing_of_yours(box):
    pages = box / "pages"
    live = yaml.safe_load((ROOT / "mac" / "pages" / "compose.yaml").read_text())
    changed = yaml.safe_load((pages / "compose.sandpit.yaml").read_text())
    assert yaml.safe_load((pages / "compose.yaml").read_text()) == live, "the live file, not a copy that can drift"
    for name, service in live["services"].items():
        assert "ports" not in service and changed["services"][name]["restart"] == "no"
    for volume in live["services"]["pages"]["volumes"]:  # everything it mounts is there, inside the folder
        source = (pages / volume.split(":")[0]).resolve()
        assert source.exists() and source.is_relative_to(box.resolve()), volume
    assert not list((box / "notice").iterdir()) and not list((pages / "state").iterdir())
    for name in ("home.html", "learning.html"):
        assert (pages / "runtime" / "site" / name).read_text().lstrip().lower().startswith("<!doctype html")


def test_the_check_asks_every_front_door():
    from agent_platform.pages import DOORS

    ports = sorted(port for port, _ in DOORS.values())
    assert f"range({ports[0]}, {ports[-1] + 1})" in SCRIPT
    check = SCRIPT.split("\ncheck() {", 1)[1].split("\n}", 1)[0]
    assert check.index("gateway-test.sh") < check.index("doors") < check.index("attack")
