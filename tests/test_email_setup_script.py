"""The one-step set-up (scripts/email-setup.sh), run against the real commands it feeds.

`sudo`, `curl` and `id` are stood in for. The two sign-ins that need Microsoft or a typed password
are recorded instead of run.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agent_platform.pages import notice

ROOT = Path(__file__).resolve().parent.parent

SUDO = """#!{python}
import pathlib, subprocess, sys
tmp = pathlib.Path({tmp!r})
args = sys.argv[1:]
assert args[:2] == ["-u", "platform"]
args = [a.replace("/Users/platform", str(tmp / "platform")) for a in args[2:]]
if args[0] == "test":
    sys.exit(subprocess.run(args).returncode)
which = args[-1]
if which in ("outlook", "gmail"):
    (tmp / "platform/agents/mailgate/keys" / (which + ".json")).write_text(sys.stdin.read())
    sys.exit(0)
sys.exit(subprocess.run([sys.executable, *args[3:]], cwd={src!r}).returncode)
"""

DETAILS = """# a note
Phone number: 01000 000000
Backup phone number:
Oracle tenancy name: example
Gmail address: someone@example.net
Test email address: me@example.org
Hotmail address: pat@example.org
First name:
Street: 1 Example Road
Town or village: Exampleton
County: Exampleshire
Postcode: AA1 1AA
The watchman's private address: 10.0.0.1
The watchman's Tailscale address: 100.64.0.1
Surname:
Home internet (public) address:
"""


@pytest.fixture
def mac(tmp_path):
    for folder in ("bin", "scripts", "platform/agents/mailgate/keys", "platform/data/notice", "platform/data/azure"):
        (tmp_path / folder).mkdir(parents=True)
    for name in ("email-setup.sh", "mail-account.sh"):
        text = (ROOT / "scripts" / name).read_text().replace("cd /opt/agent-platform/lib", "cd /")
        (tmp_path / "scripts" / name).write_text(text)
        shutil.copymode(ROOT / "scripts" / name, tmp_path / "scripts" / name)
    stubs = {
        "scripts/azure-watch.sh": f"#!/bin/bash\ntouch {tmp_path}/platform/data/azure/watch.json\n",
        "bin/sudo": SUDO.format(python=sys.executable, tmp=str(tmp_path), src=str(ROOT / "src")),
        "bin/curl": '#!/bin/bash\nif [[ "$*" == *checkip* ]]; then echo 1.1.1.1; exit; fi\n'
                    'while [[ $# -gt 0 ]]; do [[ "$1" == --output ]] && printf "%%PDF-1.7 stand-in" > "$2"; shift; done\n',
        "bin/id": "#!/bin/bash\necho Pat Q Example\n",
    }
    for name, text in stubs.items():
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(0o755)
    return tmp_path


def setup(mac: Path, details: str, typed: str = "") -> subprocess.CompletedProcess[str]:
    (mac / "details.txt").write_text(details)
    return subprocess.run(["bash", str(mac / "scripts/email-setup.sh"), "details.txt"], cwd=mac, input=typed,
                          env={"PATH": f"{mac}/bin:/usr/bin:/bin", "HOME": str(mac)}, capture_output=True,
                          text=True, timeout=60)


def test_only_the_application_id_is_typed_and_a_second_run_asks_nothing(mac):
    done = setup(mac, DETAILS, "the-application-id\n")
    assert done.returncode == 0, done.stderr + done.stdout
    kept = notice.read_details(mac / "platform/data/notice")
    assert (kept["first_name"], kept["last_name"], kept["home_ip"], kept["email"], kept["backup_phone"]) == (
        "Pat", "Example", "1.1.1.1", "pat@example.org", "")
    assert (kept["office_phone"], kept["city"], kept["tailnet_ip"]) == ("01000 000000", "Exampleton", "100.64.0.1")
    keys = mac / "platform/agents/mailgate/keys"
    assert json.loads((keys / "owner.json").read_text()) == {"address": "me@example.org"}
    assert (keys / "outlook.json").read_text() == "pat@example.org\nthe-application-id\n"
    assert (keys / "gmail.json").read_text() == "someone@example.net\n"
    again = setup(mac, DETAILS)
    assert again.returncode == 0 and again.stdout.count("Already set up.") == 4


def test_every_missing_line_is_named_before_anything_is_kept(mac):
    done = setup(mac, DETAILS.replace("01000 000000", "").replace("Oracle tenancy name: example", ""))
    assert done.returncode == 1
    assert "Phone number" in done.stderr and "Oracle tenancy name" in done.stderr
    assert not list((mac / "platform/data/notice").iterdir())
