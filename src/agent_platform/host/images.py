"""Does every container run the image its compose file pins? (decisions B103, B42)

The weekly drift check reads the answer from Prometheus, because no agent may talk to Docker.
A container that is missing, or that was started from any other image, counts as a mismatch.

    python -m agent_platform.host.images --docker ... --textfile-dir ... compose.yaml ...
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import yaml

from agent_platform.host import runs, textfile

FILE = "image_pins.prom"
Service = tuple[str, str]  # compose project, service


def pinned(compose_files: Sequence[Path]) -> dict[Service, str]:
    out = {}
    for path in compose_files:
        data = yaml.safe_load(path.read_text())
        for name, service in data["services"].items():
            if service.get("profiles"):
                continue  # started for one run at a time (B160), so it is normally not there
            out[(data["name"], name)] = service["image"]
    return out


def every(path: Path) -> list[str]:
    """Every image a compose file names, with those started for one run at a time."""
    return [service["image"] for service in yaml.safe_load(path.read_text())["services"].values()]


def running(docker: str) -> dict[Service, str]:
    """The image each compose container was started from, as Docker recorded it."""
    def run(*args: str) -> str:
        return subprocess.run([docker, *args], capture_output=True, text=True, check=True, timeout=60).stdout

    ids = run("ps", "--quiet", "--no-trunc", "--filter", "label=com.docker.compose.project").split()
    if not ids:
        return {}
    out = {}
    for container in json.loads(run("inspect", *ids)):
        labels = container["Config"]["Labels"]
        if labels.get("com.docker.compose.oneoff") != "True":
            out[(labels["com.docker.compose.project"], labels["com.docker.compose.service"])] = container["Config"]["Image"]
    return out


def gauges(expected: dict[Service, str], actual: dict[Service, str], now: float) -> list[textfile.Gauge]:
    out = [textfile.Gauge("platform_image_pin_mismatch", "1 when a service isn't running the image its compose file pins.",
                          float(actual.get(key) != image), {"project": key[0], "service": key[1]})
           for key, image in sorted(expected.items())]
    return [*out, textfile.Gauge("platform_image_pins_checked_timestamp_seconds",
                                 "When the running images were last compared with the compose files.", now)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent_platform.host.images", description=__doc__.splitlines()[0])
    parser.add_argument("--docker", default="docker")
    parser.add_argument("--textfile-dir", type=Path, required=True)
    parser.add_argument("compose", type=Path, nargs="+")
    args = parser.parse_args(argv)
    try:
        expected, actual = pinned(args.compose), running(args.docker)
        textfile.write(args.textfile_dir, FILE, gauges(expected, actual, time.time()))
    except (OSError, subprocess.SubprocessError, yaml.YAMLError, KeyError, ValueError) as exc:
        print(f"FAIL  image pins: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    for key, image in sorted(expected.items()):
        if actual.get(key) != image:
            print(f"DRIFT {key[0]}/{key[1]}: runs {actual.get(key, 'nothing')}, pinned {image}")
    print(f"Checked {len(expected)} images.")
    return 0


if __name__ == "__main__":
    sys.exit(runs.measured("image-pins", main))
