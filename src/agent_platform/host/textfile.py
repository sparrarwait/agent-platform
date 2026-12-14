"""Facts for Prometheus through node exporter's textfile collector (decisions B101, B102).

Platform jobs on the Mac write small `.prom` files into one directory that node exporter
reads on every scrape. Every value here is a gauge, and anything that marks a moment is a
Unix timestamp rather than an age, so a job that stops writing leaves a time that grows
old and the alert rules see it (instead of a frozen "0 minutes ago").

Files are written atomically (a temporary file, then a rename), so node exporter never
reads half a file. Standard library only: the heartbeat runs with the system Python.
"""

from __future__ import annotations

import math
import os
import re
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

METRIC_NAME = re.compile(r"^platform_[a-z0-9_]+$")
LABEL_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")
FILE_NAME = re.compile(r"^[a-z0-9_-]+\.prom$")
MAX_LABEL_VALUE = 128


@dataclass(frozen=True)
class Gauge:
    name: str
    help: str
    value: float
    labels: Mapping[str, str] = field(default_factory=dict)


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def render(gauges: Sequence[Gauge]) -> str:
    """The Prometheus text format, one HELP and TYPE line per metric name."""
    lines: list[str] = []
    seen: set[str] = set()
    for g in gauges:
        if not METRIC_NAME.match(g.name):
            raise ValueError(f"metric names start with platform_ and use [a-z0-9_]: {g.name!r}")
        if not math.isfinite(g.value):
            raise ValueError(f"{g.name}: value must be finite")
        if g.name not in seen:
            lines += [f"# HELP {g.name} {g.help}", f"# TYPE {g.name} gauge"]
            seen.add(g.name)
        for k, v in g.labels.items():
            if not LABEL_NAME.match(k) or len(v) > MAX_LABEL_VALUE:
                raise ValueError(f"{g.name}: bad label {k!r}")
        labels = ",".join(f'{k}="{_escape(v)}"' for k, v in sorted(g.labels.items()))
        lines.append(f"{g.name}{{{labels}}} {g.value!r}" if labels else f"{g.name} {g.value!r}")
    return "\n".join(lines) + "\n"


def write(directory: Path, filename: str, gauges: Sequence[Gauge]) -> Path:
    """Replace `directory/filename` atomically. Node exporter only reads `*.prom` files."""
    if not FILE_NAME.match(filename):
        raise ValueError(f"textfile names look like name.prom: {filename!r}")
    text = render(gauges)
    directory.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".partial")
    try:
        os.fchmod(fd, 0o644)  # node exporter runs as the same account; nothing secret here
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.replace(tmp, directory / filename)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return directory / filename
