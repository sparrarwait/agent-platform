"""What the containers and the model need of the Mac's memory, and the sizes that would fit (decision B433).

Plain code over what telemetry already records. It suggests and never changes anything: a limit, the
virtual machine's size and the model's ceiling are infrastructure, so each waits for the owner's yes.

A container is sized from the most it held in 14 days, leaving it under 70% of its limit, so that it
stays clear of the alert at 80% (B422). Looking every ten seconds misses a short burst, so the few
containers known to have one keep a floor. One with under a week of figures keeps the limit it has.

Every night `telemetry_day` runs this and the digest says when the virtual machine could be smaller, or
must be bigger. To see it now: ./scripts/memory-sizes.sh
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from agent_platform.host import runs, telemetry_day
from agent_platform.host.textfile import Gauge

MB = 1024 * 1024
GB = 1024 * MB
DAYS = 14
ENOUGH_HOURS = 7 * 24
FULL = 0.7  # of its limit, at the most it has held
TIGHT = 0.8  # the alert's own bar (B422)
WORTH_IT = 0.75  # a limit comes down only if the new one is at most this much of it
STEP = 64  # MB
# Bursts too short to be seen. The reason for each is beside its limit in its compose file.
FLOORS = {"appliance-litellm": 2048, "front-door-authelia": 256}
ENGINE = 768  # MB, for the virtual machine's own Linux and Docker, as tests/test_container_memory.py counts it
ONE_RUN = 512  # MB, at least, for the agents that run once (B160)
BUILDS = 1024  # MB, for building images, which no container's figure shows, and for files Linux keeps to hand


@dataclass(frozen=True)
class Split:
    """How the Mac's memory is shared out now, in GB. From mac/ansible/group_vars/all.yml."""
    total: int
    macos: int
    model: int
    containers: int
    sandpit: int


@dataclass(frozen=True)
class Size:
    name: str
    peak: float  # MB
    limit: int
    wanted: int

    @property
    def verdict(self) -> str:
        return "keep" if self.wanted == self.limit else f"{'raise' if self.wanted > self.limit else 'lower'} to {self.wanted}"


@dataclass(frozen=True)
class Plan:
    split: Split
    sizes: Sequence[Size]
    one_run: Mapping[str, float]  # the most each agent that runs once has held, MB

    @property
    def machine(self) -> int:
        """What the containers' virtual machine needs, in whole GB."""
        once = max([ONE_RUN, *(peak / FULL for peak in self.one_run.values())])
        return math.ceil((sum(s.wanted for s in self.sizes) + ENGINE + once + BUILDS) / 1024)

    @property
    def model(self) -> int:
        """What would then be left for the model, in GB."""
        return self.split.total - self.split.macos - self.split.sandpit - self.machine


def size(name: str, peak: float, limit: int, hours: float) -> Size:
    fits = max(math.ceil(peak / FULL / STEP) * STEP, FLOORS.get(name, STEP))
    change = peak > TIGHT * limit or (hours >= ENOUGH_HOURS and fits <= WORTH_IT * limit)
    return Size(name, peak, limit, fits if change else limit)


def one_runs(lines: Iterable[str], now: datetime) -> dict[str, float]:
    first, most = now - timedelta(days=DAYS), {}
    for text in lines:
        try:
            run = json.loads(text)
            if run["where"] == "container" and datetime.fromisoformat(run["at"]) >= first:
                most[run["job"]] = max(most.get(run["job"], 0.0), float(run["memory_mb"]))
        except (ValueError, KeyError, TypeError):
            continue  # half a line, after a power cut
    return most


def plan(prometheus: telemetry_day.Ask, lines: Iterable[str], split: Split, now: datetime) -> Plan:
    def by(query: str) -> dict[str, float]:
        return {labels.get("container", ""): value for labels, value in prometheus(query, now)}

    held = "platform_container_memory_bytes"
    limits = by("max by (container) (last_over_time(platform_container_memory_limit_bytes[1d]) > 0)")
    if not limits:
        raise telemetry_day.DayError("no container was measured in the last day")
    peaks = by(f"max by (container) (max_over_time({held}[{DAYS}d]))")
    hours = by(f"max by (container) (count_over_time({held}[{DAYS}d:1h]))")
    return Plan(split, [size(name, peaks.get(name, 0.0) / MB, round(limit / MB), hours.get(name, 0.0))
                        for name, limit in sorted(limits.items(), key=lambda row: (-row[1], row[0]))], one_runs(lines, now))


def gauges(found: Plan) -> list[Gauge]:
    return [Gauge("platform_memory_machine_bytes", "Size of the containers' virtual machine.", found.split.containers * GB),
            Gauge("platform_memory_machine_needed_bytes", "What its containers need it to be.", found.machine * GB)]


def report(found: Plan) -> str:
    out = [f"{'Always-on container':32}{'most held':>10}{'limit':>8}   suggested (MB)"]
    out += [f"{s.name:32}{s.peak:10.0f}{s.limit:8}   {s.verdict}" for s in found.sizes]
    out += ["Agents that run once, most held (MB): " + (", ".join(
        f"{job} {peak:.0f}" for job, peak in sorted(found.one_run.items(), key=lambda row: -row[1])) or "none measured"),
        f"Limits together: {sum(s.limit for s in found.sizes)} MB now, {sum(s.wanted for s in found.sizes)} MB suggested",
        f"Virtual machine: {found.split.containers} GB now, {found.machine} GB needed",
        f"Left for the model: {found.split.model} GB now, up to {found.model} GB"]
    return "\n".join(out)


def whole_mac(prometheus: telemetry_day.Ask, now: datetime) -> str:
    """Whether the Mac itself has been short, which no container's figure shows."""
    used = "sum(node_memory_active_bytes+node_memory_wired_bytes+node_memory_compressed_bytes)"
    out = []
    for name, query in (("In use, most in a week", f"max_over_time({used}[7d:10m])"),
                        ("In use, usually", f"quantile_over_time(0.5, {used}[7d:10m])"),
                        ("Held by the model, most in a week, tests of other models included",
                         "max(max_over_time(platform_gpu_memory_bytes[7d]))"),
                        *((f"Moved to and from disk, worst hour, {24 * back} to {24 * (back + 1)} hours ago",
                           f"max_over_time(sum(increase(platform_mac_swap_moved_bytes[1h]))[1d:10m]{f' offset {back}d' if back else ''})")
                          for back in range(3))):
        rows = prometheus(query, now)
        out.append(f"{name}: {f'{rows[0][1] / GB:.1f} GB' if rows else 'not measured'}")
    return "\n".join(out)


def arguments(parser: argparse.ArgumentParser) -> None:
    for part in ("total", "macos", "model", "containers", "sandpit"):
        parser.add_argument(f"--{part}-gb", type=int, required=True)


def split(args: argparse.Namespace) -> Split:
    return Split(args.total_gb, args.macos_gb, args.model_gb, args.containers_gb, args.sandpit_gb)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.sizing", description=__doc__.splitlines()[0])
    arguments(parser)
    parser.add_argument("--log", type=Path, default=runs.LOG)
    args = parser.parse_args(argv)
    now, prometheus = datetime.now(UTC), telemetry_day.asker(telemetry_day.PROMETHEUS)
    try:
        with args.log.open(encoding="utf-8", errors="replace") as lines:
            print(report(plan(prometheus, lines, split(args), now)))
        print(whole_mac(prometheus, now))
    except (telemetry_day.DayError, OSError) as exc:
        print(f"FAIL  {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
