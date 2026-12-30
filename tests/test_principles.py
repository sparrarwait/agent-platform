"""The gate that holds decisions to the principles (B416 to B418)."""

from __future__ import annotations

import copy
import datetime as dt

import yaml

from agent_platform import principles as p

HELD, LOG, RECORD, LINES = p.principles(), p.risks(), p.record(), p.summaries()
TODAY = dt.datetime.now(dt.UTC).date()


def found(held=HELD, log=LOG, record=RECORD, lines=LINES, today=TODAY) -> str:
    return "\n".join(p.problems(held, log, record, lines, today))


def changed(what, **new):
    """A copy with its first entry changed."""
    made = copy.deepcopy(what)
    (made["principles"] if isinstance(made, dict) else made)[0].update(new)
    return made


def test_the_principles_and_the_risk_log_hold():
    assert not found(), found()
    assert len(HELD["principles"]) == 13, "a new principle, or one fewer, is a decision of its own: change B416's row too"
    assert {x["group"] for x in HELD["principles"]} == set(HELD["groups"])


def test_the_readme_and_the_architecture_page_say_what_the_file_says():
    """Run `python -m agent_platform.principles --write` after changing the principles or the risks."""
    readme = p.README.read_text()
    assert p.with_block(readme, HELD) == readme
    assert p.PAGE.read_text() == p.page(HELD, LOG, LINES)
    assert all(x["name"] in readme for x in HELD["principles"])


def test_a_new_decision_needs_a_home_under_a_principle():
    new = f"B{max(map(p.number, RECORD)) + 1}"
    assert f"{new} is new and under no principle" in found(record={**RECORD, new: "Agreed"})
    assert not found(record={**RECORD, new: "Proposed"}), "a proposal is checked once it is agreed"
    homed = {d for x in HELD["principles"] for d in x["decisions"]}
    old = next(d for d in RECORD if p.number(d) <= p.SPLIT and RECORD[d] == "Agreed" and d not in homed)
    assert old not in found(), "an earlier decision with no home is a build note, not a problem"


def test_a_decision_has_one_home_and_is_live():
    first, second = HELD["principles"][0]["decisions"][0], HELD["principles"][1]["decisions"][0]
    assert "under two principles" in found(changed(HELD, decisions=[first, second]))
    assert "isn't an agreed decision" in found(record={**RECORD, first: "Superseded by B2"})
    assert "isn't an agreed decision" in found(changed(HELD, decisions=["B9999"]))
    assert "no domain file" in found(lines={d: says for d, says in LINES.items() if d != first})
    assert "no decision under it" in found(changed(HELD, decisions=[]))


def test_a_risk_names_what_it_bends_and_is_looked_at_again():
    assert "isn't a principle" in found(log=changed(LOG, bends=["P99"]))
    assert "isn't a live decision" in found(log=changed(LOG, decisions=["B9999"]))
    assert "is missing: limits" in found(log=[{k: v for k, v in LOG[0].items() if k != "limits"}, *LOG[1:]])
    assert "why it is accepted" in found(log=changed(LOG, because=" "))
    late = str(TODAY - p.GRACE - dt.timedelta(days=1))
    assert "was due a review" in found(log=changed(LOG, review=late))
    assert not found(log=changed(LOG, review=str(TODAY - p.GRACE))), "two weeks' grace, so a holiday doesn't stop every change"
    assert "says when and why" in found(log=changed(LOG, state="closed", review=late))
    assert not found(log=changed(LOG, state="closed", closed=f"{TODAY}: no longer true", review=late))
    assert "open or closed" in found(log=changed(LOG, state="parked"))
    assert "numbered R1" in found(log=LOG[1:]), "a closed risk stays in the file"


def test_a_domains_own_principles_rest_on_the_thirteen():
    """So that there is one list of principles, and a domain's are that list applied to it."""
    homed = {d for x in HELD["principles"] for d in x["decisions"]}
    files = sorted((p.ROOT / "config/domains").glob("*.yaml"))
    loose = [(f.stem, x["decision"]) for f in files for x in yaml.safe_load(f.read_text())["principles"]
             if x["decision"] not in homed]
    assert not loose, f"put each under a principle in config/principles.yaml, or drop it from its domain: {loose}"


def test_what_bends_a_principle_shows_under_it():
    page = p.page(HELD, LOG, LINES)
    for risk in (r for r in LOG if r["state"] == "open"):
        assert f"**{risk['id']}. {risk['name']}**" in page
    assert page.count("\n| B") == sum(len(x["decisions"]) for x in HELD["principles"])
