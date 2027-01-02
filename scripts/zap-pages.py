#!/usr/bin/env python3
"""Attack our own web pages with OWASP ZAP, signed in, and fail on what it finds (decision B247).

It starts the pages service exactly as mac/pages/compose.yaml does, with made-up content and a
password of its own, on a network with no way out. ZAP reads every address in
`agent_platform.pages.DOORS`, then sends each one thousands of hostile requests. GitHub runs it when
a change touches the pages. Nothing here ever goes near the Mac, Oracle or anyone else's site (B156).

    PYTHONPATH=src python scripts/zap-pages.py

Needs Docker, about 2 GB of memory and a few minutes.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from agent_platform.home import build as home
from agent_platform.learning import build as learning
from agent_platform.pages import (
    APP_PORT,
    APP_ROUTES,
    DIGEST_PORT,
    DOORS,
    HOME_PORT,
    MAIL_PORT,
    ROADMAP_PORT,
    signin,
)
from agent_platform.pages.grouping import areas, grouped

ROOT = Path(__file__).resolve().parents[1]
# The one app has no address on the Mac, but its pages are attacked like the others (B247).
ATTACKED = {**DOORS, "app": (APP_PORT, APP_ROUTES)}
PAGES = yaml.safe_load((ROOT / "mac/pages/compose.yaml").read_text())["services"]["pages"]
# zaproxy/zap-stable 2.17.1. Dependabot can't see it here, so bump it by hand.
ZAP = "zaproxy/zap-stable@sha256:d0fa70b1d435b883ed66ab97f8b50a5406dc75e9fbaeef80a8884293c8f9437c"
PASSWORD = "only for this test"
MEDIUM = 2
NAMES = {0: "note", 1: "low", 2: "medium", 3: "high"}

# Looked at and left. Each is one alert, at one port, about one field with one value, and why.
ACCEPTED = {
    ("10055-6", HOME_PORT, "Content-Security-Policy", ""):
        "Inline styles on the home and learning pages, which are built from this repository and hold nobody "
        "else's words. Their scripts are allowed one by one.",
    ("10055-6", APP_PORT, "Content-Security-Policy", ""):
        "Inline styles on the scouts' two maps, which are sandboxed away from the app and reach nothing. Their "
        "scripts are allowed one by one, and the app's own pages are tested to take no style on trust.",
    ("6-5", ROADMAP_PORT, "verdict", "change"):
        "ZAP tries the last word of the address, /api/change, as a file name. \"change\" is also a review's verdict.",
    # Plain HTTP on purpose: it never leaves the Mac (B240). ZAP raises this on some machines and not others.
    **{("10106", port, "", ""): "The pages are plain HTTP inside one Mac." for port, _ in ATTACKED.values()},
}

# ZAP sends a sum between two marks and looks for the answer between two marks. A page that lists what was
# typed holds many marks and numbers from ZAP's own earlier tries, so now and then the answer is there by
# chance. The numbers are new each time, so a real one is found again and a chance one isn't (B260).
BY_CHANCE = "90035"

ITEMS, EPICS = grouped(ROOT)
ITEM = next(i["id"] for i in ITEMS if i["kind"] != "gate" and not {"done", "parked"} & set(i))
GATE = next(i["id"] for i in ITEMS if i["kind"] == "gate" and not {"done", "parked"} & set(i))
STORY = {"id": "read-1", "part": "read", "source": "Example", "subject": "local models", "title": "A story",
         "text": "Words about it.", "links": [["https://example.com/", "A story"]]}
EDITION = {"id": "1", "week": "Quiet.", "at": "2026-12-20T07:00:00+00:00", "text": "YOUR WEEK", "stories": [STORY]}

# One email waiting on the mail page, and what the Mac says about it.
MAIL_ID = "abcdefghijkl"
DRAFT = {"id": MAIL_ID, "type": "platform-test", "to": "owner", "subject": "A test", "body": "Testing.",
         "at": "2026-12-20T07:00:00+00:00"}
MAIL_STATUS = {"ready": True, "types": {"platform-test": {"name": "A test", "from": "The platform"}}, "done": []}

# One good example of everything a page can send. A new address without one fails before ZAP starts.
SENDS: dict[tuple[int, str], list[dict[str, Any]]] = {
    (ROADMAP_PORT, "/api/sign-in"): [{"password": PASSWORD}],
    (ROADMAP_PORT, "/api/change"): [
        {"do": "add", "rev": 0, "name": "An idea", "what": "What it is", "kind": "new", "before": None, "epic": ""},
        {"do": "note", "rev": 0, "on": ITEM, "kind": "review", "verdict": "happy", "text": "Good"},
        {"do": "gate", "rev": 0, "id": GATE, "open": True},
        {"do": "comment", "rev": 0, "page": "map", "words": "Say more about this"},
        {"do": "move", "rev": 0, "id": ITEM, "before": None},
        {"do": "undo", "rev": 0},
    ],
    (DIGEST_PORT, "/api/sign-in"): [{"password": PASSWORD}],
    (DIGEST_PORT, "/api/rate"): [{"edition": "1", "story": "read-1", "said": "less", "why": "too basic"}],
    (MAIL_PORT, "/api/sign-in"): [{"password": PASSWORD}],
    # The draft's own fingerprint, so the example is accepted. Nothing here could send it.
    (MAIL_PORT, "/api/decide"): [{"id": MAIL_ID, "sha256": hashlib.sha256(json.dumps(DRAFT).encode()).hexdigest(), "say": "reject"}],
}
# The app takes the same orders (B380), and asks for the password again to send.
SENDS.update({(APP_PORT, path): SENDS[port, path] for port, path in
              ((ROADMAP_PORT, "/api/change"), (DIGEST_PORT, "/api/rate"), (MAIL_PORT, "/api/decide"))})
QUESTION = learning.comment_on(learning.content())["questions"][0]
SENDS[APP_PORT, "/api/marks"] = [{"question": QUESTION, "said": "right"}, {"question": None, "said": None}]
SENDS[APP_PORT, "/api/chat"] = [{"page": "today", "type": "question", "text": "Is it on?", "seen": "Off"}]
SENDS[APP_PORT, "/api/chat-file"] = [{}]
IDEA = "s-0123456789ab"
SENDS[APP_PORT, "/api/suggestion"] = [{"id": IDEA, "say": "not-now"}]  # "explore" would fill the roadmap as ZAP repeats it
# Signing out would end ZAP's own session, and it would then attack only the "sign in first" answer.
LEFT_OUT = {(ROADMAP_PORT, "/api/sign-out"), (DIGEST_PORT, "/api/sign-out"), (MAIL_PORT, "/api/sign-out")}

# The service as it is, except that every change counts as made from the latest page. Without this,
# one accepted change would make the page's number old, and the rest would be turned away unread.
# One change at a time, so that two of ZAP's can't both take the same number: the loser would be turned
# away unread, and ZAP reads "this value refused, that one taken" as a finding.
# A scout's suggestion also stays waiting, or only the first order about it would be read.
START = """
import sys, threading
from agent_platform.pages import roadmap, server, suggestions
suggestions.Suggestions._done = lambda self: {}
real = roadmap.Roadmap.change
one_at_a_time = threading.Lock()
def change(self, asked):
    with one_at_a_time:
        if isinstance(asked, dict) and type(asked.get("rev")) is int:
            asked["rev"] = self.data["rev"]
        return real(self, asked)
roadmap.Roadmap.change = change
server.main()
"""
# Signs in from inside the container, because its network can't be reached from here.
ENTER = """
import http.client, json, sys
for port in map(int, sys.argv[2:]):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    c.request("POST", "/api/sign-in", json.dumps({"password": sys.argv[1]}),
              {"Host": f"localhost:{port}", "Origin": f"http://localhost:{port}", "Content-Type": "application/json"})
    print(port, c.getresponse().getheader("Set-Cookie").split(";")[0])
"""
STILL_IN = """
import http.client, sys
for port, path, cookie in zip(*[iter(sys.argv[1:])] * 3):
    c = http.client.HTTPConnection("127.0.0.1", int(port), timeout=20)
    c.request("GET", path, headers={"Host": f"localhost:{port}", "Cookie": cookie})
    print(c.getresponse().status)
"""


def docker(*args: str, check: bool = True, timeout: int = 300) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, check=False, timeout=timeout)
    if check and done.returncode:
        raise SystemExit(f"docker {args[0]} failed: {(done.stderr or done.stdout)[-3000:]}")
    return done.stdout.strip()


def requests(cookies: dict[int, str]) -> list[dict[str, Any]]:
    out = []
    for port, routes in ATTACKED.values():
        for method, path in routes:
            if (port, path) in LEFT_OUT:
                continue
            base = {"url": f"http://localhost:{port}{path}", "method": method, "responseCode": 200}
            cookie = [f"Cookie: {cookies[port]}"] if port in cookies and path.startswith("/api/") else []
            if method == "GET":
                out.append({**base, "headers": cookie})
                continue
            # The app is only reached over HTTPS through the front door, and takes an order only as from its own page.
            origin = [f"Origin: https://localhost:{port}", "Sec-Fetch-Site: same-origin"] if port == APP_PORT else [
                f"Origin: http://localhost:{port}"]
            for body in SENDS[port, path]:  # a KeyError here means: add an example for the new address
                out.append({**base, "data": json.dumps(body), "headers": [*cookie, *origin, "Content-Type: application/json"]})
    return out


def plan(cookies: dict[int, str]) -> dict[str, Any]:
    context = {"name": "pages", "urls": [f"http://localhost:{port}/" for port, _ in ATTACKED.values()],
               "includePaths": [f"http://localhost:{port}/.*" for port, _ in ATTACKED.values()],
               "excludePaths": [f"http://localhost:{port}{path}" for port, path in sorted(LEFT_OUT)]}
    return {
        "env": {"contexts": [context], "parameters": {"failOnError": True, "failOnWarning": False, "progressToStdout": True}},
        "jobs": [
            {"type": "requestor", "requests": requests(cookies)},
            {"type": "passiveScan-wait", "parameters": {"maxDuration": 2}},
            {"type": "activeScan", "parameters": {"context": "pages", "maxScanDurationInMins": 15, "threadPerHost": 4}},
            {"type": "passiveScan-wait", "parameters": {"maxDuration": 2}},
            {"type": "report", "parameters": {"template": "traditional-json", "reportDir": "/zap/wrk", "reportFile": "report"}},
        ],
    }


def judge(report: dict[str, Any]) -> tuple[list[str], list[str]]:
    """What must be fixed, and what is only worth a line."""
    bad, rest = [], []
    for site in report["site"]:
        port = int(site["@port"])
        for alert in site["alerts"]:
            risk, found = int(alert["riskcode"]), {}
            for i in alert["instances"]:
                why = ACCEPTED.get((alert["alertRef"], port, i.get("param", ""), i.get("attack", "")))
                tried = f" ({i.get('param')} = {i.get('attack')!r})" if i.get("param") or i.get("attack") else ""
                found.setdefault(why, set()).add(f"{i['method']} {i['uri']}{tried}")
            for why, places in found.items():
                line = f"{NAMES[risk]}: {alert['alert']} ({alert['alertRef']}) at {', '.join(sorted(places)[:3])}"
                if risk >= MEDIUM and not why:
                    bad.append(line)
                elif risk:
                    rest.append(line + (f". Accepted: {why}" if why else ""))
    return bad, rest


def fill(tmp: Path) -> None:
    """The folders the playbook would make on the Mac."""
    for folder in ("runtime/lib/agent_platform", "runtime/site", "sign-in", "state", "digest", "analyses", "outbox", "outbox/drafts", "today", "zap"):
        (tmp / folder).mkdir(parents=True)
    lib = tmp / "runtime/lib/agent_platform"
    shutil.copy(ROOT / "src/agent_platform/__init__.py", lib)
    shutil.copytree(ROOT / "src/agent_platform/pages", lib / "pages", ignore=shutil.ignore_patterns("__pycache__"))
    (tmp / "runtime/items.json").write_text(json.dumps(ITEMS))
    (tmp / "runtime/epics.json").write_text(json.dumps(EPICS))
    (tmp / "runtime/areas.json").write_text(json.dumps(areas(ROOT)))
    (tmp / "today/suggestions.json").write_text(json.dumps([{"id": IDEA, "agent": "crazy-dave", "title": "A rule", "why": "Why", "decision": "",
                                                            "source": "A post", "url": "https://example.com/a", "date": "2026-12-30"}]))
    (tmp / "runtime/pages.json").write_text(json.dumps({"today": "The Today screen."}))
    (tmp / "runtime/learning.json").write_text(json.dumps(learning.comment_on(learning.content())))
    (tmp / "runtime/site/home.html").write_text(home.page(None, as_of=home.last_change(), hosted=True))
    (tmp / "runtime/site/learning.html").write_text(learning.page(learning.content()))
    (tmp / "sign-in/password.json").write_text(signin.make(PASSWORD))
    (tmp / "digest/digests.json").write_text(json.dumps({"editions": [EDITION]}))
    (tmp / "outbox/drafts" / f"{MAIL_ID}.json").write_text(json.dumps(DRAFT))
    (tmp / "outbox/status.json").write_text(json.dumps(MAIL_STATUS))
    now = datetime.now(UTC).isoformat()
    (tmp / "today/status.json").write_text(json.dumps({"written": now, "kill": "off", "alerts": [], "events": []}))
    for path in tmp.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    for folder in (tmp / "state", tmp / "zap"):
        folder.chmod(0o777)
    tmp.chmod(0o755)


def only_by_chance(bad: list[str]) -> bool:
    return bool(bad) and all(f" ({BY_CHANCE}) at " in line for line in bad)


def run(tmp: Path, tag: str) -> list[str]:
    fill(tmp)
    command = PAGES["command"]
    module = command.index("agent_platform.pages.server")
    memory = PAGES["mem_limit"]
    docker("network", "create", "--internal", tag)
    docker("run", "-d", "--name", tag, "--network", tag, "--read-only", "--cap-drop", "ALL",
           "--security-opt", "no-new-privileges:true", "--user", "65534", "--restart", "on-failure",
           "--memory", memory, "--memory-swap", memory, "--pids-limit", str(PAGES["pids_limit"]),
           *(a for k, v in PAGES["environment"].items() for a in ("-e", f"{k}={v}")), "-w", "/pages",
           "-v", f"{tmp}/runtime:/pages:ro", "-v", f"{tmp}/sign-in:/sign-in:ro", "-v", f"{tmp}/state:/state",
           "-v", f"{tmp}/digest:/digest:ro", "-v", f"{tmp}/analyses:/analyses:ro",
           "-v", f"{tmp}/outbox:/outbox:ro", "-v", f"{tmp}/today:/today:ro", PAGES["image"], command[0], "-s", "-c", START, *command[module + 1:])
    for _ in range(40):
        if "ready" in docker("logs", tag, check=False):
            break
        subprocess.run(["sleep", "0.5"], check=True)
    said = docker("exec", tag, "python", "-c", ENTER, PASSWORD, str(ROADMAP_PORT), str(DIGEST_PORT), str(MAIL_PORT))
    cookies = {int(line.split()[0]): line.split()[1] for line in said.splitlines()}
    (tmp / "zap/plan.yaml").write_text(yaml.safe_dump(plan(cookies)))
    (tmp / "zap/plan.yaml").chmod(0o644)
    # ZAP shares the service's network, so that "localhost" is the service, as it is for a browser.
    zap = subprocess.run(["docker", "run", "--rm", "--name", f"{tag}-zap", "--network", f"container:{tag}",
                          "-v", f"{tmp}/zap:/zap/wrk", ZAP, "zap.sh", "-cmd", "-silent", "-autorun", "/zap/wrk/plan.yaml"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=1500, check=False)
    print(zap.stdout[-6000:])
    file = tmp / "zap/report.json"
    if zap.returncode or not file.exists():
        print("FAIL  ZAP didn't finish, so nothing is proved")
        return ["ZAP didn't finish"]
    report = json.loads(file.read_text())
    bad, rest = judge(report)
    seen = {int(site["@port"]) for site in report["site"]}
    if seen != {port for port, _ in ATTACKED.values()}:
        bad.append(f"ZAP reached only {sorted(seen)}")
    # A session that ended, or a restart, means that some of the attacks hit nothing.
    paths = {ROADMAP_PORT: "/api/roadmap", DIGEST_PORT: "/api/digest", MAIL_PORT: "/api/mail"}
    still = docker("exec", tag, "python", "-c", STILL_IN, *(a for p, c in cookies.items() for a in (str(p), paths[p], c)), check=False)
    if still.split() != ["200"] * len(paths):
        bad.append(f"it was signed out before the end ({still or 'no answer'})")
    state = docker("inspect", tag, "--format", "{{.State.OOMKilled}} {{.RestartCount}}")
    if state != "false 0":
        bad.append(f"the service fell over (out of memory, restarts: {state})")
    for line in rest:
        print(f"      {line}")
    for line in bad:
        print(f"found {line}")
    if not bad:
        print("ok    ZAP found nothing of medium risk or higher that we haven't accepted")
    return bad


def attack() -> list[str]:
    tag = f"zap-pages-{uuid.uuid4().hex[:8]}"
    with tempfile.TemporaryDirectory() as folder:
        try:
            return run(Path(folder), tag)
        finally:
            docker("rm", "-f", f"{tag}-zap", tag, check=False)
            docker("network", "rm", tag, check=False)
            # What the containers wrote belongs to their own accounts.
            docker("run", "--rm", "--network", "none", "-v", f"{folder}:/x", PAGES["image"], "sh", "-c",
                   "rm -rf /x/state /x/zap", check=False)


def main() -> int:
    bad = attack()
    if only_by_chance(bad):
        print("\nThat test can be fooled by chance, so everything is attacked once more. This time it counts.\n")
        bad = attack()
    print("FAIL  see what it found above" if bad else "ok    passed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
