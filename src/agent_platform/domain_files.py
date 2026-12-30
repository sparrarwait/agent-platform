"""Reading a domain's file (decisions B285 and B375).

A name in braces is a live value, looked up in the setting it comes from, so that nobody types it twice.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def live_values(root: Path) -> dict[str, str]:
    models = yaml.safe_load((root / "config/models.yaml").read_text())["models"]
    [local] = [m["name"] for m in models if m["runs"] == "mac" and m["status"] == "in use"]
    return {"{local_model}": local}


def read(root: Path, name: str) -> dict[str, Any]:
    text = (root / f"config/domains/{name}.yaml").read_text()
    for gap, value in live_values(root).items():
        text = text.replace(gap, value)
    return yaml.safe_load(text)
