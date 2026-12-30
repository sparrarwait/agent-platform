"""Is what the platform stands on still as we left it? (B295)

The flaw check (patching.py) covers the software we install. This looks, once a day and with no model,
at four things it doesn't reach:

- vm: the small Linux machine on the Mac that the containers run in, and its own waiting updates.
- tailnet: the private network's devices and keys, and the watchman's waiting Tailscale updates.
- github: the protection of the main branch, compared with what the code says it should be.
- oracle: the platform's compartment, compared with what infra/oci says (B296). The Mac's identity may
  only look at settings there.
- oracle-alarms: the things that would tell you something is wrong (the spend alarm and Oracle's change
  emails) and the network security groups (B414). Apart from `oracle`, so that a refusal here, as before
  the permissions are applied, leaves that part's answer standing.

- azure: once you have given the Mac its sign-in (scripts/azure-watch.sh), that the Azure account is
  still empty and can't be charged (B370).

It only looks and reports. What it finds goes to the daily digest, never to Telegram, except for
Azure, where anything at all is urgent. A part that can't be checked keeps its last answer, and its `checked` time grows old.

    python -m agent_platform.host.infrastructure --colima ... --tailscale ... --journal ... --textfile-dir ...
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agent_platform.host import azure_watch, runs, textfile
from agent_platform.host.patching import (
    CheckError,
    Fetch,
    Run,
    attempt,
    fetch,
    prometheus,
    run,
)
from agent_platform.host.update import REQUIRED
from agent_platform.journal import Journal

ACTOR = "spiffe://platform/system/infrastructure"
KIND = "infrastructure.check"
FILE = "infrastructure.prom"
PARTS = ("vm", "tailnet", "github", "oracle", "oracle-alarms")
OPTIONAL = ("azure",)  # looked at only once it has been set up

LIST_DAYS = 7  # how old the VM's list of updates may be
KEY_DAYS = 14  # warning before a device's key runs out
NEW_DAYS = 3  # how long a device counts as new
TAGS = {"tag:mac", "tag:watchman"}  # infra/tailscale/policy.hujson
# What infra/oci sets on the buckets and for the alarms. Tests keep these in step with those files.
KEEP_DAYS, DELETE_DAYS, FEED_DAYS = 30, 90, 7
BUCKETS = ("platform-tfstate", "platform-backups", "platform-reporting-feed")
BUDGET, EVENTS_RULE = "free-tier-tripwire", "platform-alerts"
RULESETS = "https://api.github.com/repos/sparrarwait/agent-platform/rulesets"
RULE_TYPES = {"deletion", "non_fast_forward", "pull_request", "required_status_checks", "code_scanning"}

# The policies infra/oci puts in the compartment. A test keeps this in step with those files.
POLICIES = frozenset({
    "mac-adds-and-reads-backups", "mac-adds-to-the-feed", "mac-looks-at-settings", "mac-reads-its-secrets",
    "mac-reads-oracles-maintenance",
    "object-storage-expires-old-backups", "object-storage-expires-the-feed", "object-storage-uses-master-key", "reporting-database-reads-the-feed",
    "watchman-reads-its-secrets",
})

# Reads only. `apt-get -s` says what an upgrade would do and does none of it, and needs no sudo.
VM_SCRIPT = """
set -e
test -e /var/run/reboot-required && echo RESTART
echo "LISTS $(stat -c %Y /var/lib/apt/periodic/update-success-stamp /var/lib/apt/lists 2>/dev/null | sort -rn | head -n 1)"
apt-get -s -o Debug::NoLocking=true dist-upgrade
echo DONE
"""


def plain(text: Any) -> str:
    """A name that someone else chose, cut to letters that can't pass for an instruction or a new line."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(text))[:40] or "unnamed"


def check_vm(colima: str, now: datetime, run: Run = run) -> dict[str, str]:
    done = run([colima, "ssh", "--", "sh", "-c", VM_SCRIPT], timeout=300)
    lines = done.stdout.splitlines()
    stamp = next((m[1] for line in lines if (m := re.fullmatch(r"LISTS (\d+)", line))), None)
    if done.returncode or "DONE" not in lines or stamp is None:
        raise CheckError("the containers' Linux machine didn't answer")
    out = {}
    security = [line for line in lines if line.startswith("Inst ") and "-security" in line]
    if security:
        out["updates"] = f"{len(security)} security updates are waiting"
    if "RESTART" in lines:
        out["restart"] = "a restart is waiting before its updates take effect"
    if now.timestamp() - int(stamp) > LIST_DAYS * 86400:
        out["stale"] = f"its list of updates is over {LIST_DAYS} days old, so new ones aren't seen"
    return out


def devices(status: dict[str, Any]) -> list[dict[str, Any]]:
    return [status["Self"], *(status.get("Peer") or {}).values()]


def check_tailnet(tailscale: str, seen: dict[str, str], now: datetime, run: Run = run,
                  fetch: Fetch = fetch) -> tuple[dict[str, str], dict[str, str]]:
    """What is worth a look, and when each device was first seen. The first run is the starting list."""
    done = run([tailscale, "status", "--json"], timeout=60)
    try:
        status = json.loads(done.stdout)
        if done.returncode or status["BackendState"] != "Running":
            raise CheckError("Tailscale isn't running")
        found = devices(status)
        ids = {str(d["ID"]) for d in found}
    except (ValueError, KeyError, TypeError):
        raise CheckError("Tailscale didn't answer") from None
    today = now.isoformat(timespec="seconds")
    # "" marks a device that was there when the list began, which was never new.
    first = {i: seen.get(i, today if seen else "") for i in ids}
    out = {}
    for d in found:
        name, key = plain(d.get("HostName")), str(d["ID"])
        if first[key] and now - datetime.fromisoformat(first[key]) < timedelta(days=NEW_DAYS):
            out[f"new-{name}"] = f"{name} ({plain(d.get('OS'))}) has joined your network"
        if expires := d.get("KeyExpiry"):
            if datetime.fromisoformat(expires) - now < timedelta(days=KEY_DAYS):
                out[f"key-{name}"] = f"{name}'s key runs out on {datetime.fromisoformat(expires):%d %b %Y}"
        if set(d.get("Tags") or []) - TAGS:
            out[f"tag-{name}"] = f"{name} has a tag the network's rules don't use"
        if d.get("PrimaryRoutes") or d.get("ExitNodeOption"):
            out[f"route-{name}"] = f"{name} offers to carry other traffic"
        if d.get("sshHostKeys"):
            out[f"ssh-{name}"] = f"{name} accepts Tailscale SSH, which the rules leave off"
    # Ubuntu installs its own security updates, not Tailscale's.
    if sum(v for _, v in prometheus('apt_upgrades_pending{job="watchman", origin=~"(?i).*tailscale.*"}', fetch)):
        out["watchman-tailscale"] = "the watchman has a Tailscale update waiting, which won't install by itself"
    return out, first


def check_github(fetch: Fetch = fetch) -> dict[str, str]:
    """The live rule on main against infra/github. It is public, so this needs no sign-in."""
    listed = fetch(RULESETS)[0]
    ruleset = next((r for r in listed if r.get("name") == "protect-main"), None)
    if ruleset is None:
        return {"gone": "the rule that protects main isn't there"}
    live = fetch(f"{RULESETS}/{int(ruleset['id'])}")[0]
    rules = {r["type"]: r.get("parameters") or {} for r in live["rules"]}
    out = {}
    if live["enforcement"] != "active":
        out["off"] = "the rule that protects main is switched off"
    if "~DEFAULT_BRANCH" not in live["conditions"]["ref_name"]["include"] or live["conditions"]["ref_name"]["exclude"]:
        out["branch"] = "the rule no longer covers all of main"
    if missing := RULE_TYPES - set(rules):
        out["rules"] = "main has lost these protections: " + ", ".join(sorted(missing))
    checks = {c["context"] for c in rules.get("required_status_checks", {}).get("required_status_checks", [])}
    if "required_status_checks" in rules and REQUIRED - checks:
        out["checks"] = f"{len(REQUIRED - checks)} compulsory checks are no longer required"
    tools = rules.get("code_scanning", {}).get("code_scanning_tools", [])
    if "code_scanning" in rules and not any(
            t.get("tool") == "CodeQL" and t.get("security_alerts_threshold") in ("all", "medium_or_higher")
            for t in tools):
        out["codeql"] = "CodeQL no longer stops a merge"
    if live.get("bypass_actors"):  # only shown to someone with a sign-in
        out["bypass"] = "someone may bypass the rule"
    return out


class Oracle:
    """The Oracle command line, signed in as the Mac and asking about one compartment."""

    def __init__(self, oci: str, config: str, run: Run = run) -> None:
        self.base, self.run = [oci, "--config-file", config], run

    def ask(self, *args: str) -> Any:
        done = self.run([*self.base, *args], timeout=120)
        if done.returncode:
            raise CheckError("Oracle refused or didn't answer. Has the permission in infra/oci been applied?")
        try:
            return json.loads(done.stdout)["data"] if done.stdout.strip() else []  # nothing listed, nothing printed
        except (ValueError, KeyError, TypeError):
            raise CheckError("Oracle's answer couldn't be read") from None


def items(answer: Any) -> list[dict[str, Any]]:
    """The rows of an answer that wraps them in `items`. Nothing printed means nothing there."""
    return answer["items"] if answer else []


def deletes_after(oracle: Oracle, bucket: dict[str, Any], days: int) -> bool:
    # A bucket with no lifecycle rule says so, and asking for the rule would be an error.
    if not bucket.get("object-lifecycle-policy-etag"):
        return False
    rules = items(oracle.ask("os", "object-lifecycle-policy", "get", "--bucket-name", bucket["name"]))
    return any(r["action"] == "DELETE" and r["is-enabled"] and r["time-unit"] == "DAYS"
               and int(r["time-amount"]) == days for r in rules)


def check_buckets(oracle: Oracle, names: list[str]) -> dict[str, str]:
    out = {f"nobucket-{name}": f"the bucket {name} has gone" for name in BUCKETS if name not in names}
    for name in names:
        bucket = oracle.ask("os", "bucket", "get", "--bucket-name", name)
        if bucket["public-access-type"] != "NoPublicAccess":
            out[f"bucket-{plain(name)}"] = f"the bucket {plain(name)} is open to the public"
        if name == "platform-tfstate" and bucket.get("versioning") != "Enabled":
            out["versioning"] = f"the bucket {name} no longer keeps every version"
        if name == "platform-backups":
            rules = items(oracle.ask("os", "retention-rule", "list", "--bucket-name", name, "--all"))
            # A rule with no duration keeps things for good.
            if not any(not (d := r.get("duration")) or (d["time-unit"] == "DAYS" and int(d["time-amount"]) >= KEEP_DAYS)
                       or d["time-unit"] == "YEARS" for r in rules):
                out["retention"] = f"backups can be deleted or overwritten within {KEEP_DAYS} days"
            if not deletes_after(oracle, bucket | {"name": name}, DELETE_DAYS):
                out["expiry-backups"] = f"backups are no longer deleted after {DELETE_DAYS} days"
        if name == "platform-reporting-feed" and not deletes_after(oracle, bucket | {"name": name}, FEED_DAYS):
            out["expiry-feed"] = f"the feed is no longer emptied after {FEED_DAYS} days"
    return out


def check_alarms(oracle: Oracle | None, compartment: str, tenancy: str) -> dict[str, str]:
    """Whether Oracle would still tell you (B414). The spend alarm and the events rule sit in the tenancy's root."""
    if oracle is None or not tenancy:
        raise CheckError("not set up yet: the next install looks up which account to ask about")

    def listed(where: str, *what: str) -> list[dict[str, Any]]:
        return oracle.ask(*what, "list", "--compartment-id", where, "--all")

    out = {}
    # The code makes none, so any group is a finding. Reading a group's rules would need the right to change it.
    for item in listed(compartment, "network", "nsg"):
        name = plain(item["display-name"])
        out[f"nsg-{name}"] = f"a network security group, {name}, has appeared"
    budget = next((b for b in listed(tenancy, "budgets", "budget", "budget")
                   if b["display-name"] == BUDGET and b["lifecycle-state"] == "ACTIVE"), None)
    if budget is None:
        out["budget"] = "the spend alarm has gone or is switched off"
    elif budget["alert-rule-count"] < 2:
        out["budget-alerts"] = "the spend alarm no longer warns of both actual and forecast spend"
    if not any(r["display-name"] == EVENTS_RULE and r["is-enabled"] and r["lifecycle-state"] == "ACTIVE"
               for r in listed(tenancy, "events", "rule")):
        out["events"] = "Oracle no longer emails you about changes: its rule has gone or is switched off"
    if not any(s["protocol"] == "EMAIL" and s["lifecycle-state"] == "ACTIVE"
               for s in listed(compartment, "ons", "subscription")):
        out["email"] = "no confirmed email address receives Oracle's alerts"
    return out


def check_oracle(oracle: Oracle | None, compartment: str) -> dict[str, str]:
    if oracle is None:
        raise CheckError("not set up yet: the next install looks up which compartment to ask about")

    def listed(*what: str) -> list[dict[str, Any]]:
        return oracle.ask(*what, "list", "--compartment-id", compartment, "--all")

    out = {}
    lists = listed("network", "security-list")
    databases = listed("db", "autonomous-database")
    buckets = listed("os", "bucket")
    policies = listed("iam", "policy")
    # The code makes all of these, so an empty answer means we weren't shown them.
    if not (lists and databases and buckets and policies):
        raise CheckError("Oracle listed nothing where the code has something")
    for item in lists:
        if item["ingress-security-rules"] is None:  # held back from us, so it can't be called clean
            raise CheckError("Oracle didn't show what the security lists let in")
        if item["ingress-security-rules"]:
            out[f"ingress-{plain(item['display-name'])}"] = f"{plain(item['display-name'])} now lets traffic in"
    for item in listed("network", "internet-gateway"):
        name = plain(item["display-name"])
        out[f"gateway-{name}"] = f"an internet gateway, {name}, has appeared"
    for item in listed("network", "subnet"):
        if not item["prohibit-public-ip-on-vnic"]:
            out[f"subnet-{plain(item['display-name'])}"] = f"{plain(item['display-name'])} now allows public addresses"
    out |= check_buckets(oracle, [item["name"] for item in buckets])
    for item in databases:
        name = plain(item["display-name"])
        allowed = item.get("whitelisted-ips") or []
        if not allowed or any(str(a).startswith("0.0.0.0") for a in allowed):
            out[f"open-{name}"] = f"the database {name} no longer limits who may connect"
        elif len(allowed) > 2:
            out[f"wider-{name}"] = f"the database {name} lets in more addresses than the code gives it"
        if not item.get("is-mtls-connection-required"):
            out[f"mtls-{name}"] = f"the database {name} no longer asks for a certificate"
        if not item.get("is-free-tier"):
            out[f"paid-{name}"] = f"the database {name} is no longer free"
    # Counted, not named: a sign-in that may only look at instances isn't told their names.
    machines = [item.get("lifecycle-state") for item in listed("compute", "instance")]
    machines = [state for state in machines if state not in ("TERMINATING", "TERMINATED")]
    if len(machines) != 1:
        out["machines"] = f"the code has one machine, the watchman, and Oracle lists {len(machines)}"
    elif machines != ["RUNNING"]:
        out["stopped"] = "the watchman isn't running"
    names = {p["name"] for p in policies}
    for extra in sorted(names - POLICIES):
        out[f"policy-{plain(extra)}"] = f"a permission the code doesn't have, {plain(extra)}, is there"
    for missing in sorted(POLICIES - names):
        out[f"nopolicy-{missing}"] = f"the permission {missing} has gone"
    if any(re.search(r"\bany-user\b|\ball-resources\b", s) for p in policies for s in p["statements"]):
        out["broad"] = "a permission now covers everyone or everything"
    return out


def summarise(results: dict[str, Any], before: dict[str, Any], now: datetime) -> dict[str, Any]:
    """The journal's entry. A part that couldn't be checked carries over what was last known."""
    checked = dict(before.get("checked", {}))
    findings = dict(before.get("findings", {}))
    seen = before.get("devices", {})
    unchecked = {}
    for part, result in results.items():
        if isinstance(result, str):
            unchecked[part] = result
            continue
        if part == "tailnet":
            result, seen = result
        checked[part] = now.isoformat(timespec="seconds")
        findings[part] = result
    return {"checked": checked, "unchecked": unchecked, "findings": findings, "devices": seen}


def parts(entry: dict[str, Any]) -> list[str]:
    return [*PARTS, *(p for p in OPTIONAL if p in entry["checked"] or p in entry["unchecked"])]


def gauges(entry: dict[str, Any], now: datetime) -> list[textfile.Gauge]:
    out = [textfile.Gauge("platform_infrastructure_checked_timestamp_seconds", "When a part was last checked.",
                          datetime.fromisoformat(entry["checked"][part]).timestamp() if part in entry["checked"] else 0.0,
                          {"part": part}) for part in parts(entry)]
    return out + [textfile.Gauge("platform_infrastructure_finding", "Something in the infrastructure to look at.", 1.0,
                                 {"part": part, "finding": key[:60], "what": what[:128]})
                  for part, found in entry["findings"].items() for key, what in found.items()]


def lines(entry: dict[str, Any]) -> list[str]:
    out = []
    for part in parts(entry):
        if part in entry["unchecked"]:
            out.append(f"FAIL  {part}: {entry['unchecked'][part]}")
            continue
        found = entry["findings"].get(part, {})
        out.append(f"ok    {part}: {len(found)} to look at")
        out += [f"      {what}" for what in found.values()]
    return out


def look(args: argparse.Namespace, seen: dict[str, str], now: datetime) -> dict[str, Callable[[], Any]]:
    def oracle() -> Oracle | None:
        return Oracle(args.oci, args.oci_config) if args.compartment else None

    out: dict[str, Callable[[], Any]] = {
        "vm": lambda: check_vm(args.colima, now),
        "tailnet": lambda: check_tailnet(args.tailscale, seen, now),
        "github": check_github,
        "oracle": lambda: check_oracle(oracle(), args.compartment),
        "oracle-alarms": lambda: check_alarms(oracle(), args.compartment, args.tenancy),
    }
    if args.azure and args.azure.is_file():
        out["azure"] = lambda: azure_watch.check(args.azure)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.infrastructure", description=__doc__.splitlines()[0])
    parser.add_argument("--colima", required=True)
    parser.add_argument("--tailscale", required=True)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--textfile-dir", type=Path, required=True)
    parser.add_argument("--oci", default="")
    parser.add_argument("--oci-config", default="")
    parser.add_argument("--compartment", default="", help="the platform's compartment, once the installer knows it")
    parser.add_argument("--tenancy", default="", help="the account's root, where the spend alarm and events rule are")
    parser.add_argument("--azure", type=Path, help="the look-only Azure sign-in, if there is one")
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    print(f"Infrastructure check, {now.isoformat(timespec='seconds')}", flush=True)
    with Journal(args.journal) as journal:
        last = None
        for last in journal.events(kind=KIND):
            pass
        before = last.payload if last else {}
        checks = look(args, before.get("devices", {}), now)
        entry = summarise({part: attempt(part, check) for part, check in checks.items()}, before, now)
        journal.append(ACTOR, KIND, entry)
    textfile.write(args.textfile_dir, FILE, gauges(entry, now))
    print("\n".join(lines(entry)), flush=True)
    return 1 if entry["unchecked"] else 0


if __name__ == "__main__":
    sys.exit(runs.measured("infrastructure", main))
