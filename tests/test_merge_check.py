"""What a change may not bring in, and what must pass before a merge (B245 to B248)."""

from __future__ import annotations

import importlib.util
import re
import subprocess
from datetime import date
from pathlib import Path

import pytest
import yaml

from agent_platform import merge_check as m
from agent_platform.host import patching, update
from agent_platform.host.patching import CheckError
from agent_platform.pages import APP_PORT, APP_ROUTES, DOORS, HOME_PORT, ROADMAP_PORT

ROOT = Path(__file__).resolve().parent.parent
TODAY = date(2026, 12, 24)
OLD, NEW, LATER = "grafana/grafana:13.4.0@sha256:a", "grafana/grafana:13.4.1@sha256:b", "grafana/grafana:13.4.2@sha256:c"


class Here:
    """A scanner with set answers."""

    def __init__(self, image_flaws=None, package_flaws=None, newer=()):
        self.images, self.lists, self.later = image_flaws or {}, package_flaws or {}, list(newer)

    def image(self, ref, keep):
        if ref not in self.images:
            raise CheckError("no answer")
        return self.images[ref]

    def newer(self, ref):
        return self.later

    def scan(self, *args):
        flaws = self.lists.get(Path(args[-1].partition(":")[2]).parts[-3 if "requirements/" in args[-1] else -2], {})
        return {"results": [{"packages": [{"package": {"name": n}, "groups": [{"ids": [f], "max_severity": s} for f, s in fs.items()]}
                                          for n, fs in flaws.items()]}]}


def tree(path, *refs):
    (path / "mac/x").mkdir(parents=True)
    (path / "requirements").mkdir()
    (path / "requirements/dev.txt").touch()
    (path / "mac/x/compose.yaml").write_text(yaml.safe_dump({"services": {f"s{n}": {"image": r} for n, r in enumerate(refs)}}))
    return path


@pytest.fixture
def go(tmp_path):
    def run(scanner, before=(OLD,), now=(NEW,), entries=()):
        return m.check(scanner, tree(tmp_path / "now", *now), tree(tmp_path / "before", *before), entries, TODAY)
    return run


def test_an_update_that_adds_a_serious_flaw_is_refused(go, capsys):
    assert not go(Here({OLD: {"CVE-1": 9.8}, NEW: {"CVE-1": 9.8, "CVE-2": 7.0}}))
    said = capsys.readouterr().out
    assert "FAIL  image grafana 13.4.1: CVE-2 (7.0)" in said and "1 serious flaws that we had already" in said


@pytest.mark.parametrize("flaws", [{"CVE-1": 9.8}, {}, {"CVE-1": 9.8, "CVE-2": 6.9, "CVE-3": None}])
def test_an_update_that_is_no_worse_goes_in(go, flaws):
    assert go(Here({OLD: {"CVE-1": 9.8}, NEW: flaws}))


def test_an_image_we_already_run_never_blocks_a_change(go):
    assert go(Here(), before=(OLD,), now=(OLD,)), "the nightly check deals with it, and nothing here is scanned"


def test_a_new_image_is_refused_only_for_what_a_newer_release_fixes(go):
    flaws = {NEW: {"CVE-1": 9.8, "CVE-2": 8.0}, LATER: {"CVE-1": 9.8}}
    assert m.new_image(Here(flaws, newer=[LATER]), NEW, set()) == ({"CVE-2": 8.0}, {"CVE-1": 9.8})
    assert go(Here(flaws), before=())


def test_an_image_that_cannot_be_checked_is_refused(go, capsys):
    assert not go(Here({OLD: {}}))
    assert "couldn't be checked: no answer" in capsys.readouterr().out


def test_a_package_answers_for_any_flaw_it_brings_and_no_other(go, capsys):
    before = {"yaml": {"CVE-1": "9.8"}}
    assert go(Here(package_flaws={"before": before, "now": before}), now=(OLD,))
    capsys.readouterr()


@pytest.mark.parametrize("flaw", ["CVE-2", "MAL-2026-1"])
def test_a_new_flaw_in_a_package_is_refused_even_without_a_score(go, capsys, flaw):
    assert not go(Here(package_flaws={"now": {"yaml": {flaw: ""}}}), now=(OLD,))
    assert f"FAIL  package yaml: {flaw} (not scored)" in capsys.readouterr().out


def test_an_accepted_flaw_goes_in_until_its_date(go, tmp_path):
    entry = {"program": "grafana", "flaw": "CVE-2", "why": "x", "agreed": date(2026, 12, 1), "until": TODAY}
    flaws = {OLD: {}, NEW: {"CVE-2": 9.0}}
    assert go(Here(flaws), entries=[entry])
    late = entry | {"until": date(2026, 12, 23)}
    assert not m.check(Here(flaws), tmp_path / "now", tmp_path / "before", [late], TODAY)


def test_the_nightly_run_counts_every_flaw(tmp_path, capsys):
    now = tree(tmp_path / "now", NEW)
    assert not m.check(Here(package_flaws={"now": {"yaml": {"CVE-1": "5.0"}}}), now, None, [], TODAY)


def test_every_package_list_and_image_is_looked_at():
    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    held = [f for f in tracked if re.search(r"(^|/)(uv\.lock|package-lock\.json|requirements[^/]*\.txt|poetry\.lock)$", f)
            or (f.startswith("requirements/") and f.endswith(".txt"))]
    assert {str(p.relative_to(ROOT)) for p in m.package_lists(ROOT)} == set(held)
    composed = {f for f in tracked if re.search(r"compose\.ya?ml$", f)}
    assert composed == {str(p.relative_to(ROOT)) for p in ROOT.glob("mac/*/compose.yaml")}
    assert not [f for f in tracked if "Dockerfile" in f], "a Dockerfile's base image isn't checked yet"


def test_what_was_there_before_is_read_from_git(tmp_path):
    m.unpack("HEAD", tmp_path)
    assert {p.relative_to(tmp_path) for p in m.package_lists(tmp_path)} == {p.relative_to(ROOT) for p in m.package_lists(ROOT)}
    assert all(p.is_file() for p in m.package_lists(tmp_path)) and len(m.image_refs(tmp_path)) >= 9


# --- what must pass ----------------------------------------------------------------------------

def jobs():
    """Every check that a pull request runs, by the name GitHub gives it."""
    out = {}
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        flow = yaml.safe_load(path.read_text())
        if "pull_request" not in flow[True]:  # YAML reads "on" as true
            continue
        for key, job in flow["jobs"].items():
            name = job.get("name", key)
            for language in job.get("strategy", {}).get("matrix", {}).get("language", [None]):
                out[f"{name} ({language})" if language else name] = job
    return out


def test_every_check_on_a_pull_request_is_compulsory():
    text = (ROOT / "infra/github/variables.tf").read_text().split('"required_checks"')[1]
    required = set(re.findall(r'"([^"]+)"', text.split("default = [")[1].split("]")[0]))
    assert required == set(jobs()) == update.REQUIRED
    assert re.search(r'required_code_scanning_tool \{\s*tool\s*= "CodeQL"', (ROOT / "infra/github/main.tf").read_text())


def test_no_compulsory_check_can_be_skipped():
    """GitHub counts a skipped job as passed, and one that never starts blocks every merge."""
    for name, job in jobs().items():
        assert "if" not in job and "needs" not in job and not job.get("continue-on-error"), name
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        assert not (yaml.safe_load(path.read_text())[True].get("pull_request") or {}), f"{path.name}: runs for every change"


def test_new_scanner_rules_scan_everything_and_are_remembered_only_after_a_pass():
    """B257. `scan` runs every job of security.yml, and called that way it sees the timetable as its cause."""
    flows = {p.stem: yaml.safe_load(p.read_text()) for p in (ROOT / ".github/workflows").glob("*.yml")}
    sweep, security = flows["sweep"], flows["security"]
    assert set(sweep[True]) == {"schedule", "workflow_dispatch"} and "workflow_call" in security[True]
    assert sweep["jobs"]["scan"]["uses"] == "./.github/workflows/security.yml"
    assert sweep["jobs"]["scan"]["if"] == "needs.rules.outputs.known != 'true'"
    assert sweep["jobs"]["remember"]["needs"] == ["rules", "scan"] and "if" not in sweep["jobs"]["remember"]
    assert security["env"]["FULL"] == "${{ github.event_name == 'schedule' || github.event_name == 'workflow_dispatch' }}"
    packs = re.findall(r"--config (\S+)", str(security["jobs"]["sast"]))
    assert set(packs) == set(re.findall(r'"(p/\w+)"', (ROOT / "scripts/scanner-rules.py").read_text()))
    assert {f".github/workflows/{n}.yml" for n in ("security", "sweep")} == set(patching.SCANS.values())
    named = {job.get("name") for job in security["jobs"].values()}
    assert patching.FLAW_JOBS <= named


def test_sonarqube_cloud_is_given_no_key():
    text = "".join(p.read_text() for p in (ROOT / ".github/workflows").glob("*.yml"))
    assert "secrets." not in text, "no credential is kept in the pipeline (B33, B248)"
    held = dict(line.split("=") for line in (ROOT / ".sonarcloud.properties").read_text().splitlines() if "=" in line)
    for folder in (held["sonar.sources"] + "," + held["sonar.tests"]).split(","):
        assert (ROOT / folder).is_dir(), folder


# --- attacking our own pages (B247) --------------------------------------------------------------

@pytest.fixture(scope="module")
def zap():
    spec = importlib.util.spec_from_file_location("zap_pages", ROOT / "scripts/zap-pages.py")
    made = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(made)
    return made


def test_zap_is_sent_to_every_address_of_every_page(zap):
    asked = {(r["method"], r["url"]) for r in zap.requests({8300: "roadmap=x", 8302: "digest=x", 8303: "mail=x"})}
    every = {(method, f"http://localhost:{port}{path}") for port, routes in (*DOORS.values(), (APP_PORT, APP_ROUTES)) for method, path in routes}
    assert every - asked == {("POST", f"http://localhost:{port}{path}") for port, path in zap.LEFT_OUT}
    assert all(r["responseCode"] == 200 for r in zap.requests({}))


def alert(ref, risk, **instance):
    return {"alertRef": ref, "riskcode": str(risk), "alert": "Bad", "instances": [{"method": "GET", "uri": "/", **instance}]}


def test_only_the_sum_test_gets_a_second_try_and_the_second_answer_counts(zap, monkeypatch, capsys):
    sum_test = "high: Server Side Template Injection (90035) at POST /"
    answers = []
    monkeypatch.setattr(zap, "attack", lambda: answers.pop(0))
    for given, code in (([[]], 0), ([[sum_test], []], 0), ([[sum_test], [sum_test]], 1), ([[sum_test], ["other"]], 1),
                        ([[sum_test, "high: Other (1) at POST /"]], 1), ([["ZAP didn't finish"]], 1)):
        answers[:] = given
        assert zap.main() == code and answers == [], given


def test_zap_stops_a_medium_risk_and_an_accepted_one_covers_one_field_only(zap):
    def judge(port, *alerts):
        return zap.judge({"site": [{"@port": str(port), "alerts": alerts}]})
    bad, rest = judge(ROADMAP_PORT, alert("1", 3), alert("2", 2), alert("3", 1), alert("4", 0))
    assert len(bad) == 2 and len(rest) == 1
    fine = alert("6-5", 3, param="verdict", attack="change")
    assert judge(ROADMAP_PORT, fine)[0] == [] and judge(HOME_PORT, fine)[0]
    assert judge(ROADMAP_PORT, alert("6-5", 3, param="name", attack="change"))[0]
    fine["instances"].append({"method": "POST", "uri": "/", "param": "text", "attack": "/etc/passwd"})
    assert "/etc/passwd" in judge(ROADMAP_PORT, fine)[0][0]
