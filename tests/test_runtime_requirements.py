"""requirements/runtime.txt is exactly the runtime part of uv.lock, hash-pinned (B81)."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / "requirements" / "runtime.txt"
PIN = re.compile(r"^([a-z0-9][a-z0-9._-]*)==([^ ;\\]+)", re.IGNORECASE)


def runtime_pins() -> dict[str, str]:
    pins = {}
    for line in RUNTIME.read_text().splitlines():
        if m := PIN.match(line):
            pins[m.group(1).lower()] = m.group(2)
    return pins


def lock_versions() -> dict[str, str]:
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    return {p["name"].lower(): p["version"] for p in lock["package"] if "version" in p}


def runtime_closure() -> set[str]:
    """The project's runtime dependencies and everything they pull in, from uv.lock."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    packages = {p["name"].lower(): p for p in lock["package"]}
    project = packages["agent-platform"]
    todo = [d["name"].lower() for d in project.get("dependencies", [])]
    seen: set[str] = set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        todo += [d["name"].lower() for d in packages[name].get("dependencies", [])]
    return seen


def test_every_runtime_package_is_pinned_to_the_locked_version():
    pins, locked = runtime_pins(), lock_versions()
    assert pins, "requirements/runtime.txt has no pins"
    for name, version in pins.items():
        assert locked.get(name) == version, f"{name}: runtime.txt {version}, uv.lock {locked.get(name)}"


def test_runtime_requirements_cover_exactly_the_runtime_dependencies():
    assert set(runtime_pins()) == runtime_closure(), (
        "re-run: uv export --no-dev --no-emit-project --format requirements-txt -o requirements/runtime.txt"
    )


def test_every_pin_carries_hashes():
    text = RUNTIME.read_text()
    blocks = re.split(r"\n(?=[a-z])", text)
    for block in blocks:
        if PIN.match(block):
            assert "--hash=sha256:" in block, block.splitlines()[0]
    assert "pytest" not in text and "ansible" not in text, "dev tools stay out of the runtime"
