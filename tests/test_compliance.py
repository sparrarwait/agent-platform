"""The NIST and NCSC control map must be valid, its report current, and the checks it relies on true."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
import yaml

from agent_platform import compliance

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def built():
    return compliance.build()


def test_control_map_is_valid(built):
    _, _, problems = built
    assert not problems, "docs/compliance/controls.yaml:\n" + "\n".join(problems)


def test_report_is_up_to_date(built):
    data, cs, _ = built
    assert compliance.REPORT.read_text() == compliance.render(data, cs), (
        "docs/compliance/REPORT.md is stale: run `uv run python -m agent_platform.compliance`"
    )


def test_selection_counts_in_the_map_match_the_controls(built):
    """A selection's `why` states how many controls it covers; keep the number honest."""
    data, cs, _ = built
    for key, fw in data["frameworks"].items():
        if fw["coverage"] != "selection":
            continue
        n = sum(1 for c in cs if c.framework == key)
        assert fw["why"].split()[0] == str(n), f"{key}: `why` should start with {n}"


# --- the validator itself refuses the mistakes it is there to catch ----------------------

LIVE = {"B1", "B2"}
ENFORCED = {"B1": ["test_a.py::test_one"], "B2": []}
TESTS = {"test_a.py::test_one", "test_a.py::test_two"}
TODAY = dt.date(2026, 12, 8)


def _map(*controls, coverage="selection", **fw):
    framework = {"title": "T", "version": "1", "source": "https://example.org", "coverage": coverage,
                 "checked": "2026-12-01", "why": "1 of 2", **fw}
    return {"frameworks": {"X": framework}, "controls": list(controls)}


def _problems(data):
    return compliance.validate(data, LIVE, ENFORCED, TESTS, today=TODAY)


def test_a_well_formed_map_passes():
    assert _problems(_map({"id": "X:1", "title": "t", "status": "met", "decisions": ["B1"]})) == []


@pytest.mark.parametrize(
    ("control", "expected"),
    [
        ({"id": "X:1", "title": "t", "status": "met", "decisions": ["B2"]}, "needs at least one test"),
        ({"id": "X:1", "title": "t", "status": "met", "tests": ["test_a.py::test_gone"]}, "doesn't exist"),
        ({"id": "X:1", "title": "t", "status": "met", "decisions": ["B9"], "tests": ["test_a.py::test_two"]}, "missing or superseded"),
        ({"id": "X:1", "title": "t", "status": "partial", "decisions": ["B1"]}, "needs a `gap`"),
        ({"id": "X:1", "title": "t", "status": "gap"}, "needs a `gap`"),
        ({"id": "X:1", "title": "t", "status": "review"}, "needs a `note`"),
        ({"id": "X:1", "title": "t", "status": "met", "decisions": ["B1"], "gap": "g"}, "is `partial`"),
        ({"id": "X:1", "title": "t", "status": "done"}, "unknown status"),
        ({"id": "Y:1", "title": "t", "status": "gap", "gap": "g"}, "framework from the list"),
        ({"id": "X:1", "status": "gap", "gap": "g"}, "needs a title"),
    ],
)
def test_mistakes_are_refused(control, expected):
    problems = _problems(_map(control))
    assert any(expected in p for p in problems), problems


def test_duplicates_are_refused():
    c = {"id": "X:1", "title": "t", "status": "gap", "gap": "g"}
    assert any("more than once" in p for p in _problems(_map(c, c)))


def test_full_coverage_must_map_every_id_and_nothing_else():
    data = _map({"id": "X:1", "title": "t", "status": "gap", "gap": "g"},
                {"id": "X:9", "title": "t", "status": "gap", "gap": "g"}, coverage="full", ids=["1", "2"])
    problems = _problems(data)
    assert any("X:2: in the framework's id list but not mapped" in p for p in problems)
    assert any("X:9: mapped but not in" in p for p in problems)


def test_a_stale_standards_check_fails():
    data = _map({"id": "X:1", "title": "t", "status": "gap", "gap": "g"}, checked="2025-01-01")
    assert any("last checked" in p for p in _problems(data))


def test_evidence_combines_decision_tests_and_direct_tests_without_repeats():
    [c] = compliance.controls(
        _map({"id": "X:1", "title": "t", "status": "met", "decisions": ["B1"],
              "tests": ["test_a.py::test_one", "test_a.py::test_two"]}),
        ENFORCED,
    )
    assert c.evidence == ["test_a.py::test_one", "test_a.py::test_two"]


# --- checks added for controls that had no test (SSDF RV.1, CE security update management) -


def test_dependabot_watches_every_dependency_manifest():
    """Every lock file and compose file gets update PRs, and none waits more than a week."""
    config = yaml.safe_load((ROOT / ".github" / "dependabot.yml").read_text())
    watched = {(u["package-ecosystem"], u["directory"].rstrip("/") or "/") for u in config["updates"]}
    expected = {("github-actions", "/"), ("uv", "/")}
    expected |= {("docker-compose", "/" + str(p.parent.relative_to(ROOT))) for p in ROOT.glob("mac/**/compose.yaml")}
    assert expected <= watched, f"not watched by Dependabot: {sorted(expected - watched)}"
    for update in config["updates"]:
        assert update["schedule"]["interval"] in {"daily", "weekly"}
        # Weekly runs plus this cooldown keep updates inside Cyber Essentials' 14 days.
        assert update.get("cooldown", {}).get("default-days", 0) <= 7


def test_security_policy_offers_private_reporting():
    text = (ROOT / "SECURITY.md").read_text()
    assert "private vulnerability reporting" in text
    assert "Revoke" in text, "the leaked-credential steps must stay"


def test_a_control_is_deployed_only_when_every_decision_it_cites_is():
    data = {"controls": [
        {"id": "CSF:A", "title": "a", "status": "met", "decisions": ["B1", "B2"]},
        {"id": "CSF:B", "title": "b", "status": "met", "decisions": ["B1"]},
        {"id": "CSF:C", "title": "c", "status": "met", "tests": ["t.py::test_x"]},
    ]}
    cs = compliance.controls(data, {}, {"B1": "deployed", "B2": "built"})
    assert [c.deployed for c in cs] == [False, True, False]
    assert [compliance._running(c) for c in cs] == ["waiting for B2", "yes", ""]


def test_a_met_control_cannot_rest_on_something_not_built():
    """Six did until 23 Dec 2026, so the report counted trading limits that don't exist as met."""
    control = {"id": "X:1", "title": "t", "status": "met", "decisions": ["B1"]}
    for state, wrong in (("planned", True), ("built", False), ("deployed", False)):
        found = compliance.validate(_map(control), LIVE, ENFORCED, TESTS, today=TODAY, states={"B1": state})
        assert any("isn't built yet" in p for p in found) is wrong


def test_every_open_control_is_on_the_page_in_plain_words(built):
    """A partial, gap or review control with no sentence or heading would drop off the page (B355)."""
    _, cs, _ = built
    shown = compliance.page()
    listed = [ref for row in shown["compliance_items"] for ref in row["controls"].split(", ")]
    assert sorted(listed) == sorted(c.id for c in cs if c.status in ("partial", "gap", "review"))
    for status, column in (("met", "met"), ("partial", "partly"), ("gap", "not_met"), ("review", "you_check")):
        assert sum(s[column] for s in shown["compliance_standards"]) == sum(c.status == status for c in cs)
    assert all(s["about"] for s in shown["compliance_standards"])


@pytest.mark.parametrize("control", [{"status": "partial", "theme": "t"}, {"status": "partial", "plain": "p"},
                                     {"status": "review"}])
def test_an_open_control_without_plain_words_stops_the_page(tmp_path, control):
    (tmp_path / "docs" / "compliance").mkdir(parents=True)
    (tmp_path / "docs" / "decisions").mkdir()
    (tmp_path / "docs" / "decisions" / "enforcement.yaml").write_text("{}")
    (tmp_path / "docs" / "compliance" / "controls.yaml").write_text(yaml.safe_dump(
        {"frameworks": {"F": {"title": "F"}}, "themes": {"t": {"title": "T"}},
         "controls": [{"id": "F:1", "title": "x", **control}]}))
    with pytest.raises(ValueError, match="F:1"):
        compliance.page(tmp_path)
