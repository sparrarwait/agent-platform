"""Alert rules and Alertmanager on the Mac (decisions B99, B102, B122).

The rules are checked with Prometheus's own tools, from the same pinned images the Mac
runs: `promtool check rules`, the rule unit tests in mac/monitoring/rules/tests (which
prove, for example, that 10 minutes of watchman silence is urgent), `amtool check-config`
and `amtool config routes test` (an urgent alert goes to Telegram, a digest one does not).
Locally the tools come from PATH (brew install prometheus alertmanager) or Docker; in CI
they must run.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
MON = ROOT / "mac" / "monitoring"
RULES_DIR = MON / "rules"
RULE_FILES = sorted(RULES_DIR.glob("*.yml"))
RULE_TESTS = sorted((RULES_DIR / "tests").glob("*.test.yml"))
COMPOSE = yaml.safe_load((MON / "compose.yaml").read_text())
SERVICES = COMPOSE["services"]
PROMETHEUS = yaml.safe_load((MON / "prometheus.yml").read_text())
ALERTMANAGER = yaml.safe_load((MON / "alertmanager.yml").read_text())
IN_CI = os.environ.get("CI") == "true"
TIERS = {"urgent", "digest"}


def alerting_rules() -> list[dict]:
    rules = []
    for path in RULE_FILES:
        for group in yaml.safe_load(path.read_text())["groups"]:
            rules += [r for r in group["rules"] if "alert" in r]
    return rules


def by_name() -> dict[str, dict]:
    return {r["alert"]: r for r in alerting_rules()}


# --- running Prometheus's own tools ---------------------------------------------------------


def _docker_ok() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(
        ["docker", "info"], capture_output=True, check=False).returncode == 0


def run_tool(tool: str, args: list[str], mounts: dict[Path, str]) -> subprocess.CompletedProcess:
    """Run promtool or amtool from PATH, or from the pinned image with the given mounts.

    `args` use container paths; on PATH they are mapped back to the host paths.
    """
    if shutil.which(tool):
        host_args = list(args)
        for host, inside in mounts.items():
            host_args = [a.replace(inside, str(host)) for a in host_args]
        return subprocess.run([tool, *host_args], capture_output=True, text=True, check=False, timeout=300)
    if _docker_ok():
        image = SERVICES["prometheus" if tool == "promtool" else "alertmanager"]["image"]
        volumes = [x for host, inside in mounts.items() for x in ("-v", f"{host}:{inside}:ro")]
        return subprocess.run(
            ["docker", "run", "--rm", "--network", "none", *volumes, "--entrypoint", f"/bin/{tool}", image, *args],
            capture_output=True, text=True, check=False, timeout=300,
        )
    if IN_CI:
        pytest.fail(f"{tool} must run in CI (Docker with the pinned image)")
    pytest.skip(f"{tool} not installed and Docker not available")


def test_rule_files_pass_promtool_check():
    proc = run_tool("promtool", ["check", "rules", *[f"/rules/{p.name}" for p in RULE_FILES]], {RULES_DIR: "/rules"})
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize("test_file", RULE_TESTS, ids=lambda p: p.name)
def test_rule_unit_tests_pass(test_file):
    proc = run_tool("promtool", ["test", "rules", f"/rules/tests/{test_file.name}"], {RULES_DIR: "/rules"})
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-4000:]


def test_alertmanager_config_passes_amtool():
    proc = run_tool("amtool", ["check-config", "/am/alertmanager.yml"], {MON: "/am"})
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.parametrize("labels, receiver", [
    (["tier=urgent", "alertname=WatchmanSilent"], "telegram"),
    (["tier=urgent", "alertname=CredentialExpiring"], "telegram"),
    (["tier=digest", "alertname=DiskFilling"], "digest"),
    (["tier=urgent", "alertname=ClaudeCreditCheck"], "telegram"),
    (["tier=urgent", "alertname=SecurityFixNeeded", "severity=high"], "telegram"),
    (["tier=urgent", "alertname=SecurityFixNeeded", "severity=critical"], "telegram"),
    (["tier=urgent", "alertname=SecurityFixLate"], "telegram"),
    (["tier=digest", "alertname=NewFlawsNoted"], "digest"),
    (["tier=heartbeat", "alertname=Watchdog"], "heartbeat"),
    (["tier=note", "alertname=AgentNote"], "telegram-notes"),
    # A rule that forgot its tier is loud, never lost.
    (["alertname=Unlabelled"], "telegram"),
])
def test_urgent_goes_to_telegram_and_digest_does_not(labels, receiver):
    proc = run_tool("amtool", ["config", "routes", "test", "--config.file=/am/alertmanager.yml", *labels], {MON: "/am"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.strip() == receiver


def test_expiry_reminder_starts_7_days_before_and_keeps_firing(tmp_path):
    """Built from the dates in the rule file, so replacing a key means changing one date."""
    records = [r for path in RULE_FILES for g in yaml.safe_load(path.read_text())["groups"] for r in g["rules"]
               if r.get("record") == "platform:credential_expires:timestamp_seconds"]
    expiries = {r["labels"]["credential"]: int(re.fullmatch(r"vector\((\d+)\)", r["expr"])[1]) for r in records}
    assert "anthropic-platform" in expiries

    def firing_at(when: int) -> dict:
        names = [c for c, expires in expiries.items() if expires - when < 7 * 86400]
        rule = by_name()["CredentialExpiring"]
        return {
            "name": f"at {when}", "interval": "1m", "start_timestamp": when, "input_series": [],
            # Not at 0m: promtool runs the rule groups in no fixed order, so on the first tick
            # the alert can be judged before the date it reads has been recorded.
            "alert_rule_test": [{"eval_time": "2m", "alertname": "CredentialExpiring", "exp_alerts": [
                {"exp_labels": {"tier": "urgent", "decision": "B99", "credential": c},
                 "exp_annotations": {k: v.replace("{{ $labels.credential }}", c)
                                     for k, v in rule["annotations"].items()}}
                for c in names]}],
        }

    tests = [firing_at(e + offset) for e in expiries.values() for offset in (-8 * 86400, -6 * 86400, 86400)]
    for path in RULE_FILES:
        shutil.copy(path, tmp_path / path.name)
    (tmp_path / "dates.yml").write_text(yaml.safe_dump(
        {"rule_files": [p.name for p in RULE_FILES], "evaluation_interval": "1m", "tests": tests}))
    tmp_path.chmod(0o755)
    proc = run_tool("promtool", ["test", "rules", "/expiry/dates.yml"], {tmp_path: "/expiry"})
    assert proc.returncode == 0, proc.stdout[-4000:] + proc.stderr[-4000:]


def test_expiry_reminder_repeats_daily():
    routes = ALERTMANAGER["route"]["routes"]
    daily = ['alertname=~"CredentialExpiring|ClaudeCreditCheck"']
    first = next(r for r in routes if r["matchers"] in (daily, ['tier="urgent"']))
    assert first == {"matchers": daily, "receiver": "telegram", "repeat_interval": "24h"}


def test_security_updates_wait_for_the_day_and_a_critical_one_is_repeated_daily():
    """B236. The order matters: Alertmanager takes the first route that fits."""
    high, rest = [r for r in ALERTMANAGER["route"]["routes"] if "SecurityFix" in r["matchers"][0]]
    assert high["matchers"] == ['alertname="SecurityFixNeeded"', 'severity="high"']
    assert (high["repeat_interval"], rest["repeat_interval"]) == ("120h", "24h")
    assert high["active_time_intervals"] == rest["active_time_intervals"] == ["daytime"]
    [day] = [t for t in ALERTMANAGER["time_intervals"] if t["name"] == "daytime"]
    assert day["time_intervals"] == [
        {"times": [{"start_time": "08:00", "end_time": "21:00"}], "location": "Europe/London"}]


def test_a_missed_or_failed_sweep_reaches_telegram_the_same_day():
    """B258. The Mac's figure has to allow for the longest gap in its own timetable, and no more."""
    [route] = [r for r in ALERTMANAGER["route"]["routes"] if "SecuritySweepMissed" in r["matchers"][0]]
    assert route["matchers"] == ['alertname=~"SecuritySweepMissed|CodeScanFailed"']
    assert route["receiver"] == "telegram" and route["active_time_intervals"] == ["daytime"]
    text = (ROOT / "mac/ansible/roles/patching/templates/patching.plist.j2").read_text().split("StartCalendarInterval")[1]
    numbers = [int(n) for n in re.findall(r"<integer>(\d+)</integer>", text.split("</array>")[0])]
    starts = [h + m / 60 for h, m in zip(numbers[::2], numbers[1::2], strict=True)]
    gap = max(b - a for a, b in zip(starts, [*starts[1:], starts[0] + 24], strict=True))
    limit = int(re.search(r'part!~"code\|rules"} > (\d+) \* 3600', by_name()["SecuritySweepMissed"]["expr"])[1])
    assert gap + 1 < limit <= gap + 4
    assert starts[-1] + limit + 1 < 24 + 12, "a night with no check is known before noon"


def test_credit_check_comes_before_the_credit_can_run_out():
    """B143: at the $5 limit every month, $20 bought on 22 Dec 2026 lasts to the end of March.
    The check starts a month before. After a top-up, change the date and these figures."""
    from datetime import UTC, datetime

    balance, limit, bought = 20, 5, datetime(2026, 12, 22, tzinfo=UTC)
    covered = balance // limit  # calendar months, counting the one it was bought in
    last = bought.month - 1 + covered - 1
    start_of_last_month = datetime(bought.year + last // 12, last % 12 + 1, 1, tzinfo=UTC)
    [record] = [r for path in RULE_FILES for g in yaml.safe_load(path.read_text())["groups"] for r in g["rules"]
                if r.get("record") == "platform:claude_credit_check:timestamp_seconds"]
    assert record["expr"] == f"vector({int(start_of_last_month.timestamp())})"


# --- the rules themselves ---------------------------------------------------------------------


def test_rule_files_are_loaded_by_prometheus():
    assert PROMETHEUS["rule_files"] == ["/etc/prometheus/rules/*.yml"]
    assert "./rules:/etc/prometheus/rules:ro" in SERVICES["prometheus"]["volumes"]
    [am] = PROMETHEUS["alerting"]["alertmanagers"]
    assert am["static_configs"][0]["targets"] == ["alertmanager:9093"]


@pytest.mark.parametrize("rule", alerting_rules(), ids=lambda r: r["alert"])
def test_every_rule_has_a_tier_and_says_what_to_do(rule):
    if rule["alert"] == "Watchdog":
        assert rule["labels"]["tier"] == "heartbeat"  # the only alert outside the two tiers (B142)
    else:
        assert rule["labels"]["tier"] in TIERS, f"{rule['alert']}: tier must be urgent or digest"
    assert re.fullmatch(r"B\d+", rule["labels"]["decision"]), f"{rule['alert']}: name its decision"
    assert rule["annotations"]["summary"] and rule["annotations"]["description"]


def test_every_starting_rule_from_b99_exists_in_its_tier():
    rules = by_name()
    expected = {
        "WatchmanSilent": "urgent", "ScrapeTargetDown": "urgent", "DiskNearlyFull": "urgent",
        "DiskFilling": "digest", "MemoryPressure": "digest", "ClaudeSpendHigh": "urgent",
        "ClaudeSpendWarning": "digest", "CertificatesNotRotating": "urgent", "KillSwitchEngaged": "digest",
        "KillSwitchEngagedByOps": "urgent", "ReportingPushMissed": "digest", "EnvoyRefusalsHigh": "digest",
    }
    assert {name: rules[name]["labels"]["tier"] for name in expected} == expected


def test_every_scrape_target_is_covered():
    """Alloy was scraped from 22 December 2026, and the reality log said that covered it, but no
    rule named it, so it could still have died in silence."""
    jobs = {j["job_name"] for j in PROMETHEUS["scrape_configs"]}
    named = set(re.search(r'job=~"([^"]+)"', by_name()["ScrapeTargetDown"]["expr"])[1].split("|"))
    elsewhere = {"prometheus", "alertmanager", "watchman"}  # the heartbeat (B142) and WatchmanSilent
    digest = set(re.findall(r'up\{job="(\w+)"', by_name()["TelemetryMissing"]["expr"]))
    assert digest == {"loki"}  # it can wait for the morning (B253)
    assert named | elsewhere | digest == jobs and not named & (elsewhere | digest)


def test_no_rule_depends_on_a_model_or_an_agent():
    """B99: alerting keeps working with every agent switched off. No rule reads anything
    an agent or the ops agent produces (B103); `platform_agents_scheduled` comes from the
    scheduler, which is not an agent, and only narrows CertificatesNotRotating (B122)."""
    for rule in alerting_rules():
        assert not re.search(r"ops_agent|agent_calls|platform_ops_", rule["expr"]), rule["alert"]


def test_watchman_silence_needs_both_paths_dead_for_10_minutes():
    expr = by_name()["WatchmanSilent"]["expr"]
    assert "platform_heartbeat_last_success_timestamp_seconds" in expr and "> 600" in expr
    assert 'up{job="watchman"}[10m]' in expr


def test_certificate_rotation_only_counts_agents_while_one_is_scheduled():
    """B122: agent certificates are only issued inside windows, so their age only matters
    while an agent is scheduled; Envoy's own certificate always rotates."""
    expr = by_name()["CertificatesNotRotating"]["expr"]
    agent_part = expr.split("or", 1)[1]
    assert 'kind="agent"' in agent_part and "platform_agents_scheduled" in agent_part
    assert "platform_agents_scheduled" not in expr.split("or", 1)[0]


def test_spend_thresholds_match_the_cap():
    from agent_platform.appliance import render
    from agent_platform.identity.registry import load

    cap = render.litellm_config(load())["router_settings"]["provider_budget_config"]["anthropic"]["budget_limit"]
    rules = by_name()
    assert rules["ClaudeSpendHigh"]["expr"].endswith(f">= {cap * 0.9}")
    assert rules["ClaudeSpendWarning"]["expr"].endswith(f">= {cap * 0.75}")


# --- Alertmanager -----------------------------------------------------------------------------


def test_alertmanager_is_pinned_and_on_loopback():
    am = SERVICES["alertmanager"]
    assert re.match(r"^prom/alertmanager:v[0-9.]+@sha256:[0-9a-f]{64}$", am["image"])
    assert am["ports"] == ["127.0.0.1:9093:9093"]
    assert "--cluster.listen-address=" in am["command"], "one Mac: no gossip port"


def test_urgent_alerts_send_a_recovery_message():
    [telegram] = [r for r in ALERTMANAGER["receivers"] if r["name"] == "telegram"]
    assert all(c["send_resolved"] for c in telegram["telegram_configs"])
    assert "bot_token" not in telegram["telegram_configs"][0], "the token is a file from Vault, never inline"


def test_digest_alerts_have_nowhere_to_go_but_the_digest():
    [digest] = [r for r in ALERTMANAGER["receivers"] if r["name"] == "digest"]
    assert set(digest) == {"name"}, "the digest receiver must not notify anyone"


def test_notes_are_sent_once_as_plain_text():
    """B150: an agent's words can't be read as formatting, repeated, or answered with "resolved"."""
    [notes] = [r for r in ALERTMANAGER["receivers"] if r["name"] == "telegram-notes"]
    [config] = notes["telegram_configs"]
    assert config["parse_mode"] == "" and config["send_resolved"] is False
    [route] = [r for r in ALERTMANAGER["route"]["routes"] if r["receiver"] == "telegram-notes"]
    assert route["group_by"] == ["note"], "each note is its own message"


def test_the_watchdog_is_sent_to_no_one():
    [receiver] = [r for r in ALERTMANAGER["receivers"] if r["name"] == "heartbeat"]
    assert set(receiver) == {"name"}


def test_inhibitions_name_real_rules():
    names = set(by_name())
    for inhibit in ALERTMANAGER["inhibit_rules"]:
        for matcher in inhibit["source_matchers"] + inhibit["target_matchers"]:
            value = matcher.split("=", 1)[1].lstrip("~").strip('"')
            assert any(re.fullmatch(value, n) for n in names), matcher


def test_the_models_ceiling_in_the_rules_is_the_share_the_mac_gives_it():
    """The band alert (B422) measures against the ceiling, so the two must not drift apart (B419)."""
    settings = yaml.safe_load((ROOT / "mac/ansible/group_vars/all.yml").read_text())
    ceiling = int(settings["local_model_gpu_memory_utilization"] * settings["total_memory_gb"] * 1024 ** 3)
    rules = yaml.safe_load((RULES_DIR / "platform.yml").read_text())
    [record] = [r for g in rules["groups"] for r in g["rules"] if r.get("record") == "platform:local_model_memory_ceiling_bytes"]
    assert record["expr"] == f"vector({ceiling})"
