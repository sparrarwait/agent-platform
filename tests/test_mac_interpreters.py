"""Every script and background job on the Mac must be able to import what it runs.

The Mac has two Pythons. Homebrew's own has no packages at all. The virtual environment the
playbook builds has only what requirements/runtime.txt lists. The tests have far more than
either, so an import that works here can still fail there (as the email set-up scripts did).
"""

from __future__ import annotations

import re
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BARE = ("/opt/homebrew/bin/python3.12", "{{ python_bin }}", "{{ root_python }}")  # root_python is Apple's
VENV = ("/opt/agent-platform/venv/bin/python", "$V/bin/python", "{{ venv_python }}")

# Run with -I -S, so no installed package is on the path unless it is put there here.
TRY = """
import importlib, importlib.abc, importlib.metadata, re, sys
source, module, runtime, packages = sys.argv[1:5]
sys.path.insert(0, source)
if runtime:
    listed = {re.sub(r"[-_.]+", "-", line.split("==")[0]).lower()
              for line in open(runtime) if re.match(r"[A-Za-z0-9]", line)}
    sys.path.append(packages)
    allowed = {name for name, found in importlib.metadata.packages_distributions().items()
               if any(re.sub(r"[-_.]+", "-", d).lower() in listed for d in found)}
    others = set(importlib.metadata.packages_distributions()) - allowed

    class Missing(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in others:
                raise ModuleNotFoundError(f"No module named {name!r} on the Mac", name=name)

    sys.meta_path.insert(0, Missing())
importlib.import_module(module)
"""


def runs() -> list[tuple[str, str, str]]:
    """(file, interpreter, module) for every Python module a script or background job starts."""
    found = []
    names = "|".join(re.escape(p) for p in (*BARE, *VENV))
    for path in sorted(ROOT.glob("scripts/*.sh")):
        text = path.read_text().replace("\\\n", " ")
        for interpreter, module in re.findall(rf"({names})[^\n]*?\s-m (agent_platform[\w.]*)", text):
            found.append((path.name, interpreter, module))
    for path in sorted(ROOT.glob("mac/ansible/roles/*/templates/*.plist.j2")):
        strings = re.findall(r"<string>(.*?)</string>", path.read_text())
        for i, value in enumerate(strings):
            if value == "-m" and strings[i + 1].startswith("agent_platform"):
                interpreter = next(s for s in reversed(strings[:i]) if s in (*BARE, *VENV))
                found.append((path.name, interpreter, strings[i + 1]))
    # The containers that run the approval page (no packages) and the mail gate (the locked ones).
    found.append(("mac/pages/compose.yaml", BARE[0], "agent_platform.pages.server"))
    found.append(("mac/agents/compose.yaml", VENV[0], "agent_platform.agents.mailgate.__main__"))
    return found


def test_the_runs_are_found():
    files = {file for file, _, _ in runs()}
    assert {"mail-account.sh", "mail-draft.sh", "azure-watch.sh", "roadmap-password.sh", "update-mac.sh",
            "mailgate.plist.j2", "infrastructure.plist.j2", "backup.plist.j2"} <= files


@pytest.mark.parametrize(("file", "interpreter", "module"), runs())
def test_the_mac_has_what_it_imports(file: str, interpreter: str, module: str):
    runtime = str(ROOT / "requirements" / "runtime.txt") if interpreter in VENV else ""
    done = subprocess.run([sys.executable, "-I", "-S", "-c", TRY, str(ROOT / "src"), module, runtime,
                           sysconfig.get_paths()["purelib"]],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, f"{file} runs {module} with {interpreter}: {done.stderr.strip().splitlines()[-1]}"
