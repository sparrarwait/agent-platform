"""scripts/new-secret.sh against stand-ins for the oci and tofu CLIs.

What matters: the stored value has exactly the shape the Mac's fetcher accepts, a value never
appears on a command line or in the output, and a wrong shape never reaches Oracle.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from agent_platform.reporting import check, prices
from agent_platform.secrets import fetch

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "new-secret.sh"

OCI = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
body = open("/dev/stdin").read() if "file:///dev/stdin" in args else ""
with open(os.environ["LOG"], "a") as log:
    log.write(json.dumps({"args": args, "body": body}) + "\\n")
if "--service-endpoint" in args:
    sys.exit("no such option")  # the kms commands call it --endpoint
if args[:3] == ["vault", "secret", "list"]:
    print(os.environ.get("EXISTING", ""), end="")
elif "vault" in args and "get" in args:
    print("https://kms")
elif "key" in args and "list" in args:
    print("key-id")
"""

TOKEN = "123456789:" + "A" * 35


def run(tmp_path, name, answers, existing=""):
    for tool, body in {"oci": OCI, "tofu": '#!/bin/sh\nprintf %s "id-of-$4"\n'}.items():
        (tmp_path / tool).write_text(body)
        (tmp_path / tool).chmod(0o755)
    log = tmp_path / "log"
    log.write_text("")
    env = os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}", "LOG": str(log), "EXISTING": existing}
    done = subprocess.run(["bash", str(SCRIPT), name], input="".join(a + "\n" for a in answers),
                          env=env, capture_output=True, text=True, check=False)
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    return done, calls


CASES = [
    ("mac-telegram-alerts", [TOKEN, "42"], fetch.render_telegram_token),
    ("telegram-alerts", [TOKEN, "-10042"], fetch.render_telegram_chat_id),
    ("anthropic-platform", ["sk-ant-" + "x" * 40], fetch.render_litellm_env),
    ("t212-demo-api", ["k" * 12, "s/+=" * 4], fetch.render_t212),
    ("reporting-db-reader", ["abc-platformrpt.adb.uk-london-1.oraclecloudapps.com", "Rb1" + "a" * 26], check.login),
    ("tiingo-api", ["a1" * 20], lambda v: prices.KEY.fullmatch(v.decode())),
    ("tailscale-watchman-authkey", ["tskey-auth-abc123-DEF456"], bytes),
]


@pytest.mark.parametrize("name, answers, accepted_by", CASES, ids=[c[0] for c in CASES])
def test_creates_the_shape_the_reader_accepts_and_leaks_nothing(tmp_path, name, answers, accepted_by):
    done, calls = run(tmp_path, name, [f" {a}\r" for a in answers])  # as pasted: stray whitespace
    assert done.returncode == 0, done.stderr
    request = json.loads(calls[-1]["body"])
    assert calls[-1]["args"][:3] == ["vault", "secret", "create-base64"]
    assert (request["secretName"], request["keyId"]) == (name, "key-id")
    value = base64.b64decode(request["secretContentContent"])
    assert accepted_by(value)
    assert value == value.strip()
    seen = done.stdout + done.stderr + json.dumps([c["args"] for c in calls])
    for secret in (*answers, request["secretContentContent"]):
        assert len(secret) < 8 or secret not in seen


def test_an_existing_secret_is_replaced_not_duplicated(tmp_path):
    done, calls = run(tmp_path, "anthropic-platform", ["sk-ant-" + "x" * 40], existing="secret-id")
    assert done.returncode == 0, done.stderr
    assert calls[-1]["args"][:3] == ["vault", "secret", "update-base64"]
    assert json.loads(calls[-1]["body"])["secretId"] == "secret-id"


@pytest.mark.parametrize("name, answers", [
    ("mac-telegram-alerts", ["not a token", "42"]),
    ("mac-telegram-alerts", [TOKEN, "@chris"]),
    ("anthropic-platform", ["sk-ant-short"]),
    ("t212-demo-api", ['quote"inside-it', "s" * 12]),
    ("tailscale-watchman-authkey", ["tskey-client-abc123-DEF456"]),
    ("t212-live-api", ["anything"]),
])
def test_a_wrong_value_or_name_never_reaches_oracle(tmp_path, name, answers):
    done, calls = run(tmp_path, name, answers)
    assert done.returncode != 0
    assert calls == []


def test_no_pattern_repeats_more_than_macos_allows():
    # Above 255, bash on macOS rejects every value; Linux allows more, so CI wouldn't notice.
    counts = [int(n) for n in re.findall(r"\{\d+,(\d+)\}", SCRIPT.read_text())]
    assert counts and max(counts) <= 255


def test_the_state_move_sends_the_whole_access_key(tmp_path):
    """The secret half ends in "=", which a split on "=" would lose."""
    script = (SCRIPT.parent / "oci-state-to-bucket.sh").read_text()
    function = re.search(r"^key_status\(\) \{.*?^\}", script, re.MULTILINE | re.DOTALL).group(0)
    creds = tmp_path / "credentials"
    creds.write_text("[other]\naws_access_key_id = no\naws_secret_access_key = no\n"
                     "[oci-tfstate]\naws_access_key_id = id1\naws_secret_access_key = ab/c+d=\n")
    curl = tmp_path / "curl"
    curl.write_text("#!/bin/sh\ncat\n")
    curl.chmod(0o755)
    done = subprocess.run(
        ["bash", "-c", f"profile=oci-tfstate creds={creds} region=r namespace=n\n{function}\nkey_status"],
        env=os.environ | {"PATH": f"{tmp_path}:{os.environ['PATH']}"}, capture_output=True, text=True, check=True)
    assert done.stdout == 'user = "id1:ab/c+d="\n'
