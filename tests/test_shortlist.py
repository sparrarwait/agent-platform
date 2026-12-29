"""The most a shortlist could get right, in totals only."""

from agent_platform.evals import shortlist

MESSAGE = "On the roadmap:\n- backups: Nightly backups.\n- kill-switch: Stop every agent.\n\nThe idea:\nA way to stop an agent."


def test_totals_and_never_a_case():
    cases = [{"id": "secret-one", "message": MESSAGE, "expected": {"must": ["kill-switch"], "may": []}},
             {"id": "other", "message": MESSAGE, "expected": {"must": [], "may": []}}]
    text = shortlist.totals(cases)
    assert "2 cases, 1 need an entry, 1 need none" in text and "     3  " in text
    assert "secret-one" not in text and "stop an agent" not in text
