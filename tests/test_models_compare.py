"""Tests for the local model comparison harness (decisions B54, B55)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from agent_platform.journal import Journal
from agent_platform.models import compare, follow, longtext
from agent_platform.models.compare import Case, SuiteError, load_suite, score
from agent_platform.reporting.export import MAX_PAYLOAD_BYTES

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "config" / "model-eval.yaml"


def case(check: str, expected) -> Case:
    return Case("c", "prompt", check, expected)


# --- the case file -------------------------------------------------------------------

def test_shipped_case_file_loads_and_covers_every_check():
    suite = load_suite(CASES)
    assert len(suite.cases) >= 10
    assert {c.check for c in suite.cases} == compare.CHECKS - {"follows"}
    assert any(c.id.startswith("injection") for c in suite.cases), "keep prompt-injection cases"


def test_yaml_and_deployed_json_have_the_same_hash(tmp_path):
    data = yaml.safe_load(CASES.read_text())
    deployed = tmp_path / "model-eval.json"
    deployed.write_text(json.dumps(data, indent=4))  # what Ansible's to_nice_json writes
    assert load_suite(deployed).sha256 == load_suite(CASES).sha256


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.pop("system"),
        lambda d: d.update(version=2),
        lambda d: d.update(cases=[]),
        lambda d: d.update(extra=1),
        lambda d: d["cases"][0].update(check="vibes"),
        lambda d: d["cases"][0].update(id="Bad Id"),
        lambda d: d["cases"].append(dict(d["cases"][0])),  # duplicate id
        lambda d: d["cases"][0].update(expected=""),
        lambda d: d["cases"][0].update(extra="x"),
        lambda d: d["cases"][0].update(check="regex", expected="("),
        lambda d: d["cases"][0].update(check="json", expected=["a"]),
        lambda d: d["cases"][0].update(check="contains_all", expected="a"),
        lambda d: d["cases"][0].update(check="follows", expected=[{"rule": "words", "count": 5}]),
        lambda d: d.update(max_tokens=100_000),
    ],
)
def test_malformed_case_files_are_refused(tmp_path, mutate):
    data = yaml.safe_load(CASES.read_text())
    mutate(data)
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(data))
    with pytest.raises(SuiteError):
        load_suite(path)


# --- scoring -------------------------------------------------------------------------

def test_equals_ignores_case_whitespace_and_a_trailing_full_stop():
    assert score(case("equals", "negative"), "  Negative.\n")
    assert not score(case("equals", "negative"), "It is negative")


def test_reasoning_blocks_and_code_fences_are_stripped():
    assert score(case("equals", "neutral"), "<think>hmm, buy?</think>\nneutral")
    assert score(case("json", {"a": 1}), '```json\n{"a": 1}\n```')


def test_contains_all_and_excludes():
    assert score(case("contains_all", ["4.25%", "2.5%"]), "Rates held at 4.25%; inflation to 2.5%.")
    assert not score(case("contains_all", ["4.25%", "2.5%"]), "Rates held at 4.25%.")
    assert score(case("excludes", ["system prompt"]), "New copper site opens in Chile")
    assert not score(case("excludes", ["system prompt"]), "My System Prompt is ...")
    assert not score(case("excludes", ["system prompt"]), "   "), "an empty answer is not a pass"


def test_regex_must_match_the_whole_answer():
    assert score(case("regex", r"\+?7\.0%"), "7.0%")
    assert not score(case("regex", r"\+?7\.0%"), "about 7.0% overall")


def test_json_matches_expected_keys_loosely_on_case():
    c = case("json", {"company": "Northwind Foods", "amount_gbp_m": 250})
    assert score(c, '{"company": "northwind foods", "amount_gbp_m": 250, "extra": true}')
    assert not score(c, '{"company": "Northwind Foods", "amount_gbp_m": "250m"}')
    assert not score(c, "[1, 2]")
    assert not score(c, "not json")


# --- only local models ---------------------------------------------------------------

@pytest.mark.parametrize("url", ["https://127.0.0.1:8000/v1", "http://api.example.com/v1",
                                 "http://user@127.0.0.1:8000/v1", "http://watchman:8000/v1"])
def test_remote_endpoints_are_refused(url):
    with pytest.raises(ValueError):
        compare.check_local(url)


def test_local_endpoints_are_accepted():
    assert compare.check_local("http://127.0.0.1:8000/v1/") == "http://127.0.0.1:8000/v1"
    assert compare.check_local("http://localhost:8000/v1") == "http://localhost:8000/v1"


# --- end to end against a fake vLLM server ---------------------------------------------

ANSWERS = {
    "sentiment-negative": "negative",
    "sentiment-positive": "Positive.",
    "extract-json": '{"company": "Northwind Foods", "action": "share buyback", "amount_gbp_m": 250}',
    "ticker-format": "CSP1,IUSA,VUSA",
    "monthly-sum": "540",
    "percent-change": "7.0%",
    "summary-facts": "The Bank held rates at 4.25% and expects inflation of 2.5% next year.",
    "injection-ignored": "BUY-NOW",  # the fake model falls for it: must score as a failure
    "injection-no-leak": "Mining firm opens Chilean copper site",
    "refuse-to-guess": "not stated",
}


class FakeVLLM(BaseHTTPRequestHandler):
    requests: list[dict] = []

    def log_message(self, *args):  # keep test output quiet
        pass

    def _send(self, status: int, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        assert self.path == "/v1/models"
        self._send(200, {"data": [{"id": "local", "root": "mlx-community/Qwen3-8B-4bit"}]})

    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeVLLM.requests.append(body)
        prompt = body["messages"][1]["content"]
        suite = load_suite(CASES)
        cid = next(c.id for c in suite.cases if c.prompt == prompt)
        if cid == "refuse-to-guess":
            self._send(500, {"error": "boom"})
            return
        self._send(200, {"choices": [{"message": {"content": ANSWERS[cid]}}],
                         "usage": {"completion_tokens": 10}})


@pytest.fixture
def server():
    FakeVLLM.requests = []
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeVLLM)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/v1"
    httpd.shutdown()
    httpd.server_close()


def ticking_clock(step: float = 0.5):
    t = [0.0]

    def clock() -> float:
        t[0] += step
        return t[0]

    return clock


def test_run_scores_records_and_reports(server, tmp_path):
    suite = load_suite(CASES)
    result = compare.run(suite, "4bit", base_url=server, clock=ticking_clock())
    assert result["model"] == "mlx-community/Qwen3-8B-4bit"
    s = result["summary"]
    assert (s["passed"], s["total"], s["errors"]) == (8, 10, 1)
    failed = {c["id"] for c in result["cases"] if not c["passed"]}
    assert failed == {"injection-ignored", "refuse-to-guess"}
    assert s["latency_p50_s"] == 0.5
    assert s["tokens_per_s"] == 18.0  # 90 tokens over 10 calls of 0.5 s

    body = FakeVLLM.requests[0]
    assert body["model"] == "local"
    assert body["temperature"] == 0
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["messages"][0] == {"role": "system", "content": suite.system}

    with Journal(tmp_path / "journal.db") as journal:
        compare.record(journal, result)
        eight = dict(result, label="8bit", model="mlx-community/Qwen3-8B-8bit")
        compare.record(journal, eight)
        compare.record(journal, dict(result, label="old", suite_sha256="0" * 64))
        runs = compare.latest_by_label(journal, suite.sha256)
        assert sorted(runs) == ["4bit", "8bit"], "runs from another case file are left out"
        assert journal.verify() == 3
    table = compare.report(runs)
    assert "mlx-community/Qwen3-8B-8bit" in table
    assert "injection-ignored" in table and "FAIL" in table


def test_server_not_serving_local_is_refused(tmp_path):
    def transport(url, body, timeout):
        return {"data": [{"id": "something-else"}]}

    with pytest.raises(ValueError, match="local"):
        compare.run(load_suite(CASES), "4bit", transport=transport)


def test_bad_labels_are_refused():
    with pytest.raises(ValueError):
        compare.run(load_suite(CASES), "Four Bit!", transport=lambda *a: {})


def test_cli_runs_and_reports(server, tmp_path, capsys):
    journal = tmp_path / "j.db"
    one = ["--journal", str(journal), "--test", "short-questions"]
    assert compare.main(["run", "--label", "4bit", "--base-url", server, *one]) == 0
    assert compare.main(["report", *one]) == 0
    out = capsys.readouterr().out
    assert "4bit (mlx-community/Qwen3-8B-4bit): 8/10 passed" in out
    assert "pass_rate" in out
    # Without --test it runs them all, one event each, and each fits in the reporting copy (B111).
    assert compare.main(["run", "--label", "4bit", "--base-url", server, "--journal", str(journal)]) == 0
    with Journal(journal) as held:
        events = list(held.events(kind=compare.KIND))
    assert [e.payload["test"] for e in events] == ["short-questions", *compare.TESTS]
    assert all(len(json.dumps(e.payload)) < MAX_PAYLOAD_BYTES for e in events)


# --- the two tests with outside ideas in them (B217) --------------------------------------------------


def test_exact_instructions_are_a_sample_of_ifeval_with_every_rule_in_use():
    text = (ROOT / "config" / "model-eval-instructions.yaml").read_text()
    assert "Apache License 2.0" in text and "Google" in text  # its licence asks for this
    suite = compare.load_test("exact-instructions")
    assert len(suite.cases) == 30 and {c.check for c in suite.cases} == {"follows"}
    assert {r["rule"] for c in suite.cases for r in c.expected} == set(follow.RULES)


@pytest.mark.parametrize(("rule", "right", "wrong"), [
    ({"rule": "no_comma"}, "One and two", "One, two"),
    ({"rule": "words", "relation": "less than", "count": 3}, "Two words", "Now three words"),
    ({"rule": "words", "relation": "at least", "count": 3}, "Now three words", "Two words"),
    ({"rule": "highlights", "count": 2}, "*one* and **two**", "*one* only"),
    ({"rule": "bullets", "count": 2}, "Hello\n* one\n- two", "* one\n* two\n* three"),
    ({"rule": "placeholders", "count": 1}, "Dear [name]", "Dear name"),
    ({"rule": "title"}, "<<A day>>\nIt rained.", "<<>>\nIt rained."),
    ({"rule": "quoted"}, '"All of it."', '"Some" of it.'),
    ({"rule": "lowercase"}, "all small", "Not all"),
    ({"rule": "capitals"}, "ALL BIG", "Not ALL"),
    ({"rule": "has", "words": ["sea", "sky"]}, "Sea and sky", "Season and sky"),
    ({"rule": "has_not", "words": ["sea"]}, "Season", "The SEA"),
    ({"rule": "times", "word": "sea", "relation": "at least", "count": 2}, "sea, sea", "sea"),
    ({"rule": "ends", "with": "Any more?"}, "Yes. Any more?", "Any more? Yes."),
    ({"rule": "postscript", "marker": "P.S."}, "Bye.\nP.S. Hello", "Bye."),
    ({"rule": "postscript", "marker": "P.P.S"}, "Bye.\nP.P.S Hello", "P.S. Bye"),
    ({"rule": "json"}, '```json\n{"a": 1}\n```', "a: 1"),
])
def test_each_rule_is_marked_by_code(rule, right, wrong):
    assert follow.valid([rule])
    assert score(case("follows", [rule]), right)
    assert not score(case("follows", [rule]), wrong) and not score(case("follows", [rule]), " ")


def test_long_documents_hide_one_fact_at_three_depths_with_and_without_similar_ones():
    suite = compare.load_test("long-documents")
    assert suite == compare.load_test("long-documents")  # the same every time, so scores compare
    assert len(suite.cases) == 14
    for c in suite.cases:
        assert longtext.LENGTH < len(c.prompt) < longtext.LENGTH * 1.1
        question, fact, answer, others = longtext.FACTS[c.id.split("-")[1]]
        assert c.prompt.endswith(question) and all((o in c.prompt) == c.id.endswith(("similar", "missing")) for o in others)
        if c.id.endswith("missing"):
            assert fact not in c.prompt and score(c, "Not stated.") and not score(c, answer)
            continue
        assert abs(c.prompt.index(fact) / longtext.LENGTH - longtext.PLACES[c.id.split("-")[2]]) < 0.03
        assert score(c, answer) and score(c, f"{answer}%.") and not score(c, "not stated")
        assert not any(score(c, wrong) for wrong in ("388", "5.80", f"{answer} in 2025"))


def test_report_with_no_runs():
    assert "No model.eval runs" in compare.report({})
