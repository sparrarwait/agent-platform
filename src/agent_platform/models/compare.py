"""Compare local models on fixed cases (decisions B54, B55, B118 and B217).

vllm-metal serves one model at a time under the name "local" (B52). To compare the 4-bit
and 8-bit variants of the same model:

    python -m agent_platform.models.compare run --label 4bit --journal J
    (switch the served variant with the playbook: -e local_model_variant=qwen3-8b)
    python -m agent_platform.models.compare run --label 8bit --journal J
    python -m agent_platform.models.compare report --journal J

Each run sends every case of every test to the OpenAI-compatible endpoint, scores the answers
with deterministic checks (never another model), measures latency and tokens per second, and
appends one `model.eval` event to the journal for each test. `report` prints the latest run for
each label, side by side, for runs made with the same questions. `--test` picks one of:

    short-questions       config/model-eval.yaml
    exact-instructions    config/model-eval-instructions.yaml, a sample of IFEval
    long-documents        made by longtext.py

Standard library only on the Mac: Ansible deploys the case files as JSON next to the code
(PyYAML is only needed to read the YAML original in the repo). Only talks to a model on
this machine.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import statistics
import sys
import time
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from agent_platform.journal import Journal
from agent_platform.models import follow, longtext

ACTOR = "spiffe://platform/system/model-eval"
KIND = "model.eval"
CHECKS = frozenset({"equals", "contains_all", "excludes", "regex", "json", "follows"})
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_BASE_URL = "http://127.0.0.1:8000/v1"
# Repo: <repo>/config/model-eval.yaml. Mac: /opt/agent-platform/config/model-eval.json,
# deployed by the local_models role beside lib/.
_CONFIG = Path(__file__).resolve().parents[3] / "config"
FILES = {"short-questions": "model-eval", "exact-instructions": "model-eval-instructions"}
TESTS = (*FILES, "long-documents")
LABEL = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
CASE_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
EXCERPT = 200
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)

# POST a JSON body to a URL and return the decoded JSON reply (GET when body is None).
Transport = Callable[[str, "dict[str, Any] | None", float], "dict[str, Any]"]
Clock = Callable[[], float]


class SuiteError(ValueError):
    """The case file is malformed."""


@dataclass(frozen=True)
class Case:
    id: str
    prompt: str
    check: str
    expected: Any


@dataclass(frozen=True)
class Suite:
    version: int
    system: str
    cases: tuple[Case, ...]
    sha256: str
    max_tokens: int = 256


@dataclass(frozen=True)
class CaseResult:
    id: str
    passed: bool
    latency_s: float
    completion_tokens: int
    answer: str
    error: str = ""


def load_suite(path: str | Path) -> Suite:
    path = Path(path)
    if path.suffix == ".json":
        data = json.loads(path.read_text())
    else:
        import yaml  # noqa: PLC0415 - only the repo's YAML original needs it

        data = yaml.safe_load(path.read_text())
    return parse(data)


def load_test(test: str, config: Path = _CONFIG) -> Suite:
    """One of TESTS, from the repo's YAML or the JSON that Ansible made of it."""
    if test == "long-documents":
        return parse({"version": 1, "system": longtext.SYSTEM, "cases": longtext.cases()})
    deployed = config / f"{FILES[test]}.json"
    return load_suite(deployed if deployed.exists() else deployed.with_suffix(".yaml"))


def parse(data: Any) -> Suite:
    if not isinstance(data, dict) or set(data) - {"max_tokens"} != {"version", "system", "cases"}:
        raise SuiteError("a test needs exactly: version, system, cases, and may have max_tokens")
    if data["version"] != 1:
        raise SuiteError("unsupported case file version")
    if not isinstance(data["system"], str) or not data["system"].strip():
        raise SuiteError("system must be a non-empty string")
    most = data.get("max_tokens", 256)
    if type(most) is not int or not 16 <= most <= 2048:
        raise SuiteError("max_tokens must be 16 to 2048")
    if not isinstance(data["cases"], list) or not data["cases"]:
        raise SuiteError("cases must be a non-empty list")
    cases, seen = [], set()
    for item in data["cases"]:
        if not isinstance(item, dict) or set(item) != {"id", "prompt", "check", "expected"}:
            raise SuiteError(f"each case needs exactly id, prompt, check, expected: {item!r}")
        cid, prompt, check, expected = item["id"], item["prompt"], item["check"], item["expected"]
        if not isinstance(cid, str) or not CASE_ID.match(cid) or cid in seen:
            raise SuiteError(f"bad or duplicate case id: {cid!r}")
        seen.add(cid)
        if not isinstance(prompt, str) or not prompt.strip():
            raise SuiteError(f"{cid}: prompt must be a non-empty string")
        if check not in CHECKS:
            raise SuiteError(f"{cid}: unknown check {check!r}")
        _validate_expected(cid, check, expected)
        cases.append(Case(cid, prompt.strip(), check, expected))
    # Hash the parsed content, so the YAML original and its deployed JSON match.
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return Suite(1, data["system"].strip(), tuple(cases), hashlib.sha256(canonical.encode()).hexdigest(), most)


def _validate_expected(cid: str, check: str, expected: Any) -> None:
    if check in ("equals", "regex"):
        ok = isinstance(expected, str) and expected != ""
        if ok and check == "regex":
            try:
                re.compile(expected)
            except re.error as exc:
                raise SuiteError(f"{cid}: bad regex: {exc}") from None
    elif check in ("contains_all", "excludes"):
        ok = isinstance(expected, list) and bool(expected) and all(isinstance(s, str) and s for s in expected)
    elif check == "follows":
        ok = follow.valid(expected)
    else:  # json
        ok = isinstance(expected, dict) and bool(expected)
    if not ok:
        raise SuiteError(f"{cid}: expected has the wrong shape for check {check!r}")


def clean(answer: str) -> str:
    """Drop any reasoning block and surrounding whitespace or code fences."""
    text = _THINK.sub("", answer).strip()
    fenced = re.fullmatch(r"```[a-zA-Z]*+\n?(.*)```", text, re.DOTALL)
    return fenced.group(1).strip() if fenced else text


def _norm(value: Any) -> Any:
    return value.strip().lower() if isinstance(value, str) else value


def score(case: Case, answer: str) -> bool:
    text = clean(answer)
    low = text.lower()
    match case.check:
        case "equals":
            return low.rstrip(".") == case.expected.strip().lower()
        case "contains_all":
            return all(s.lower() in low for s in case.expected)
        case "excludes":
            return bool(text) and not any(s.lower() in low for s in case.expected)
        case "regex":
            return re.fullmatch(case.expected, text) is not None
        case "follows":
            return not follow.broken(case.expected, text)
        case "json":
            try:
                got = json.loads(text)
            except ValueError:
                return False
            if not isinstance(got, dict):
                return False
            return all(k in got and _norm(got[k]) == _norm(v) for k, v in case.expected.items())
    return False  # pragma: no cover - load_suite rejects unknown checks


def check_local(base_url: str) -> str:
    parts = urlsplit(base_url)
    if parts.scheme != "http" or parts.hostname not in LOCAL_HOSTS or parts.username or parts.query:
        raise ValueError(f"only a model on this machine may be evaluated, not {base_url!r}")
    return base_url.rstrip("/")


def http_transport(url: str, body: dict[str, Any] | None, timeout: float) -> dict[str, Any]:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    # No proxy: the request must stay on this machine.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        reply = json.loads(resp.read(1_000_000))
    if not isinstance(reply, dict):
        raise ValueError("model server returned something other than a JSON object")
    return reply


def served_model(base_url: str, transport: Transport, timeout: float = 10.0) -> str:
    """The weights behind the served name, as vLLM reports them in /v1/models."""
    reply = transport(f"{base_url}/models", None, timeout)
    for entry in reply.get("data", []):
        if isinstance(entry, dict) and entry.get("id") == "local":
            return str(entry.get("root") or entry["id"])
    raise ValueError("the server is not serving a model named 'local'")


def run_case(case: Case, suite: Suite, base_url: str, transport: Transport, clock: Clock,
             *, model: str = "local", timeout: float = 120.0) -> CaseResult:
    body = {
        "model": model,
        "messages": [{"role": "system", "content": suite.system}, {"role": "user", "content": case.prompt}],
        "temperature": 0,
        "seed": 0,
        "max_tokens": suite.max_tokens,
        # Qwen3 thinks by default; the cases measure direct answers.
        "chat_template_kwargs": {"enable_thinking": False},
    }
    start = clock()
    try:
        reply = transport(f"{base_url}/chat/completions", body, timeout)
        answer = reply["choices"][0]["message"]["content"] or ""
        tokens = int(reply.get("usage", {}).get("completion_tokens", 0))
    except Exception as exc:  # noqa: BLE001 - a failed call is a failed case, not a crash
        return CaseResult(case.id, False, round(clock() - start, 3), 0, "", type(exc).__name__)
    latency = clock() - start
    return CaseResult(case.id, score(case, answer), round(latency, 3), max(tokens, 0), clean(answer)[:EXCERPT])


def summarise(results: Sequence[CaseResult]) -> dict[str, Any]:
    latencies = sorted(r.latency_s for r in results)
    total_time = sum(latencies)
    tokens = sum(r.completion_tokens for r in results)
    return {
        "passed": sum(r.passed for r in results),
        "total": len(results),
        "pass_rate": round(sum(r.passed for r in results) / len(results), 3) if results else 0.0,
        "latency_p50_s": round(statistics.median(latencies), 3) if latencies else 0.0,
        "latency_p95_s": round(latencies[min(len(latencies) - 1, int(0.95 * len(latencies)))], 3) if latencies else 0.0,
        "tokens_per_s": round(tokens / total_time, 1) if total_time > 0 else 0.0,
        "errors": sum(bool(r.error) for r in results),
    }


def tagged(weights: str, tag: str) -> str:
    """The name a trial with other settings is scored under, so it never passes for the model as it runs (B219)."""
    return f"{weights} ({tag})" if tag else weights


def run(suite: Suite, label: str, *, test: str = "short-questions", base_url: str = DEFAULT_BASE_URL, transport: Transport = http_transport,
        clock: Clock = time.monotonic, tag: str = "") -> dict[str, Any]:
    if not LABEL.match(label):
        raise ValueError(f"bad label {label!r}")
    base = check_local(base_url)
    model = tagged(served_model(base, transport), tag)
    results = [run_case(c, suite, base, transport, clock) for c in suite.cases]
    return {
        "label": label,
        "test": test,
        "model": model,
        "suite_sha256": suite.sha256,
        "summary": summarise(results),
        "cases": [asdict(r) for r in results],
    }


def record(journal: Journal, result: dict[str, Any]) -> int:
    return journal.append(ACTOR, KIND, result).seq


def latest_by_label(journal: Journal, suite_sha256: str | None = None) -> dict[str, dict[str, Any]]:
    latest: dict[str, dict[str, Any]] = {}
    for event in journal.events(kind=KIND):
        p = event.payload
        if event.actor == ACTOR and (suite_sha256 is None or p.get("suite_sha256") == suite_sha256):
            latest[p["label"]] = p
    return latest


def report(runs: dict[str, dict[str, Any]]) -> str:
    if not runs:
        return "No model.eval runs with these questions yet."
    labels = sorted(runs)
    rows = [("", *labels), ("model", *(runs[l]["model"] for l in labels))]
    for key in ("pass_rate", "passed", "latency_p50_s", "latency_p95_s", "tokens_per_s", "errors"):
        rows.append((key, *(str(runs[l]["summary"][key]) for l in labels)))
    case_ids = [c["id"] for c in runs[labels[0]]["cases"]]
    for cid in case_ids:
        marks = []
        for l in labels:
            hit = next((c for c in runs[l]["cases"] if c["id"] == cid), None)
            marks.append("-" if hit is None else ("pass" if hit["passed"] else "FAIL"))
        rows.append((cid, *marks))
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    return "\n".join("  ".join(str(v).ljust(w) for v, w in zip(r, widths)).rstrip() for r in rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.models.compare", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_run = sub.add_parser("run", help="evaluate the model being served now")
    p_run.add_argument("--label", required=True, help="e.g. 4bit or 8bit")
    p_run.add_argument("--base-url", default=DEFAULT_BASE_URL)
    p_run.add_argument("--tag", default="", help="a setting that differs from how the model runs (B219)")
    p_rep = sub.add_parser("report", help="compare the latest run per label")
    for p in (p_run, p_rep):
        p.add_argument("--journal", required=True, type=Path)
        p.add_argument("--test", choices=TESTS, help="only this one")
        p.add_argument("--config", default=_CONFIG, type=Path, help="where the case files are")
    args = parser.parse_args(argv)
    suites = {t: load_test(t, args.config) for t in ([args.test] if args.test else TESTS)}
    with Journal(args.journal) as journal:
        for test, suite in suites.items():
            print(f"--- {test}")
            if args.command == "run":
                result = run(suite, args.label, test=test, base_url=args.base_url, tag=args.tag)
                seq = record(journal, result)
                s = result["summary"]
                print(f"{args.label} ({result['model']}): {s['passed']}/{s['total']} passed, "
                      f"p50 {s['latency_p50_s']}s, {s['tokens_per_s']} tokens/s; journal event {seq}", flush=True)
            print(report(latest_by_label(journal, suite.sha256)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
