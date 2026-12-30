"""What is kept of each agent run (decision B340)."""

from __future__ import annotations

import json
import re

import pytest
from test_ops_agent import NOW, PROMPTS, FakeAppliance, ops

from agent_platform import context, platformd
from agent_platform.agents import trail
from agent_platform.agents.appliance import MODEL_PORT, SERVICE_PORT, Appliance, ApplianceError
from agent_platform.agents.model import Block, ModelRefused, Models
from agent_platform.agents.ops import evidence

BLOCK = Block("A post", NOW, "A secret idea of the owner's.")


def models(world, **more):
    return Models("ops", world, context.load(), 1.0, PROMPTS, **more)


def test_a_call_holds_its_run_and_how_long_it_took():
    world = FakeAppliance()
    with trail.recorded(world, "ops", "digest") as kept:
        models(world).ask("local", "digest", [BLOCK], "Write it.", NOW)
    [call] = world.kinds("ops.model_call")
    assert call["run"] == kept.run and call["seconds"] >= 0


class Gateway(Appliance):
    """The real client's way of adding steps, with what is behind the gateway made up."""

    def __init__(self, fail=""):
        super().__init__(identity=None)
        self.fail, self.sent = fail, []

    def _call(self, port, method, target, body, **_):
        if self.fail and self.fail in target:
            raise ApplianceError(f"{target}: TimeoutError: a secret", 0)
        self.sent.append(body)
        return {"count": 5, "events": [], "left_out": 0, "seq": 1, "data": {"resultType": "vector", "result": []}}


def test_each_step_is_kept_in_order_with_what_went_wrong():
    gateway = Gateway(fail="/loki")
    with trail.recorded(gateway, "ops", "digest"):
        gateway.count_tokens("local", "s", "u")
        gateway.count_tokens("local", "s", "u")
        gateway.metrics('up{secret="1"}', NOW)
        with pytest.raises(ApplianceError):
            gateway.logs("a secret", NOW, NOW, 5)
    payload = gateway.sent[-1]["payload"]
    assert gateway.sent[-1]["kind"] == "ops.trail" and payload["ended"] == "done"
    assert [(s["did"], s.get("times", 1), s.get("wrong", "")) for s in payload["steps"]] == [
        ("count tokens", 2, ""), ("read measurements", 1, ""), ("read logs", 1, "no usable answer")]
    assert "secret" not in json.dumps(payload)


def test_a_run_that_stops_part_way_still_leaves_its_trail():
    gateway = Gateway()
    with pytest.raises(RuntimeError), trail.recorded(gateway, "crazy-dave", "run"):
        gateway.call(MODEL_PORT, "POST", "/v1/chat/completions", {})
        raise RuntimeError("a secret")
    assert gateway.sent[-1]["kind"] == "crazy_dave.trail" and gateway.sent[-1]["payload"]["ended"] == "stopped"
    assert "secret" not in json.dumps(gateway.sent[-1])


def test_only_looking_leaves_no_trail():
    gateway = Gateway()
    with trail.recorded(gateway, "news", "digest"):
        gateway.call(SERVICE_PORT, "GET", "/platform/journal/events?kind=news.digest")
    assert [b for b in gateway.sent if b] == []


def test_a_trail_that_cannot_be_kept_changes_nothing(capsys):
    world = FakeAppliance()
    world.down = {"journal"}
    with trail.recorded(world, "ops", "digest", patient=False):
        trail.add("read logs")
    assert world.journal == [] and "was not kept" in capsys.readouterr().out


@pytest.mark.parametrize(("setup", "wrong"), [
    (lambda w: setattr(w, "down", {"local"}), "http 503"),
    (lambda w: setattr(w, "finish", "length"), "cut short"),
    (lambda w: w.answers.update(local=""), "said nothing"),
    (lambda w: setattr(w, "tokens", 100_000), "over its limits"),
])
def test_a_call_that_fails_says_which_task_and_why(setup, wrong):
    world = FakeAppliance()
    setup(world)
    with trail.recorded(world, "ops", "digest"), pytest.raises(ModelRefused):
        models(world).ask("local", "digest", [BLOCK], "Write it.", NOW)
    [kept] = world.kinds("ops.trail")
    assert (kept["steps"][-1]["did"], kept["steps"][-1]["wrong"]) == ("local digest", wrong)


def test_the_ops_digest_leaves_a_trail():
    world = FakeAppliance()
    world.down = {"local"}
    ops(world).tick()
    assert [t["job"] for t in world.kinds("ops.trail")] == ["digest"]


def test_the_words_never_set_off_ops_own_log_search():
    """platformd logs every event, and `ops` searches the logs for trouble."""
    searched = evidence.ERRORS.split('"')[1]
    said = [trail.why(ApplianceError("x", status)) for status in (0, 403, 429, 503)]
    said += ["over its limits", "not sent", "not usable", "cut short", "said nothing", "done", "stopped",
             "wrong", "another call", "count tokens", "ask model", "engage kill switch"]
    for words in said:
        assert not re.search(searched, words), words


def test_many_quick_steps_add_up_without_drifting():
    kept = trail.Trail("ops", "digest")
    for _ in range(13):
        kept.add("read measurements", 0.06)
        kept.add("read measurements", 0.0)
    assert kept.payload("done")["steps"] == [{"did": "read measurements", "seconds": 0.8, "times": 26}]


def test_the_longest_trail_fits_in_the_journal():
    kept = trail.Trail("architecture-scout", "run")
    for n in range(1000):
        kept.add(f"read a-rather-long-host-name-number-{n}.example.org", 12345.6, "no usable answer")
    body = json.dumps({"kind": "architecture_scout.trail", "payload": kept.payload("stopped")})
    assert len(body) < platformd.MAX_BODY and kept.left_out == 800
