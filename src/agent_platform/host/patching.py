"""Does anything the platform runs have a known security flaw, and is the fix late? (B231, B235 to B237)

Every night and every few hours through the day, with no model, it looks at five parts:

- packages: the Python packages the Mac's own jobs run.
- images: every container image the compose files pin.
- macos: updates Apple has out that aren't installed.
- watchman: Ubuntu's own list of waiting updates, which Prometheus already collects.
- software: what Homebrew installed, and the Python packages inside the model server.

It also asks how GitHub's own scans of the code went: `code`, the nightly one, and `rules`, the one that
runs when a scanner's rules change (B257). It does not scan the code itself.

Taking an image apart is the slow step. It is done once a day, and again as soon as a list names a new
serious flaw in what the image holds, or a newer release is out while a flaw waits for one (B256).

A flaw counts as serious from a CVSS score of 7.0, and as critical from 9.0. It is worth a message only
once there is something to install: for an image, a newer one is downloaded, scanned and found to be
without the flaw. That first night starts the 14 days. The rest is counted, for the daily digest.

One bad source never hides the others. A part that can't be checked keeps its last answer and its
`checked` time grows old, which raises an alert. Nothing here changes what is installed.

    python -m agent_platform.host.patching --osv ... --docker ... --brew ... compose.yaml ...
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from agent_platform.host import images, runs, textfile
from agent_platform.journal import Journal

ACTOR = "spiffe://platform/system/patching"
KIND = "patching.check"
FILE = "patching.prom"
PARTS = ("packages", "images", "macos", "watchman", "software", "code", "rules")
HIGH, CRITICAL = 7.0, 9.0
DAYS = 14
LIST_DAYS = 3  # the watchman fetches its list of updates daily
LONGEST_EXCEPTION = timedelta(days=90)
MOST_IDS = 40  # of one program's flaws, in the journal. The count is always whole.
PLATFORM = "linux/arm64"
OSV = "https://api.osv.dev/v1"
RUNS = "https://api.github.com/repos/sparrarwait/agent-platform/actions/runs"
SCANS = {"code": ".github/workflows/security.yml", "rules": ".github/workflows/sweep.yml"}
# These two look for known flaws in packages. That is for the digest, as a serious one in something the
# Mac runs has its own message (B236).
FLAW_JOBS = {"known flaws (packages, images)", "trivy (filesystem and misconfiguration)"}
APART = timedelta(hours=20)  # how long an image's scan is good for, if nothing new turns up
BATCH = 1000  # the most that OSV answers at once
# Flaws in the program itself, as opposed to what it is built from. Most images don't record their own
# version inside, so these are asked for by the project's address and release.
PROJECTS = {
    "envoyproxy/envoy": "https://github.com/envoyproxy/envoy",
    "openpolicyagent/opa": "https://github.com/open-policy-agent/opa",
    "prom/prometheus": "https://github.com/prometheus/prometheus",
    "prom/alertmanager": "https://github.com/prometheus/alertmanager",
    "grafana/grafana": "https://github.com/grafana/grafana",
    "grafana/loki": "https://github.com/grafana/loki",
    "grafana/alloy": "https://github.com/grafana/alloy",
    "authelia/authelia": "https://github.com/authelia/authelia",
}
# Python programs, whose own version the scanner reads from the image.
SELF_DESCRIBING = {"python", "ghcr.io/berriai/litellm"}


# Projects that gave up one way of naming releases for another: a name of the new kind to look for.
MOVED = {"ghcr.io/berriai/litellm": "1.108.34-lts"}


class CheckError(Exception):
    """A part couldn't be checked, in words for the log."""


@dataclass
class Program:
    """One thing that is updated as a whole, such as an image or a Homebrew package."""

    part: str
    name: str
    now: str
    to: str | None = None  # what to install. None: nothing newer has fewer serious flaws.
    serious: dict[str, float] = field(default_factory=dict)  # flaw -> score
    fixed: list[str] = field(default_factory=list)  # the serious ones that `to` is without
    other: int = 0  # lower or unrated
    updates_itself: bool = False  # macOS and Ubuntu should install theirs with no help


Run = Callable[..., subprocess.CompletedProcess[str]]
Fetch = Callable[..., Any]


def run(argv: Sequence[str], timeout: int = 900, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout, env=env, check=False)


def fetch(url: str, body: Any = None, headers: dict[str, str] | None = None) -> tuple[Any, dict[str, str]]:
    # Every address is https and written in this file, except Prometheus on 127.0.0.1.
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, headers={"User-Agent": "nightly-check", **(headers or {})})
    with urllib.request.urlopen(request, timeout=60) as reply:  # noqa: S310 # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
        return json.load(reply), {k.lower(): v for k, v in reply.headers.items()}


# --- how bad a flaw is ----------------------------------------------------------------------

def cvss3(vector: str) -> float | None:
    """The CVSS 3 base score: https://www.first.org/cvss/v3-1/specification-document"""
    prefix, _, rest = vector.partition("/")
    m = dict(p.split(":", 1) for p in rest.split("/") if ":" in p)
    if prefix not in ("CVSS:3.0", "CVSS:3.1"):
        return None
    try:
        wider = {"U": False, "C": True}[m["S"]]
        cia = {"N": 0.0, "L": 0.22, "H": 0.56}
        iss = 1 - (1 - cia[m["C"]]) * (1 - cia[m["I"]]) * (1 - cia[m["A"]])
        impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15 if wider else 6.42 * iss
        ease = (8.22 * {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2}[m["AV"]] * {"L": 0.77, "H": 0.44}[m["AC"]]
                * {"N": 0.85, "L": 0.68 if wider else 0.62, "H": 0.5 if wider else 0.27}[m["PR"]]
                * {"N": 0.85, "R": 0.62}[m["UI"]])
    except KeyError:
        return None
    if impact <= 0:
        return 0.0
    whole = round(min((impact + ease) * (1.08 if wider else 1), 10) * 100_000)
    return whole / 100_000 if whole % 10_000 == 0 else (whole // 10_000 + 1) / 10


WORDS = {"CRITICAL": 9.0, "HIGH": 7.0, "MODERATE": 4.0, "MEDIUM": 4.0, "LOW": 1.0}


def score_of(record: dict[str, Any]) -> float | None:
    scores = [s for v in record.get("severity", []) if (s := cvss3(str(v.get("score", "")))) is not None]
    if scores:
        return max(scores)
    return WORDS.get(str(record.get("database_specific", {}).get("severity", "")).upper())


def split(found: dict[str, float | None]) -> tuple[dict[str, float], int]:
    serious = {i: s for i, s in found.items() if s is not None and s >= HIGH}
    return serious, len(found) - len(serious)


# --- the scanner ----------------------------------------------------------------------------

def go_modules(repo: str, release: str) -> list[tuple[str, str]]:
    """The names, and versions, under which Go's own list knows a program."""
    module, (major, minor, patch) = PROJECTS[repo].removeprefix("https://"), release.split(".")
    names = [(module, release), (f"{module}/v{major}", release)]
    if repo == "prom/prometheus":  # as a library, 3.17.0 is called 0.317.0
        names.append((module, f"0.{major}{int(minor):02}.{patch}"))
    return names


def name_of(names: set[str]) -> str:
    """The CVE where there is one, so the same flaw has one name whoever reports it."""
    cves = [c[0] for n in sorted(names) if (c := re.search(r"CVE-\d+-\d+", n))]
    return cves[0] if cves else min(names)


def covers(record: dict[str, Any], release: str, library: bool = False) -> bool:
    """Is the release between a first bad version and a stated end?

    The Go list matches a whole program loosely: to it, Grafana 13 has every flaw whose fix is written
    as a date. So its ranges are read again here, and one with no plain end is left out.
    With `library`, the release is numbered 0.x beside the program's own numbers, so only 0.x ends count.
    """
    def number(text: str) -> tuple[int, ...] | None:
        return tuple(map(int, text.split("."))) if re.fullmatch(r"\d+\.\d+\.\d+", text) else (0,) if text == "0" else None

    at = number(release)
    for entry in record.get("affected", []):
        for span in entry.get("ranges", []):
            start = None
            for event in span["events"]:
                if "introduced" in event:
                    start = number(event["introduced"])
                elif start is not None:
                    end = number(event.get("fixed") or event.get("last_affected", ""))
                    if end and not (library and end[0]) and start <= at and (at < end or ("last_affected" in event and at == end)):
                        return True
                    start = None
    return False


def read_scan(report: dict[str, Any], own: str | None = None) -> dict[str, dict[str, float | None]]:
    """OSV-Scanner's JSON as package -> flaw -> score.

    Left out: flaws the distribution itself calls unimportant, and matches on a program that doesn't
    know its own version (`own` is its address), which would list every flaw it has ever had.
    """
    out: dict[str, dict[str, float | None]] = {}
    for result in report["results"]:
        for entry in result["packages"]:
            package = entry["package"]
            if own and own == "https://" + re.sub(r"/v\d+$", "", package["name"]):
                continue
            for group in entry.get("groups", []):
                analysis = group.get("experimental_analysis") or {}
                if analysis and all(a.get("unimportant") for a in analysis.values()):
                    continue
                score = float(group["max_severity"]) if group.get("max_severity") else None
                out.setdefault(package["name"], {})[name_of({*group["ids"], *group.get("aliases", [])})] = score
    return out


class Scanner:
    def __init__(self, osv: str, docker: str, run: Run = run, fetch: Fetch = fetch) -> None:
        self.osv, self.docker, self.run, self.fetch = osv, docker, run, fetch
        self.pages: dict[str, tuple[list[str], str | None]] = {}
        self.holds: dict[str, list[list[str]]] = {}  # image -> the (list, name, version) of all that is in it

    def scan(self, *args: str) -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "report.json"
            done = self.run([self.osv, "scan", *args, "--format", "json", "--verbosity", "error",
                             "--output-file", str(report)])
            if done.returncode not in (0, 1):  # 1 means that it found something
                raise CheckError(f"the scanner stopped ({done.returncode}): {done.stderr.strip()[-200:]}")
            return json.loads(report.read_text())

    def packages(self, requirements: Path) -> dict[str, dict[str, float | None]]:
        return read_scan(self.scan("source", "--no-resolve", "-L", f"requirements.txt:{requirements}"))

    def image(self, ref: str, keep: bool) -> dict[str, float | None]:
        """Every flaw in an image. `keep` is for one that is in use, which is already here."""
        repo, tag, _ = parts_of(ref)
        with tempfile.TemporaryDirectory() as tmp:
            saved = f"{tmp}/image.tar"
            steps = [[self.docker, "save", "--platform", PLATFORM, "--output", saved, ref]]
            if not keep:
                steps.insert(0, [self.docker, "pull", "--quiet", "--platform", PLATFORM, ref])
            try:
                for step in steps:
                    done = self.run(step)
                    if done.returncode:
                        raise CheckError(f"docker {step[1]} {repo}:{tag} failed: {done.stderr.strip()[-200:]}")
                # That plugin asks a second service about the layers, for something we don't use.
                report = self.scan("image", "--x-disable-plugins", "baseimage", "--all-packages", "--archive", saved)
            finally:
                if not keep:
                    self.run([self.docker, "rmi", ref])
        inside = {(k["ecosystem"], k["name"], k["version"]) for result in report["results"]
                  for entry in result["packages"] if (k := entry["package"]).get("ecosystem") and k.get("version")}
        if repo in PROJECTS:
            release = re.search(r"(?<!\d)\d+\.\d+\.\d+", tag)[0]
            inside |= {("GIT", PROJECTS[repo], f"v{release}"), *(("Go", m, f"v{v}") for m, v in go_modules(repo, release))}
        self.holds[ref] = sorted(map(list, inside))
        found: dict[str, float | None] = {}
        for flaws in read_scan(report, own=PROJECTS.get(repo)).values():
            found |= flaws
        return found | self.project(repo, tag)

    def project(self, repo: str, tag: str) -> dict[str, float | None]:
        """Flaws in the program itself, at the release the tag names."""
        if repo not in PROJECTS:
            if repo in SELF_DESCRIBING:
                return {}
            raise CheckError(f"{repo} has no address in PROJECTS")
        release = re.search(r"(?<!\d)\d+\.\d+\.\d+", tag)[0]
        found: dict[str, float | None] = {}
        # Two lists, because each has flaws that the other lacks.
        for record in self.query("GIT", PROJECTS[repo], release):
            found[name_of({record["id"], *record.get("aliases", [])})] = score_of(record)
        for module, version in go_modules(repo, release):
            for record in self.query("Go", module, version):
                name = name_of({record["id"], *record.get("aliases", [])})
                if covers(record, version, library=version != release) and found.get(name) is None:
                    found[name] = score_of(record)
        return found

    def query(self, ecosystem: str, name: str, version: str) -> list[dict[str, Any]]:
        ask: dict[str, Any] = {"package": {"ecosystem": ecosystem, "name": name}, "version": f"v{version}"}
        records: list[dict[str, Any]] = []
        while True:
            answer, _ = self.fetch(f"{OSV}/query", ask)
            records += [r for r in answer.get("vulns", []) if not r.get("withdrawn")]
            if not answer.get("next_page_token"):
                return records
            ask["page_token"] = answer["next_page_token"]

    # --- has anything new been published? (B256) ----------------------------------------

    def listed(self, inside: Sequence[Sequence[str]]) -> set[str]:
        """The names alone of every flaw the public list has for these packages. Takes seconds."""
        asks = [{"package": {"ecosystem": e, "name": n}, "version": v} for e, n, v in inside]
        found: set[str] = set()
        while asks:
            now, asks = asks[:BATCH], asks[BATCH:]
            answers = self.fetch(f"{OSV}/querybatch", {"queries": now})[0]["results"]
            if len(answers) != len(now):
                raise CheckError("the list of flaws left some questions unanswered")
            for ask, answer in zip(now, answers, strict=True):
                found |= {v["id"] for v in answer.get("vulns", [])}
                if answer.get("next_page_token"):
                    asks.append(ask | {"page_token": answer["next_page_token"]})
        return found

    def serious(self, flaw: str) -> bool:
        record = self.fetch(f"{OSV}/vulns/{urllib.parse.quote(flaw)}")[0]
        score = score_of(record)
        # Scored in a way we don't read, so let the scanner say.
        return not record.get("withdrawn") and (bool(record.get("severity")) if score is None else score >= HIGH)

    # --- what a newer image is called ---------------------------------------------------

    def newer(self, ref: str) -> list[str]:
        """The newest release in the same series, then the newest of all. Empty if this is the newest."""
        repo, tag, digest = parts_of(ref)
        first, _, rest = repo.partition("/")
        host, path = ("ghcr.io", rest) if first == "ghcr.io" else (
            "registry-1.docker.io", repo if rest else f"library/{repo}")
        sign_in = (f"https://ghcr.io/token?scope=repository:{path}:pull" if host == "ghcr.io" else
                   f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{path}:pull")
        auth = {"Authorization": f"Bearer {self.fetch(sign_in)[0]['token']}"}
        numbers = re.search(r"(?<!\d)\d+(\.\d+)+", tag)
        if not numbers or numbers[0].count(".") < 2:  # such as 3.12-slim, a name that moves with each build
            kinds = "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json"
            _, headers = self.fetch(f"https://{host}/v2/{path}/manifests/{tag}", None, auth | {"Accept": kinds})
            latest = headers["docker-content-digest"]
            return [] if latest == digest else [f"{repo}:{tag}@{latest}"]
        have = tuple(int(n) for n in re.findall(r"\d+", tag))
        found = self.releases(host, path, auth, tag)
        if repo in MOVED and not re.fullmatch(shape(MOVED[repo]), tag):
            found |= self.releases(host, path, auth, MOVED[repo])
        elif repo not in MOVED:  # there we chose one kind knowing that there are others ahead of it
            # Plain names such as v1.2.3 moving far ahead of our kind means that ours was dropped, and
            # then "nothing newer" would be wrong for ever.
            plain = max(self.releases(host, path, auth, numbers[0]) | self.releases(host, path, auth, f"v{numbers[0]}"),
                        default=have)
            if plain[:2] > (max(found, default=have)[0], max(found, default=have)[1] + 1):
                raise CheckError(f"{repo} seems to name its releases another way now (see MOVED)")
        later = sorted(v for v in found if v > have)
        series = [v for v in later if v[:2] == have[:2]]
        return [f"{repo}:{found[v]}" for v in dict.fromkeys([*series[-1:], *later[-1:]])]

    def releases(self, host: str, path: str, auth: dict[str, str], like: str) -> dict[tuple[int, ...], str]:
        """Every release named like this one, by its numbers."""
        kind, start = re.compile(shape(like)), re.match(r"\D*", like)[0]
        found: dict[tuple[int, ...], str] = {}
        # Docker Hub's list is in alphabetical order and can be very long, so start at our kind of name
        # and stop after it. GitHub's is in the order things were added, so it is read whole.
        ordered = host != "ghcr.io"
        url = f"https://{host}/v2/{path}/tags/list?n=1000" + (f"&last={urllib.parse.quote(start)}" if start and ordered else "")
        for _ in range(50):
            names, link = self.page(host, url, auth)
            found |= {tuple(map(int, m.groups())): n for n in names if (m := kind.fullmatch(n))}
            if not link or (ordered and names and names[-1] > start and not names[-1].startswith(start or tuple("0123456789"))):
                return found
            url = link
        raise CheckError(f"{path} has more tags than we read")

    def page(self, host: str, url: str, auth: dict[str, str]) -> tuple[list[str], str | None]:
        if url not in self.pages:
            answer, headers = self.fetch(url, None, auth)
            link = re.search(r"<([^>]+)>", headers.get("link", ""))
            after = urllib.parse.urljoin(f"https://{host}", link[1]) if link else None
            if after and urllib.parse.urlsplit(after).netloc != host:
                raise CheckError(f"{host} sent us to another address")
            self.pages[url] = (answer.get("tags") or [], after)
        return self.pages[url]


def shape(tag: str) -> str:
    """A pattern for tags that differ from this one only in their numbers."""
    return "".join(r"(\d+)" if p.isdigit() else re.escape(p) for p in re.split(r"(\d+)", tag))


def parts_of(ref: str) -> tuple[str, str, str]:
    name, _, digest = ref.partition("@")
    repo, _, tag = name.rpartition(":")
    return repo, tag, digest


# --- the five parts -------------------------------------------------------------------------

def still_true(ref: str, last: dict[str, Any], scanner: Scanner, now: datetime) -> bool:
    """Would taking this image apart again say what it said last time?"""
    if now - datetime.fromisoformat(last["at"]) > APART:
        return False
    if last["program"]["serious"] and scanner.newer(ref) != last["newer"]:
        return False
    return not any(scanner.serious(flaw) for flaw in sorted(scanner.listed(last["holds"]) - set(last["listed"])))


def check_images(refs: Sequence[str], scanner: Scanner, seen: dict[str, Any], now: datetime) -> list[Program]:
    """`seen` is what each image held last time. It is kept up to date here, for the caller to save."""
    for gone in set(seen) - set(refs):
        del seen[gone]
    out = []
    for ref in sorted(set(refs)):
        if ref in seen and still_true(ref, seen[ref], scanner, now):
            out.append(Program(**copy.deepcopy(seen[ref]["program"])))
            continue
        repo, tag, _ = parts_of(ref)
        serious, other = split(scanner.image(ref, keep=True))
        program = Program("images", repo.rpartition("/")[2], tag, serious=serious, other=other)
        newest = scanner.newer(ref) if serious else []
        for newer in newest:
            left = split(scanner.image(newer, keep=False))[0]
            fixed = sorted(set(serious) - set(left))
            if len(fixed) > len(program.fixed):
                program.fixed = fixed
                newer_tag = parts_of(newer)[1]
                program.to = newer_tag if newer_tag != tag else f"the newest build of {tag}"
        holds = scanner.holds[ref]
        seen[ref] = {"at": now.isoformat(), "holds": holds, "listed": sorted(scanner.listed(holds)),
                     "newer": newest, "program": asdict(program)}
        out.append(program)
    return out


def check_packages(requirements: Path, scanner: Scanner) -> list[Program]:
    out = []
    held = dict(re.findall(r"^([A-Za-z0-9._-]+)==([^\s;\\]+)", requirements.read_text(), re.M))
    versions = {re.sub(r"[-_.]+", "-", k).lower(): v for k, v in held.items()}
    for name, flaws in sorted(scanner.packages(requirements).items()):
        serious, other = split(flaws)
        # A package's own fix is a release, so it can be installed as soon as the flaw is published.
        out.append(Program("packages", name, versions.get(re.sub(r"[-_.]+", "-", name).lower(), "?"),
                           to="a fixed release" if serious else None, serious=serious, fixed=sorted(serious), other=other))
    return out


@dataclass
class Scan:
    """How one of GitHub's scans of the code last went."""

    at: datetime
    failed: list[str]  # its jobs that found something, or couldn't finish
    flaws: bool = False  # it found known flaws in packages


def check_scans(fetch: Fetch = fetch) -> dict[str, Scan | str]:
    """The last finished run of each, of those started by the clock or by hand.

    Runs for a change are left out: they look at less, and anyone can start one by proposing a change.
    """
    runs = [r for event in ("schedule", "workflow_dispatch")
            for r in fetch(f"{RUNS}?branch=main&event={event}&per_page=100")[0]["workflow_runs"]]
    out: dict[str, Scan | str] = {}
    for part, path in SCANS.items():
        ended = [r for r in runs if r["path"].partition("@")[0] == path and r["conclusion"] not in (None, "cancelled", "skipped")]
        if not ended:
            out[part] = "GitHub has no finished run of this scan"
            continue
        last = max(ended, key=lambda r: r["created_at"])
        scan = Scan(datetime.fromisoformat(last["created_at"]), [])
        if last["conclusion"] != "success":
            jobs = fetch(f"{RUNS}/{int(last['id'])}/jobs?per_page=100")[0]["jobs"]
            bad = {j["name"].rpartition(" / ")[2] for j in jobs if j["conclusion"] not in ("success", "skipped", None)}
            # Trivy says again what the first one found, so on its own it is something else.
            scan.flaws = "known flaws (packages, images)" in bad
            scan.failed = sorted(bad - FLAW_JOBS if scan.flaws else bad or {"the run itself"})
        out[part] = scan
    return out


def check_macos(run: Run = run) -> list[Program]:
    version = run(["/usr/bin/sw_vers", "-productVersion"]).stdout.strip()
    listed = run(["/usr/sbin/softwareupdate", "--list"])
    text = listed.stdout + listed.stderr
    if listed.returncode or not version or not ("No new software available" in text or "* Label:" in text):
        raise CheckError("softwareupdate didn't answer")
    # The setting isn't in the nightly security check, because macOS has moved its neighbours before.
    auto = run(["/usr/bin/defaults", "read", "/Library/Preferences/com.apple.SoftwareUpdate",
                "AutomaticallyInstallMacOSUpdates"])
    waiting = {m[1].strip(): m[2] for m in re.finditer(r"Title: ([^,\n]+), Version: ([^,\n]+),[^\n]*Recommended: YES", text)}
    # A whole new macOS is a choice, not a fix, while Apple still updates this one.
    waiting = {t: v for t, v in waiting.items()
               if not t.startswith("macOS") or v.split(".")[0] == version.split(".")[0]}
    return [Program("macos", title, version if title.startswith("macOS") else "installed", to=v,
                    serious={f"update-{v}": HIGH}, fixed=[f"update-{v}"], updates_itself=auto.stdout.strip() == "1")
            for title, v in sorted(waiting.items())]


def prometheus(query: str, fetch: Fetch = fetch) -> list[tuple[dict[str, str], float]]:
    answer, _ = fetch("http://127.0.0.1:9090/api/v1/query?" + urllib.parse.urlencode({"query": query}))
    return [(r["metric"], float(r["value"][1])) for r in answer["data"]["result"]]


def check_watchman(fetch: Fetch = fetch, now: Callable[[], float] = time.time) -> list[Program]:
    restart = prometheus('node_reboot_required{job="watchman"}', fetch)
    listed = prometheus('apt_package_cache_timestamp_seconds{job="watchman"}', fetch)
    if not restart or not listed:
        raise CheckError("the watchman doesn't report its waiting updates")
    if now() - listed[0][1] > LIST_DAYS * 86400:
        raise CheckError(f"the watchman hasn't fetched Ubuntu's list of updates for {LIST_DAYS} days")
    # Ubuntu's script leaves this out when nothing is waiting, so with a recent list, none means zero.
    pending = prometheus('apt_upgrades_pending{job="watchman"}', fetch)
    # Ubuntu installs them once a day, so there is often one waiting. Only a day with no moment at
    # nothing waiting means that it isn't working.
    stuck = prometheus('min_over_time((sum(apt_upgrades_pending{job="watchman", origin=~".*security.*"}) '
                       'or vector(0))[26h:15m])', fetch)
    security = int(stuck[0][1])
    out = [Program("watchman", "Ubuntu", "installed", other=max(0, int(sum(v for _, v in pending)) - security))]
    if security:
        out[0] = Program("watchman", "Ubuntu", "installed", to="its security updates", serious={"updates": HIGH},
                         fixed=["updates"], other=out[0].other, updates_itself=True)
    if restart[0][1]:
        out.append(Program("watchman", "The watchman", "running", to="a restart", serious={"restart": HIGH},
                           fixed=["restart"]))
    return out


def check_software(brew: str, cellar: Path, scanner: Scanner, home: str, run: Run = run) -> list[Program]:
    with tempfile.TemporaryDirectory() as tmp:
        # A fresh cache each night, or Homebrew would go on using an old list of versions. Its own files
        # belong to the admin account, and this never updates them.
        env = {"HOME": home, "PATH": f"{Path(brew).parent}:/usr/bin:/bin:/usr/sbin:/sbin", "HOMEBREW_CACHE": f"{tmp}/cache",
               "HOMEBREW_NO_AUTO_UPDATE": "1", "HOMEBREW_NO_ANALYTICS": "1", "HOMEBREW_NO_ENV_HINTS": "1"}

        def ask(*args: str) -> Any:
            done = run([brew, *args], env=env)
            try:
                return json.loads(done.stdout)  # its exit code also says "found something"
            except ValueError:
                raise CheckError(f"brew {args[0]} failed: {done.stderr.strip()[-200:]}") from None

        found = ask("vulns", "--json", "--max-summary=0")
        newer = {f["name"].rpartition("/")[2]: f["current_version"] for f in ask("outdated", "--json=v2", "--formula")["formulae"]}
        out = {}
        for finding in found["findings"]:
            name = finding["formula"].rpartition("/")[2]
            serious, other = split({v["id"]: WORDS.get(v["severity"]) for v in finding["vulnerabilities"]})
            out[name] = Program("software", name, str(finding["version"]), serious=serious, other=other)
        for keg in sorted(cellar.glob("vllm-metal/*")):  # the model server is mostly Python packages
            names = {}
            for meta in keg.rglob("*.dist-info/METADATA"):
                head = meta.read_text(errors="replace").split("\n\n", 1)[0]
                names |= dict([(re.search(r"^Name: (\S+)", head, re.M)[1], re.search(r"^Version: (\S+)", head, re.M)[1])])
            if not names:
                raise CheckError("no Python packages found in the model server")
            listed = Path(tmp) / "requirements.txt"
            listed.write_text("".join(f"{n}=={v}\n" for n, v in sorted(names.items())))
            program = out.setdefault("vllm-metal", Program("software", "vllm-metal", keg.name))
            for flaws in scanner.packages(listed).values():
                serious, other = split(flaws)
                program.serious |= serious
                program.other += other
    for name, program in out.items():
        if program.serious and name in newer:
            program.to, program.fixed = newer[name], sorted(program.serious)
    return list(out.values())


# --- what has been looked at and accepted (B237) ----------------------------------------------

def load_accepted(path: Path) -> list[dict[str, Any]]:
    entries = (yaml.safe_load(path.read_text()) or {}).get("accepted") or []
    for e in entries:
        if set(e) != {"program", "flaw", "why", "agreed", "until"} or not all(e.values()):
            raise ValueError("an accepted flaw needs program, flaw, why, agreed and until")
        if not e["agreed"] < e["until"] <= e["agreed"] + LONGEST_EXCEPTION:
            raise ValueError(f"{e['flaw']}: an exception ends within {LONGEST_EXCEPTION.days} days")
    return entries


def apply_accepted(programs: Sequence[Program], entries: Sequence[dict[str, Any]], today: date) -> list[str]:
    used = []
    for e in entries:
        for p in programs:
            if p.name == e["program"] and e["flaw"] in p.serious and today <= e["until"]:
                del p.serious[e["flaw"]]
                p.fixed = [f for f in p.fixed if f != e["flaw"]]
                p.to = p.to if p.fixed else None
                used.append(f"{p.name}: {e['flaw']} until {e['until']}")
    return used


# --- the night's answer ---------------------------------------------------------------------

def since(program: Program, before: dict[str, Any], today: str) -> dict[str, str]:
    """When each flaw's fix was first there to install. It stays, even if one night can't see the fix."""
    old = before.get(f"{program.part}/{program.name}", {}).get("since", {})
    return {f: old.get(f, today) for f in program.serious if f in program.fixed or f in old}


def summarise(results: dict[str, list[Program] | str], before: dict[str, Any], accepted: list[dict[str, Any]],
              now: datetime, scans: dict[str, Scan | str] | None = None) -> dict[str, Any]:
    """The journal's entry. A part that couldn't be checked carries over what was last known."""
    known = {f"{p['part']}/{p['name']}": p for p in before.get("programs", [])}
    today = now.date().isoformat()
    rows, waived = [], []
    checked, unchecked = dict(before.get("checked", {})), {}
    for part, result in results.items():
        if isinstance(result, str):
            unchecked[part] = result
            rows += [p for p in known.values() if p["part"] == part]
            continue
        checked[part] = now.isoformat(timespec="seconds")
        waived += apply_accepted(result, accepted, now.date())
        for p in result:
            if not (p.serious or p.other):
                continue
            ids = sorted(p.serious, key=lambda i: (i not in p.fixed, -p.serious[i], i))[:MOST_IDS]
            rows.append(asdict(p) | {"count": len(p.serious), "since": since(p, known, today),
                                     "worst": max((p.serious[f] for f in p.fixed), default=0.0),
                                     "serious": {i: p.serious[i] for i in ids}, "fixed": len(p.fixed)})
    failed = dict(before.get("failed", {}))
    for part, scan in (scans or {}).items():
        if isinstance(scan, str):
            unchecked[part] = scan
            rows += [p for p in known.values() if p["part"] == part]
            continue
        checked[part] = scan.at.isoformat(timespec="seconds")  # when GitHub looked, not when we asked
        failed[part] = scan.failed
        if scan.flaws:
            rows.append(asdict(Program(part, "repository", "main", other=1))
                        | {"count": 0, "since": {}, "worst": 0.0, "fixed": 0})
    return {"checked": checked, "unchecked": unchecked, "programs": rows, "accepted": waived, "failed": failed}


def due(row: dict[str, Any]) -> datetime | None:
    """The end of the 14 days for the fix that has waited longest."""
    if not row["since"] or not row["to"]:
        return None
    first = date.fromisoformat(min(row["since"].values()))
    return datetime(first.year, first.month, first.day, tzinfo=UTC) + timedelta(days=DAYS)


def severity(row: dict[str, Any]) -> str:
    if row["updates_itself"]:
        return "itself"
    if row["to"] == "a restart":  # its updates are in, and the watchman restarts itself to use them (B311)
        return "restart"
    return "critical" if row["worst"] >= CRITICAL else "high"


def gauges(night: dict[str, Any], now: datetime) -> list[textfile.Gauge]:
    out = [textfile.Gauge("platform_patching_last_run_timestamp_seconds", "When the check last ran.", now.timestamp())]
    out += [textfile.Gauge("platform_patching_checked_timestamp_seconds", "When a part was last checked in full.",
                           datetime.fromisoformat(night["checked"][part]).timestamp() if part in night["checked"] else 0.0,
                           {"part": part}) for part in PARTS]
    out += [textfile.Gauge("platform_code_scan_failed", "GitHub's last scan of the code found something, or didn't finish.",
                           1.0, {"part": part, "check": name[:60]}) for part, names in night["failed"].items() for name in names]
    for row in night["programs"]:
        where = {"part": row["part"], "program": row["name"][:60]}
        end = due(row)
        if end:
            out.append(textfile.Gauge(
                "platform_patching_due_timestamp_seconds", "When a serious flaw's fix must be installed by.", end.timestamp(),
                where | {"severity": severity(row), "now": row["now"][:60], "to": row["to"][:60]}))
        left = row["other"] + row["count"] - (row["fixed"] if end else 0)
        out.append(textfile.Gauge("platform_patching_other_flaws",
                                  "Flaws that are lower, unrated, or have no fix to install yet.", float(left), where))
    return out


def lines(night: dict[str, Any]) -> list[str]:
    out = []
    for part in PARTS:
        if part in night["unchecked"]:
            out.append(f"FAIL  {part}: {night['unchecked'][part]}")
            continue
        if bad := night["failed"].get(part):
            out.append(f"FAIL  {part}: GitHub's scan at {night['checked'][part]} failed: {', '.join(bad)}")
            continue
        rows = [r for r in night["programs"] if r["part"] == part]
        out.append(f"ok    {part}: {sum(1 for r in rows if due(r))} to update, "
                   f"{sum(r['other'] + r['count'] for r in rows)} known flaws in all")
        for r in rows:
            if end := due(r):
                out.append(f"      {r['name']} {r['now']} -> {r['to']} by {end:%d %b %Y} ({severity(r)}): "
                           + ", ".join(list(r["serious"])[:8]))
            elif r["count"]:
                out.append(f"      {r['name']} {r['now']}: {r['count']} serious, with no fix to install yet")
    return out + [f"      accepted: {a}" for a in night["accepted"]]


def waiting(night: dict[str, Any]) -> list[str]:
    """Programs with a serious flaw and a fix that is ours to install: the ones that Telegram names (B236)."""
    return sorted({r["name"] for r in night["programs"] if due(r) and severity(r) in ("critical", "high")})


def save(path: Path, data: Any) -> None:
    fresh = path.with_suffix(".new")
    fresh.write_text(json.dumps(data) + "\n")
    fresh.replace(path)


def load_seen(path: Path) -> dict[str, Any]:
    """What each image held. If it can't be read, every image is taken apart again."""
    try:
        seen = json.loads(path.read_text())
        return {ref: s for ref, s in seen.items() if set(s) == {"at", "holds", "listed", "newer", "program"}}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def attempt(part: str, check: Callable[[], Any]) -> Any:
    """The check's answer, or why there is none."""
    try:
        return check()
    except CheckError as exc:
        return str(exc)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, subprocess.SubprocessError) as exc:
        return f"{part} gave an answer this check can't read ({type(exc).__name__})"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.patching", description=__doc__.splitlines()[0])
    parser.add_argument("--osv", required=True)
    parser.add_argument("--docker", required=True)
    parser.add_argument("--brew", required=True)
    parser.add_argument("--cellar", type=Path, required=True)
    parser.add_argument("--home", required=True)
    parser.add_argument("--requirements", type=Path, required=True)
    parser.add_argument("--accepted", type=Path, required=True)
    parser.add_argument("--journal", type=Path, required=True)
    parser.add_argument("--textfile-dir", type=Path, required=True)
    parser.add_argument("--seen", type=Path, required=True, help="what each image held last time")
    parser.add_argument("--roadmap", type=Path, required=True, help="where the roadmap app reads what waits (B259)")
    parser.add_argument("compose", type=Path, nargs="+")
    args = parser.parse_args(argv)
    now = datetime.now(UTC)
    print(f"Check for known flaws, {now.isoformat(timespec='seconds')}", flush=True)
    accepted = load_accepted(args.accepted)
    scanner = Scanner(args.osv, args.docker)
    seen = load_seen(args.seen)
    refs = [image for path in args.compose for image in images.every(path)]
    results = {
        "packages": attempt("packages", lambda: check_packages(args.requirements, scanner)),
        "images": attempt("images", lambda: check_images(refs, scanner, seen, now)),
        "macos": attempt("macos", check_macos),
        "watchman": attempt("watchman", check_watchman),
        "software": attempt("software", lambda: check_software(args.brew, args.cellar, scanner, args.home)),
    }
    save(args.seen, seen)
    scans = attempt("GitHub", check_scans)
    if isinstance(scans, str):
        scans = dict.fromkeys(SCANS, scans)
    with Journal(args.journal) as journal:
        last = None
        for last in journal.events(kind=KIND):
            pass
        night = summarise(results, last.payload if last else {}, accepted, now, scans)
        journal.append(ACTOR, KIND, night)
    textfile.write(args.textfile_dir, FILE, gauges(night, now))
    try:
        save(args.roadmap, {"waiting": waiting(night)})
    except OSError as exc:  # the messages don't depend on it
        print(f"note  the roadmap wasn't told ({type(exc).__name__})")
    print("\n".join(lines(night)), flush=True)
    return 1 if night["unchecked"] else 0


if __name__ == "__main__":
    sys.exit(runs.measured("patching", main))
