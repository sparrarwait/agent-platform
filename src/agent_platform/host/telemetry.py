"""What the platform is using right now (decision B251). Always on, on the Mac itself.

Three parts, each measured on its own, so that one that can't be read never hides the others:

- `graphics`: how busy the graphics chip is, and the memory it holds. The local model runs there.
- `containers`: each container's memory and processor time, from Docker. A container started for one
  run also gets a line in the log of runs (runs.py), because it is gone before anyone could look.
- `services`: the same for the programs that are always on outside the containers, such as the model.

The figures go to Prometheus through node exporter (textfile.py). A part that can't be read has its
figures taken away, and its last good time grows old, which an alert watches. It only reads: it
starts, stops and changes nothing. Standard library only.

    python3.12 -E -s -m agent_platform.host.telemetry --docker-socket ... --textfile-dir ... --log ...
"""

from __future__ import annotations

import argparse
import ctypes
import http.client
import json
import plistlib
import re
import socket
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_platform.host import runs, textfile
from agent_platform.host.textfile import Gauge

EVERY = 10  # seconds. Short, or a container that lives for half a minute would be missed.
SERVICES_EVERY = 6  # rounds. Always-on programs change slowly, and asking after them takes several commands.
DAEMONS = Path("/Library/LaunchDaemons")
PREFIX = "dev.agent-platform."
NOT_A_SERVICE = frozenset({"colima"})  # its virtual machine is a process of macOS's own; see the containers
PARTS = ("graphics", "containers", "services")
MAX_ANSWER = 4 * 1024 * 1024


class Unread(Exception):
    """A part could not be measured."""


def command(*argv: str) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=20, check=True).stdout  # noqa: S603
    except (OSError, subprocess.SubprocessError) as exc:
        raise Unread(f"{Path(argv[0]).name}: {type(exc).__name__}") from None


# --- the graphics chip ------------------------------------------------------------------------


def graphics(run: Callable[..., str] = command) -> tuple[float, float | None]:
    """Its busy share, 0 to 1, and the bytes of memory in use on it, from macOS's list of devices."""
    out = run("/usr/sbin/ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator")
    busy = re.search(r'"Device Utilization %"=(\d+)', out)
    if busy is None:
        raise Unread("macOS gave no figure for the graphics chip")
    held = re.search(r'"In use system memory"=(\d+)', out)
    return min(int(busy[1]), 100) / 100, float(held[1]) if held else None


# --- containers -------------------------------------------------------------------------------


class _Socket(http.client.HTTPConnection):
    def __init__(self, path: Path) -> None:
        super().__init__("docker", timeout=10)
        self._path = str(path)

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self._path)


def docker(path: Path) -> Callable[[str], Any]:
    """Ask Docker one question. Only GET, so nothing can be changed. None for a container that has gone."""
    def ask(question: str) -> Any:
        connection = _Socket(path)
        try:
            connection.request("GET", question)
            answer = connection.getresponse()
            body = answer.read(MAX_ANSWER)
            if answer.status == 404:
                return None
            if answer.status != 200:
                raise Unread(f"Docker answered {answer.status}")
            return json.loads(body)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise Unread(f"Docker: {type(exc).__name__}") from None
        finally:
            connection.close()
    return ask


@dataclass
class Container:
    name: str
    one_run: bool
    began: float
    seen: float = 0.0
    cpu_seconds: float = 0.0
    memory: float = 0.0
    peak: float = 0.0
    limit: float = 0.0


class Containers:
    def __init__(self, ask: Callable[[str], Any], ended: Callable[[Container], None]) -> None:
        self._ask, self._ended = ask, ended
        self._known: dict[str, Container] = {}

    def look(self, now: float) -> list[Container]:
        """Every container that is running. One started for a single run is handed to `ended` once it has gone."""
        listed = self._ask("/containers/json")
        if not isinstance(listed, list):
            raise Unread("Docker's answer has changed")
        try:
            running = {c["Id"]: c for c in listed}
            for key, c in running.items():
                labels = c.get("Labels") or {}
                service = labels.get("com.docker.compose.service") or c["Names"][0].strip("/")
                one_run = labels.get("com.docker.compose.oneoff") == "True"
                project = labels.get("com.docker.compose.project")
                held = self._known.setdefault(key, Container(
                    service if one_run or not project else f"{project}-{service}", one_run, float(c["Created"])))
                use = self._ask(f"/containers/{key}/stats?stream=false&one-shot=true")
                memory = (use or {}).get("memory_stats") or {}
                if "usage" not in memory:
                    continue  # it ended between the two questions
                held.seen, held.cpu_seconds = now, use["cpu_stats"]["cpu_usage"]["total_usage"] / 1e9
                # As `docker stats` counts it: without files Linux keeps in memory only while there is room.
                held.memory = float(memory["usage"] - (memory.get("stats") or {}).get("inactive_file", 0))
                held.peak, held.limit = max(held.peak, held.memory), float(memory.get("limit", 0))
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise Unread(f"Docker's answer has changed ({type(exc).__name__})") from None
        for key in self._known.keys() - running.keys():
            gone = self._known.pop(key)
            if gone.one_run and gone.seen:
                self._ended(gone)
        return [c for key, c in self._known.items() if not c.one_run and c.seen == now]


# --- programs that are always on, outside the containers ----------------------------------------


@dataclass(frozen=True)
class Service:
    name: str
    cpu_seconds: float
    memory: float


def cpu_time(text: str) -> float:
    """What `ps` prints: 0:05.32, 123:45.67, 01:02:03 or 2-01:02:03."""
    days, _, clock = text.rpartition("-")
    total = 0.0
    for piece in clock.split(":"):
        total = total * 60 + float(piece)
    return total + int(days or 0) * 86400


def footprint(pid: int) -> float:
    """Bytes of memory macOS charges to a process: Activity Monitor's figure, graphics memory included."""
    # struct rusage_info_v0 in <sys/resource.h>: a 16-byte identifier, then ten numbers.
    answer = (ctypes.c_uint64 * 12)()
    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    if library.proc_pid_rusage(ctypes.c_int(pid), ctypes.c_int(0), ctypes.byref(answer)) != 0:
        return 0.0  # it ended since the list was made
    return float(answer[9])


def always_on(folder: Path = DAEMONS) -> list[str]:
    """The platform's launch daemons that never stop, read from what is installed so it is never stale."""
    names = []
    for path in sorted(folder.glob(f"{PREFIX}*.plist")):
        try:
            job = plistlib.loads(path.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue
        name = path.stem.removeprefix(PREFIX)
        if job.get("KeepAlive") is True and name not in NOT_A_SERVICE:
            names.append(name)
    return names


def services(names: list[str], run: Callable[..., str] = command, memory: Callable[[int], float] = footprint) -> list[Service]:
    """Each one with everything it has started."""
    table: dict[int, float] = {}
    children: dict[int, list[int]] = {}
    try:
        for row in run("/bin/ps", "-axo", "pid=,ppid=,time=").splitlines():
            pid, parent, spent = row.split()
            table[int(pid)] = cpu_time(spent)
            children.setdefault(int(parent), []).append(int(pid))
    except ValueError:
        raise Unread("ps's output has changed") from None
    out = []
    for name in names:
        try:
            state = run("/bin/launchctl", "print", f"system/{PREFIX}{name}")
        except Unread:
            continue  # not loaded
        found = re.search(r"^\s*pid = (\d+)$", state, re.MULTILINE)
        if found is None or int(found[1]) not in table:
            continue  # between two starts
        family, waiting = [], [int(found[1])]
        while waiting:
            pid = waiting.pop()
            family.append(pid)
            waiting += children.get(pid, [])
        out.append(Service(name, sum(table[p] for p in family), sum(memory(p) for p in family)))
    if names and not out:
        raise Unread("none of the always-on programs was found")
    return out


# --- the loop ----------------------------------------------------------------------------------


class Sampler:
    def __init__(self, directory: Path, log: Path, ask: Callable[[str], Any], say: Callable[[str], None],
                 chip: Callable[[], tuple[float, float | None]] = graphics,
                 programs: Callable[[], list[Service]] = lambda: services(always_on())) -> None:
        self.directory, self.log, self.say = directory, log, say
        self.chip, self.programs = chip, programs
        self.containers = Containers(ask, self.one_run_ended)
        self.recent: deque[float] = deque(maxlen=3)  # Prometheus looks every 30 seconds, so give it all three
        self.good = dict.fromkeys(PARTS, 0.0)  # never, until it has worked: after a restart too
        self.trouble: dict[str, str] = {}
        self.round = 0

    def one_run_ended(self, c: Container) -> None:
        """Times are to the nearest look, and how it ended isn't known here: the job that started it says."""
        runs.append(runs.line(c.name, "container", datetime.fromtimestamp(c.seen, UTC), max(c.seen - c.began, 0.0),
                              c.cpu_seconds, c.peak, None), self.log)

    def read_graphics(self, now: float) -> list[Gauge]:
        busy, held = self.chip()
        self.recent.append(busy)
        out = [Gauge("platform_gpu_busy_ratio", "Share of the last 30 seconds the graphics chip was busy.",
                     sum(self.recent) / len(self.recent))]
        if held is not None:
            out.append(Gauge("platform_gpu_memory_bytes", "Memory in use on the graphics chip.", held))
        return out

    def read_containers(self, now: float) -> list[Gauge]:
        found = self.containers.look(now)
        return [
            *(Gauge("platform_container_cpu_seconds", "Processor time since the container started.",
                    c.cpu_seconds, {"container": c.name}) for c in found),
            *(Gauge("platform_container_memory_bytes", "Memory the container holds.",
                    c.memory, {"container": c.name}) for c in found),
            *(Gauge("platform_container_memory_limit_bytes", "The most it may hold.",
                    c.limit, {"container": c.name}) for c in found),
        ]

    def read_services(self, now: float) -> list[Gauge]:
        found = self.programs()
        return [
            *(Gauge("platform_service_cpu_seconds", "Processor time since the program started.",
                    s.cpu_seconds, {"service": s.name}) for s in found),
            *(Gauge("platform_service_memory_bytes", "Memory the program holds.",
                    s.memory, {"service": s.name}) for s in found),
        ]

    def look(self, now: float) -> None:
        for part in PARTS:
            if part == "services" and self.round % SERVICES_EVERY:
                continue
            file = f"telemetry_{part}.prom"
            try:
                textfile.write(self.directory, file, getattr(self, f"read_{part}")(now))
                self.good[part] = now
                if self.trouble.pop(part, None):
                    self.say(f"{part}: measured again")
            except (Unread, OSError, ValueError) as exc:
                # Old figures would look like a quiet machine.
                (self.directory / file).unlink(missing_ok=True)
                if self.trouble.get(part) != str(exc):
                    self.say(f"{part}: not measured ({exc})")
                    self.trouble[part] = str(exc)
        self.round += 1
        textfile.write(self.directory, "telemetry.prom", [
            Gauge("platform_telemetry_sampled_timestamp_seconds", "When this part was last measured.", at, {"part": part})
            for part, at in self.good.items()])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.telemetry", description=__doc__.splitlines()[0])
    parser.add_argument("--docker-socket", type=Path, required=True)
    parser.add_argument("--textfile-dir", type=Path, required=True)
    parser.add_argument("--log", type=Path, default=runs.LOG)
    parser.add_argument("--once", action="store_true", help="measure once and stop")
    args = parser.parse_args(argv)

    def say(text: str) -> None:
        print(f"{datetime.now(UTC).isoformat(timespec='seconds')} {text}", flush=True)

    sampler = Sampler(args.textfile_dir, args.log, docker(args.docker_socket), say)
    say("measuring")
    while True:
        began = time.monotonic()
        try:
            sampler.look(time.time())
        except OSError as exc:  # the disk, most likely; the figures grow old and the alert says so
            say(f"nothing written ({type(exc).__name__})")
        if args.once:
            return int(bool(sampler.trouble))
        time.sleep(max(EVERY - (time.monotonic() - began), 1))


if __name__ == "__main__":
    sys.exit(main())
