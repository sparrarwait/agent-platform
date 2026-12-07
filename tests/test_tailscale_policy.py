"""The Tailscale policy grants exactly the access we intend, and nothing more (B4, B32 to B34).

Tailscale runs the policy's own `tests` section at plan time. These offline tests run on
every pull request without credentials: they evaluate the grants into a set of allowed
(source, destination, protocol, port) tuples and compare it with an exact matrix.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

POLICY_PATH = Path(__file__).resolve().parent.parent / "infra" / "tailscale" / "policy.hujson"

ADMIN, MAC, WATCHMAN = "autogroup:admin", "tag:mac", "tag:watchman"

# Every path that may exist on the tailnet. Changing access means changing this on purpose.
EXPECTED = {
    (ADMIN, MAC, "tcp", "3000"),
    (ADMIN, WATCHMAN, "tcp", "22"),
    (ADMIN, WATCHMAN, "tcp", "3129"),  # APEX through the reporting proxy
    (MAC, WATCHMAN, "tcp", "9101"),
    (MAC, WATCHMAN, "tcp", "3128"),
    (MAC, WATCHMAN, "tcp", "3129"),
    (MAC, WATCHMAN, "tcp", "9100"),
    (MAC, WATCHMAN, "icmp", "*"),
    (WATCHMAN, MAC, "tcp", "9100"),
    (WATCHMAN, MAC, "icmp", "*"),
}

PEOPLE = {"autogroup:member", "autogroup:admin", "autogroup:owner", "autogroup:self"}


def load_policy() -> dict:
    """Parse the HuJSON file. Only whole-line // comments are used, so dropping them gives JSON."""
    lines = [l for l in POLICY_PATH.read_text().splitlines() if not l.strip().startswith("//")]
    return json.loads("\n".join(lines))


POLICY = load_policy()


def allowed() -> set[tuple[str, str, str, str]]:
    out = set()
    for grant in POLICY["grants"]:
        for src in grant["src"]:
            for dst in grant["dst"]:
                for rule in grant["ip"]:
                    proto, _, port = rule.partition(":")
                    out.add((src, dst, proto, port))
    return out


def test_comments_are_whole_lines_only():
    for n, line in enumerate(POLICY_PATH.read_text().splitlines(), 1):
        if "//" in line:
            assert line.strip().startswith("//"), f"line {n}: put comments on their own line"


def test_grants_match_the_expected_matrix_exactly():
    got = allowed()
    assert got - EXPECTED == set(), f"access not in the matrix: {sorted(got - EXPECTED)}"
    assert EXPECTED - got == set(), f"expected access missing: {sorted(EXPECTED - got)}"


def test_no_wildcards():
    for grant in POLICY["grants"]:
        assert "*" not in grant["src"] and "*" not in grant["dst"], grant
        assert "*" not in grant["ip"], f"name the ports: {grant}"
        for rule in grant["ip"]:
            proto, _, port = rule.partition(":")
            assert proto in {"tcp", "udp", "icmp"}, rule
            assert port != "*" or proto == "icmp", f"only ICMP may use any port: {rule}"


def test_nothing_reaches_peoples_devices():
    for grant in POLICY["grants"]:
        assert not PEOPLE & set(grant["dst"]), f"no grant may target a person's devices: {grant}"


def test_only_admins_own_tags():
    assert POLICY["tagOwners"] == {MAC: ["autogroup:admin"], WATCHMAN: ["autogroup:admin"]}


def test_no_legacy_acls_or_tailscale_ssh():
    assert "acls" not in POLICY, "use grants only, so there is one model to test"
    assert POLICY.get("ssh") == []
    assert "autoApprovers" not in POLICY, "exit nodes and routes are approved by hand (B32)"


def test_watchman_cannot_log_in_to_the_mac():
    assert (WATCHMAN, MAC, "tcp", "22") not in allowed()


def test_nothing_can_ssh_to_the_mac():
    # Chris works at the Mac's own keyboard and Remote Login is off (B56).
    assert not [g for g in allowed() if g[1] == MAC and g[3] == "22"]


def test_only_the_mac_can_use_the_broker_proxy():
    users = {s for (s, d, proto, p) in allowed() if d == WATCHMAN and p == "3128"}
    assert users == {MAC}, "the broker route is for the execution agent on the Mac only"


def test_broker_and_reporting_routes_are_separate_ports():
    ports = {p for (s, d, proto, p) in allowed() if (s, d) == (MAC, WATCHMAN) and proto == "tcp"}
    assert {"3128", "3129"} <= ports


@pytest.mark.parametrize("test", POLICY["tests"], ids=lambda t: f"{t['src']}-{t.get('proto', 'any')}")
def test_tailscale_tests_agree_with_the_offline_evaluation(test):
    """The tests Tailscale runs at plan time must agree with our own evaluation."""
    proto = test.get("proto", "tcp")
    got = allowed()

    def permits(dst_port: str) -> bool:
        dst, _, port = dst_port.rpartition(":")
        return (test["src"], dst, proto, port) in got or (
            proto == "icmp" and (test["src"], dst, "icmp", "*") in got
        )

    for target in test.get("accept", []):
        assert permits(target), f"{test['src']} should reach {target}"
    for target in test.get("deny", []):
        assert not permits(target), f"{test['src']} must not reach {target}"
