"""The nightly check for known security flaws (B231, B235 to B237), with stand-ins for what it asks."""

from __future__ import annotations

import json
import re
import subprocess
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from agent_platform.host import images, patching as p
from agent_platform.host.textfile import render
from agent_platform.journal import Journal

ROOT = Path(__file__).resolve().parent.parent
MAC = ROOT / "mac"
NOW = datetime(2026, 12, 24, 5, 30, tzinfo=UTC)
COMPOSE = sorted(MAC.glob("*/compose.yaml"))
REFS = sorted({image for path in COMPOSE for image in images.every(path)})
OLD = "grafana/grafana:13.4.0@sha256:" + "a" * 64


def done(out="", code=0, err=""):
    return subprocess.CompletedProcess([], code, out, err)


def group(flaw, score="", **analysis):
    return {"ids": [flaw], "aliases": [flaw], "max_severity": score,
            **({"experimental_analysis": {flaw: analysis}} if analysis else {})}


def report(**packages):
    return {"results": [{"packages": [{"package": {"name": n}, "groups": g} for n, g in packages.items()]}]}


class Here(p.Scanner):
    """A scanner with set answers: image tag -> its flaws, and the tags the registry holds."""

    def __init__(self, flaws, tags=()):
        super().__init__("osv", "docker", run=None, fetch=self.registry)
        self.flaws, self.tags, self.scanned = flaws, tags, []
        self.public = {}  # what the public list has now: flaw -> its record

    def registry(self, url, body=None, headers=None):
        if url.endswith("/querybatch"):
            return {"results": [{"vulns": [{"id": i} for i in self.public]} for _ in body["queries"]]}, {}
        if "/vulns/" in url:
            return self.public[url.rpartition("/")[2]], {}
        return ({"token": "t"} if "token" in url else {"tags": list(self.tags)}), {}

    def image(self, ref, keep):
        tag = p.parts_of(ref)[1]
        self.scanned.append((tag, keep))
        self.holds[ref] = [["Go", "stdlib", "1.30"]]
        return self.flaws[tag]


# --- how bad ----------------------------------------------------------------------------------

@pytest.mark.parametrize(("vector", "score"), [
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", 9.8),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:H", 10.0),
    ("CVSS:3.0/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H", 7.5),
    ("CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H", 7.8),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N", 6.1),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N", 0.0),
    ("CVSS:4.0/AV:N/AC:L", None), ("nonsense", None)])
def test_scores_match_the_published_examples(vector, score):
    assert p.cvss3(vector) == score


def test_a_flaw_with_only_a_word_still_counts_and_one_with_nothing_is_unrated():
    assert p.score_of({"database_specific": {"severity": "HIGH"}}) == 7.0
    assert p.score_of({}) is None
    assert p.split({"a": 9.1, "b": 6.9, "c": None}) == ({"a": 9.1}, 2)


def test_the_scan_leaves_out_what_is_unimportant_or_matched_without_a_version():
    found = p.read_scan(report(**{
        "glibc": [group("DEBIAN-CVE-2019-1", "9.8", unimportant=True), group("DEBIAN-CVE-2026-2", "7.8")],
        "github.com/grafana/loki/v3": [group("GO-2022-3", "9.8")],
        "golang.org/x/net": [group("GO-2026-4")]}), own="https://github.com/grafana/loki")
    assert found == {"glibc": {"CVE-2026-2": 7.8}, "golang.org/x/net": {"GO-2026-4": None}}


def test_the_scanner_failing_is_not_a_clean_result(tmp_path):
    scanner = p.Scanner("osv", "docker", run=lambda *a, **k: done(code=127, err="no network"))
    with pytest.raises(p.CheckError, match="no network"):
        scanner.scan("source")


# --- images -----------------------------------------------------------------------------------

def test_an_image_is_worth_a_message_only_when_a_newer_one_is_without_the_flaw():
    flaws = {"13.4.0": {"CVE-1": 9.1, "CVE-2": 7.5, "CVE-3": 5.0}, "13.4.2": {"CVE-2": 7.5}, "14.0.0": {"CVE-2": 7.5}}
    tags = ["13.4.0", "13.4.1", "13.4.2", "14.0.0", "14.1.0-beta", "latest"]
    scanner = Here(flaws, tags)
    [found] = p.check_images([OLD, OLD], scanner, {}, NOW)
    assert (found.now, found.to, found.fixed, found.other) == ("13.4.0", "13.4.2", ["CVE-1"], 1)
    assert scanner.scanned == [("13.4.0", True), ("13.4.2", False), ("14.0.0", False)]
    flaws["13.4.2"] = flaws["14.0.0"] = flaws["13.4.0"]  # newer, and no better
    [found] = p.check_images([OLD], Here(flaws, tags), {}, NOW)
    assert found.to is None and len(found.serious) == 2


HIGH, LOW = {"database_specific": {"severity": "HIGH"}}, {"database_specific": {"severity": "LOW"}}


def test_through_the_day_an_image_is_taken_apart_again_only_for_something_new():
    scanner = Here({"13.4.0": {"CVE-2": 7.5}, "13.4.2": {}}, ["13.4.0"])
    scanner.public, seen = {"A": HIGH}, {}

    def look(hours):
        scanner.scanned.clear()
        [found] = p.check_images([OLD], scanner, seen, NOW + timedelta(hours=hours))
        seen.update(json.loads(json.dumps(seen)))  # as it is after being saved
        scanner.pages.clear()
        return found, [tag for tag, _ in scanner.scanned]

    first, scanned = look(0)
    assert scanned == ["13.4.0"]
    assert look(3) == (first, [])  # the same answer, for a few seconds' work
    scanner.public = {"A": HIGH, "B": LOW, "C": {}, "D": {**HIGH, "withdrawn": "2026-12-24"}}
    assert look(5)[1] == []  # new, and not serious: the nightly check counts them
    scanner.public["E"] = HIGH
    assert look(8)[1] == ["13.4.0"] and look(9)[1] == []
    scanner.tags = ["13.4.0", "13.4.2"]  # a fix is out
    found, scanned = look(11)
    assert found.to == "13.4.2" and scanned == ["13.4.0", "13.4.2"]
    assert look(14)[1] == []
    assert look(32)[1], "each night, whatever the lists say"
    assert p.check_images([], scanner, seen, NOW) == [] and seen == {}


def test_a_flaw_scored_in_another_way_is_left_to_the_scanner():
    scanner = Here({})
    scanner.public = {"A": {"severity": [{"score": "CVSS:4.0/AV:N"}]}}
    assert scanner.serious("A")


def test_the_public_list_is_read_to_its_end():
    asked = []

    def fetch(url, body):
        asked.append(len(body["queries"]))
        first = "page_token" not in body["queries"][0]
        return {"results": [{"vulns": [{"id": f"{q['package']['name']}-{first}"}], **({"next_page_token": "t"} if first else {})}
                            for q in body["queries"]]}, {}

    scanner = p.Scanner("osv", "docker", fetch=fetch)
    assert scanner.listed([["Go", "a", "1"], ["Go", "b", "2"]]) == {"a-True", "b-True", "a-False", "b-False"}
    assert asked == [2, 2]
    with pytest.raises(p.CheckError):
        p.Scanner("osv", "docker", fetch=lambda *a: ({"results": []}, {})).listed([["Go", "a", "1"]])


def test_what_an_image_held_is_forgotten_if_it_cannot_be_read(tmp_path):
    path = tmp_path / "seen.json"
    assert p.load_seen(path) == {}
    for text in ("not json", "[]", '{"x": 1}'):
        path.write_text(text)
        assert p.load_seen(path) == {}


def test_an_image_with_nothing_serious_downloads_nothing_else():
    scanner = Here({"13.4.0": {"CVE-3": 5.0}}, ["13.4.0", "13.4.2"])
    p.check_images([OLD], scanner, {}, NOW)
    assert scanner.scanned == [("13.4.0", True)]


def test_a_newer_image_is_removed_again_and_the_one_in_use_never_is(tmp_path):
    ran = []

    def run(argv, **kwargs):
        ran.append(argv[1])
        if argv[0] == "osv":
            Path(argv[argv.index("--output-file") + 1]).write_text(json.dumps({"results": []}))
        return done()

    scanner = p.Scanner("osv", "docker", run=run, fetch=lambda *a: ({}, {}))
    scanner.image("grafana/grafana:13.4.2", keep=False)
    assert ran == ["pull", "save", "scan", "rmi"]
    ran.clear()
    scanner.image(OLD, keep=True)
    assert ran == ["save", "scan"]


@pytest.mark.parametrize(("ref", "tags", "newer"), [
    ("envoyproxy/envoy:distroless-v1.40.2", ["distroless-v1.40.3", "distroless-v1.9.9", "contrib-v1.50.0", "v1.41.0"],
     ["distroless-v1.40.3"]),
    ("openpolicyagent/opa:1.23.0-envoy-static", ["1.23.2-envoy-static", "1.23.10-envoy-static", "1.23.11"],
     ["1.23.10-envoy-static"]),
    ("ghcr.io/berriai/litellm:main-v1.83.14-stable", ["main-v1.83.14-stable", "1.108.34-lts", "1.115.0"],
     ["1.108.34-lts"]),
    ("ghcr.io/berriai/litellm:1.108.34-lts", ["main-v1.83.14-stable", "1.108.35-lts", "1.115.0"], ["1.108.35-lts"])])
def test_newer_means_the_same_kind_of_release(ref, tags, newer):
    assert [p.parts_of(r)[1] for r in Here({}, tags).newer(ref)] == newer


def test_a_project_that_renames_its_releases_is_noticed():
    with pytest.raises(p.CheckError, match="names its releases|name its releases"):
        Here({}, ["distroless-v1.40.2", "v1.43.0"]).newer("envoyproxy/envoy:distroless-v1.40.2")


def test_a_tag_that_moves_is_compared_by_fingerprint():
    ref = "python:3.12-slim@sha256:" + "a" * 64

    def fetch(url, body=None, headers=None):
        return ({"token": "t"}, {}) if "token" in url else ({}, {"docker-content-digest": "sha256:" + digest * 64})

    scanner = p.Scanner("osv", "docker", run=None, fetch=fetch)
    digest = "a"
    assert scanner.newer(ref) == []
    digest = "b"
    assert scanner.newer(ref) == ["python:3.12-slim@sha256:" + "b" * 64]


def test_the_registry_cannot_send_the_check_elsewhere():
    fetch = lambda url, *a: (({"token": "t"}, {}) if "token" in url else  # noqa: E731
                             ({"tags": ["1.0.0"]}, {"link": '<https://elsewhere.example/v2>; rel="next"'}))
    with pytest.raises(p.CheckError, match="another address"):
        p.Scanner("osv", "docker", run=None, fetch=fetch).newer("grafana/grafana:13.4.0")


def test_every_image_we_run_can_be_asked_about():
    """A new image needs its project's address, or a flaw in the program itself would be missed."""
    assert {r.partition("@")[0].rpartition(":")[0] for r in REFS} <= set(p.PROJECTS) | p.SELF_DESCRIBING
    assert all("@sha256:" in r for r in REFS)


def test_flaws_in_the_program_itself_are_asked_for_by_release():
    asked = []
    bad = [{"score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}]

    def fetch(url, body=None, headers=None):
        asked.append((body["package"]["ecosystem"], body["package"]["name"], body["version"], body.get("page_token")))
        if body["package"]["ecosystem"] == "Go":
            return {"vulns": [{"id": "GHSA-1", "aliases": ["GHSA-9"], "severity": bad, "affected": spans(("3.0.0", "3.18.0"))},
                              {"id": "GHSA-2", "severity": bad, "affected": spans(("0", "3.1.0"))}]}, {}
        return {"vulns": [{"id": f"CVE-{len(asked)}", "severity": bad}, {"id": "gone", "withdrawn": "2026-01-01"}],
                **({"next_page_token": "more"} if len(asked) == 1 else {})}, {}

    scanner = p.Scanner("osv", "docker", run=None, fetch=fetch)
    assert scanner.project("prom/prometheus", "v3.17.0") == {"CVE-1": 9.8, "CVE-2": 9.8, "GHSA-1": 9.8}
    home = "github.com/prometheus/prometheus"
    assert asked == [("GIT", f"https://{home}", "v3.17.0", None), ("GIT", f"https://{home}", "v3.17.0", "more"),
                     ("Go", home, "v3.17.0", None), ("Go", f"{home}/v3", "v3.17.0", None), ("Go", home, "v0.317.0", None)]


def spans(*pairs, end="fixed"):
    return [{"ranges": [{"events": [e for a, b in pairs for e in ({"introduced": a}, *([{end: b}] if b else []))]}]}]


@pytest.mark.parametrize(("affected", "expected"), [
    (spans(("12.0.0", "12.3.1"), ("13.0.0", "13.4.1")), True), (spans(("0", "13.4.0")), False),
    (spans(("0", "13.4.0"), end="last_affected"), True), (spans(("0", None)), False),
    (spans(("0", "1.9.2-0.20250521205822-0ba0b99665a9")), False), (spans(("13.4.1", "13.5.0")), False)])
def test_a_loose_match_counts_only_when_the_release_is_in_a_stated_range(affected, expected):
    assert p.covers({"affected": affected}, "13.4.0") is expected


# --- the other four parts ---------------------------------------------------------------------

def test_packages_are_named_with_their_version(tmp_path):
    lock = tmp_path / "r.txt"
    lock.write_text("jinja2==3.1.2 \\\n    --hash=sha256:x\nPyYAML==6.0.4\n")

    class Packages(p.Scanner):
        def packages(self, _):
            return {"Jinja2": {"CVE-1": 7.5}}

    assert [(x.name, x.now, x.fixed) for x in p.check_packages(lock, Packages("osv", "docker"))] == [("Jinja2", "3.1.2", ["CVE-1"])]


KNOWN, TRIVY = "known flaws (packages, images)", "trivy (filesystem and misconfiguration)"


def github(*runs, jobs=()):
    """What GitHub answers: (which scan, hour, how it ended, what started it)."""
    def fetch(url):
        if "/jobs" in url:
            return {"jobs": [{"name": n, "conclusion": c} for n, c in jobs]}, {}
        event = re.search(r"event=(\w+)", url)[1]
        assert "branch=main" in url
        return {"workflow_runs": [{"id": i, "path": p.SCANS[part], "created_at": f"2026-12-24T{hour:02}:17:00Z", "conclusion": end}
                                  for i, (part, hour, end, by) in enumerate(runs) if by == event]}, {}
    return p.check_scans(fetch)


def test_githubs_scans_are_dated_by_the_last_full_one_that_finished():
    found = github(("code", 3, "failure", "schedule"), ("code", 5, "success", "workflow_dispatch"),
                   ("code", 6, None, "schedule"), ("code", 7, "cancelled", "schedule"))
    assert (found["code"].at.hour, found["code"].failed) == (5, [])  # a clean run by hand clears it
    assert isinstance(found["rules"], str)


@pytest.mark.parametrize(("bad", "failed", "flaws"), [
    (["semgrep"], ["semgrep"], False), (["scan / semgrep"], ["semgrep"], False), ([], ["the run itself"], False),
    # A known flaw in a package is counted for the digest, as before. Anything else is urgent.
    ([KNOWN, TRIVY], [], True), ([KNOWN, "semgrep"], ["semgrep"], True), ([TRIVY], [TRIVY], False)])
def test_a_failed_scan_is_urgent_unless_it_only_names_known_flaws(bad, failed, flaws):
    scan = github(("code", 3, "failure", "schedule"), jobs=[("gitleaks", "success"), *((b, "failure") for b in bad)])["code"]
    assert (scan.failed, scan.flaws) == (failed, flaws)
    night = p.summarise({}, {}, [], NOW, {"code": scan, "rules": "nothing yet"})
    text = render(p.gauges(night, NOW))
    assert all(f'platform_code_scan_failed{{check="{f}",part="code"}}' in text for f in failed)
    assert ('other_flaws{part="code",program="repository"} 1' in text) is flaws
    assert 'checked_timestamp_seconds{part="rules"} 0.0' in text  # never seen, so it is reported
    later = p.summarise({}, night, [], NOW + timedelta(hours=3), {"code": "GitHub didn't answer"})
    assert later["failed"] == night["failed"] and later["checked"] == night["checked"]


UPDATES = """Software Update found the following new or updated software:
* Label: macOS Tahoe 27.2.1-26C100
\tTitle: macOS Tahoe 27.2.1, Version: 27.2.1, Size: 3000000KiB, Recommended: YES, Action: restart,
* Label: macOS Next 28.0-27A1
\tTitle: macOS Next 28.0, Version: 28.0, Size: 9000000KiB, Recommended: YES, Action: restart,
* Label: Printer-1
\tTitle: Printer, Version: 1.0, Size: 1KiB, Recommended: NO,
"""


def test_macos_reports_its_own_updates_and_not_a_new_major_version():
    def mac(listing, auto="1\n", code=0):
        answers = {"sw_vers": done("27.2\n"), "softwareupdate": done(listing, code), "defaults": done(auto)}
        return p.check_macos(lambda argv: answers[Path(argv[0]).name])

    [found] = mac(UPDATES)
    assert (found.now, found.to, found.updates_itself) == ("27.2", "27.2.1", True)
    assert mac(UPDATES, auto="0\n")[0].updates_itself is False  # then it is ours to chase from the first day
    assert mac("No new software available.") == []
    for listing, code in (("", 0), ("No new software available.", 1)):
        with pytest.raises(p.CheckError):
            mac(listing, code=code)


def watchman(**figures):
    """What Prometheus answers, by the start of the query. A figure that is None isn't there at all."""
    def fetch(url):
        query = url.partition("query=")[2]
        value = next((v for name, v in figures.items() if query.startswith(name)), None)
        return {"data": {"result": [] if value is None else [{"metric": {}, "value": [0, str(value)]}]}}, {}

    return p.check_watchman(fetch, now=NOW.timestamp)


FRESH = {"apt_package_cache_timestamp_seconds": NOW.timestamp() - 3600, "node_reboot_required": 0, "min_over_time": 0}


@pytest.mark.parametrize(("figures", "names", "serious"), [
    ({}, ["Ubuntu"], False),  # nothing waiting: Ubuntu's script then leaves the count out
    ({"apt_upgrades_pending": 2}, ["Ubuntu"], False),
    ({"apt_upgrades_pending": 3, "min_over_time": 3}, ["Ubuntu"], True),
    ({"node_reboot_required": 1}, ["Ubuntu", "The watchman"], False)])
def test_the_watchman_is_judged_on_updates_that_do_not_go_away(figures, names, serious):
    found = watchman(**FRESH | figures)
    assert [x.name for x in found] == names
    assert bool(found[0].serious) is serious


@pytest.mark.parametrize("figures", [
    {"node_reboot_required": None}, {"apt_package_cache_timestamp_seconds": None},
    {"apt_package_cache_timestamp_seconds": NOW.timestamp() - 4 * 86400}])
def test_a_watchman_that_says_nothing_or_has_an_old_list_is_not_up_to_date(figures):
    with pytest.raises(p.CheckError):
        watchman(**FRESH | figures)


def test_a_waiting_restart_is_not_said_to_happen_by_itself():
    [_, restart] = watchman(**FRESH | {"node_reboot_required": 1})
    text = render(p.gauges(p.summarise({"watchman": [restart]}, {}, [], NOW), NOW))
    assert 'severity="restart",to="a restart"' in text and 'severity="itself"' not in text


def test_homebrew_names_what_can_be_updated_and_looks_inside_the_model_server(tmp_path):
    meta = tmp_path / "vllm-metal/0.3/libexec/lib/python3.12/site-packages/vllm-0.9.dist-info/METADATA"
    meta.parent.mkdir(parents=True)
    meta.write_text("Metadata-Version: 2.4\nName: vllm\nVersion: 0.9\n\nName: not this\n")
    asked = []

    class Inside(p.Scanner):
        def packages(self, listed):
            asked.append(listed.read_text())
            return {"vllm": {"CVE-9": 9.8, "CVE-8": 4.0}}

    vulns = {"findings": [
        {"formula": "colima", "version": "0.10", "vulnerabilities": [{"id": "CVE-1", "severity": "HIGH"}]},
        {"formula": "sqlite", "version": "3.50", "vulnerabilities": [{"id": "CVE-2", "severity": "CRITICAL"},
                                                                     {"id": "CVE-3", "severity": "UNKNOWN"}]}]}
    outdated = {"formulae": [{"name": "colima", "current_version": "0.11"}, {"name": "jq", "current_version": "2"},
                             {"name": "vllm-project/vllm-metal/vllm-metal", "current_version": "0.4"}]}
    envs = []

    def run(argv, env=None, **kwargs):
        envs.append(env)
        return done(json.dumps(vulns if argv[1] == "vulns" else outdated), code=1)

    found = {x.name: x for x in p.check_software("/opt/homebrew/bin/brew", tmp_path, Inside("osv", "docker"), "/h", run)}
    assert asked == ["vllm==0.9\n"]
    assert (found["colima"].to, found["colima"].fixed) == ("0.11", ["CVE-1"])
    assert found["sqlite"].to is None and found["sqlite"].other == 1
    assert (found["vllm-metal"].to, found["vllm-metal"].fixed) == ("0.4", ["CVE-9"])
    assert all(e["HOMEBREW_NO_AUTO_UPDATE"] == "1" for e in envs)  # the nightly check never changes Homebrew
    with pytest.raises(p.CheckError, match="brew vulns"):
        p.check_software("/b/brew", tmp_path, Inside("osv", "docker"), "/h", lambda *a, **k: done("Unknown command", 1))


# --- the night's answer -----------------------------------------------------------------------

def flawed(**kwargs):
    return p.Program("images", "grafana", "13.4.0", **({"to": "13.4.2", "serious": {"CVE-1": 9.1}, "fixed": ["CVE-1"]} | kwargs))


def night(program, before=None, now=NOW, accepted=()):
    return p.summarise({"images": program if isinstance(program, str) else [program]}, before or {}, list(accepted), now)


def test_the_14_days_run_from_the_first_night_a_fix_could_be_installed():
    waiting = night(flawed(to=None, fixed=[]))
    assert p.due(waiting["programs"][0]) is None
    first = night(flawed(), waiting, NOW + timedelta(days=3))
    end = p.due(first["programs"][0])
    assert end == datetime(2027, 1, 10, tzinfo=UTC)
    blind = night(flawed(to=None, fixed=[]), first, NOW + timedelta(days=4))  # the registry was down
    again = night(flawed(), blind, NOW + timedelta(days=5))
    assert p.due(again["programs"][0]) == end
    newer = night(flawed(serious={"CVE-5": 7.0}, fixed=["CVE-5"]), again, NOW + timedelta(days=6))
    assert p.due(newer["programs"][0]) == datetime(2027, 1, 13, tzinfo=UTC)  # another flaw has its own days


def test_a_part_that_fails_keeps_last_nights_answer_and_grows_old():
    first = night(flawed())
    second = night("docker save failed", first, NOW + timedelta(days=1))
    assert second["programs"] == first["programs"] and second["checked"] == first["checked"]
    assert second["unchecked"] == {"images": "docker save failed"}
    assert p.lines(second)[1].startswith("FAIL  images")
    assert 'platform_patching_checked_timestamp_seconds{part="macos"} 0.0' in render(p.gauges(first, NOW))


@pytest.mark.parametrize(("changes", "label"), [
    ({}, "critical"), ({"serious": {"CVE-1": 8.9}}, "high"), ({"updates_itself": True}, "itself"),
    # The critical one has no fix yet, so what can be installed is only high.
    ({"serious": {"CVE-1": 7.0, "CVE-2": 9.9}}, "high")])
def test_the_label_is_that_of_what_can_be_installed(changes, label):
    text = render(p.gauges(night(flawed(**changes)), NOW))
    assert re.search(rf'due_timestamp_seconds{{[^}}]*program="grafana",severity="{label}",to="13.4.2"}}', text)


def test_the_roadmap_hears_only_of_a_serious_fix_that_is_ours_to_install():
    assert p.waiting(night(flawed())) == ["grafana"]
    for change in ({"to": None, "fixed": []}, {"updates_itself": True}, {"to": "a restart"}, {"serious": {}, "fixed": [], "other": 3}):
        assert p.waiting(night(flawed(**change))) == [], change


def test_an_accepted_flaw_is_quiet_until_its_date():
    entry = {"program": "grafana", "flaw": "CVE-1", "why": "x", "agreed": date(2026, 12, 1), "until": date(2026, 12, 25)}
    quiet = night(flawed(), accepted=[entry])
    assert quiet["programs"] == [] and len(quiet["accepted"]) == 1
    assert night(flawed(), now=NOW + timedelta(days=2), accepted=[entry])["programs"]


@pytest.mark.parametrize(("change", "message"), [
    ({"until": date(2027, 6, 1)}, "90 days"), ({"why": ""}, "needs"), ({"until": date(2026, 1, 1)}, "90 days")])
def test_an_exception_needs_a_reason_and_an_end(tmp_path, change, message):
    entry = {"program": "grafana", "flaw": "CVE-1", "why": "x", "agreed": date(2026, 12, 1), "until": date(2027, 1, 1)}
    path = tmp_path / "a.yaml"
    path.write_text(yaml.safe_dump({"accepted": [entry | change]}))
    with pytest.raises(ValueError, match=message):
        p.load_accepted(path)


def test_the_accepted_list_in_the_repository_is_valid():
    p.load_accepted(ROOT / "config" / "accepted-flaws.yaml")


def test_a_whole_night_reaches_the_journal_and_prometheus(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(p, "check_images", lambda *a: [flawed()])
    monkeypatch.setattr(p, "check_packages", lambda *a: [])
    monkeypatch.setattr(p, "check_macos", lambda: [])
    monkeypatch.setattr(p, "check_software", lambda *a: [])
    monkeypatch.setattr(p, "check_watchman", lambda: {}["surprise"])
    monkeypatch.setattr(p, "check_scans", lambda: {"code": p.Scan(NOW, ["semgrep"]), "rules": p.Scan(NOW, [])})
    args = ["--seen", str(tmp_path / "seen.json"), "--roadmap", str(tmp_path / "security.json"), "--osv", "o", "--docker", "d", "--brew", "b", "--cellar", "c", "--home", "h", "--requirements", "r",
            "--accepted", str(ROOT / "config/accepted-flaws.yaml"), "--journal", str(tmp_path / "j.db"),
            "--textfile-dir", str(tmp_path), *map(str, COMPOSE)]
    assert p.main(args) == 1 and p.main(args) == 1  # the watchman couldn't be read
    said = capsys.readouterr().out
    assert "grafana 13.4.0 -> 13.4.2 by" in said and "FAIL  watchman" in said and "failed: semgrep" in said
    assert json.loads((tmp_path / "security.json").read_text()) == {"waiting": ["grafana"]}
    with Journal(tmp_path / "j.db") as journal:
        first, second = journal.events(kind=p.KIND)
        assert journal.verify() == 2
    assert first.payload["programs"] == second.payload["programs"]
    assert "platform_patching_due_timestamp_seconds" in (tmp_path / p.FILE).read_text()


# --- the rest of the process ------------------------------------------------------------------

def test_the_mac_and_github_use_the_same_scanner():
    held = yaml.safe_load((MAC / "ansible/group_vars/all.yml").read_text())
    tools = (ROOT / "scripts/install-ci-tools.sh").read_text()
    assert re.search(r'OSV_VERSION="(\S+)"', tools)[1] == held["osv_scanner_version"]
    assert re.fullmatch(r"[0-9a-f]{64}", held["osv_scanner_sha256"])


def test_the_check_runs_through_the_day_as_the_platform_user_and_can_change_nothing():
    text = (MAC / "ansible/roles/patching/templates/patching.plist.j2").read_text()
    assert "<string>{{ platform_user }}</string>" in text and "agent_platform.host.patching" in text
    numbers = [int(n) for n in re.findall(r"<integer>(\d+)</integer>", text.split("StartCalendarInterval")[1].split("</array>")[0])]
    first, second, *rest = zip(numbers[::2], numbers[1::2], strict=True)
    assert (5, 0) < first < (7, 0)  # after the lock test, before the morning digest
    assert second < (8, 0) and len(rest) == 4  # tries again before Telegram opens, then through the day
    code = Path(p.__file__).read_text()
    assert not re.search(r'"(upgrade|install|up|--install)"', code)


def test_a_fixed_image_is_proposed_the_day_it_is_old_enough():
    """7 days of waiting and a daily look leave six of the 14 days to approve and install it."""
    for entry in yaml.safe_load((ROOT / ".github/dependabot.yml").read_text())["updates"]:
        if entry["package-ecosystem"] == "docker-compose":
            assert entry["schedule"]["interval"] == "daily" and entry["cooldown"]["default-days"] == 7
