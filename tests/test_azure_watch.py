"""Nothing should be running or chargeable in the Azure account, and the Mac says so if it isn't (B370)."""

import json
from argparse import Namespace
from datetime import UTC, datetime

import pytest

from agent_platform.host import azure_watch, infrastructure
from agent_platform.host.patching import CheckError

ID = "12345678-1234-1234-1234-123456789012"


@pytest.fixture
def signin(tmp_path):
    path = tmp_path / "watch.json"
    path.write_text(json.dumps({"tenant_id": ID, "client_id": ID, "client_secret": "s"}))
    return path


def azure(subs=(), things=(), refuse=""):
    def asking(url, form=None, token=""):
        if refuse and refuse in url:
            raise azure_watch.Refused("403")
        if "oauth2" in url:
            return {"access_token": "t"}
        if "managementGroups" in url:
            return {}
        return {"value": list(things) if "/resources" in url else list(subs)}
    return asking


def sub(state, limit="On"):
    return {"subscriptionId": ID, "state": state, "subscriptionPolicies": {"spendingLimit": limit}}


def test_anything_switched_on_or_inside_is_found(signin):
    assert azure_watch.check(signin, azure()) == {}
    assert azure_watch.check(signin, azure([sub("Disabled")])) == {}
    assert azure_watch.check(signin, azure([sub("Enabled")])) == {}  # the account is kept, with its limit on
    assert list(azure_watch.check(signin, azure([sub("Enabled"), sub("Enabled")]))) == ["more"]
    assert set(azure_watch.check(signin, azure([sub("Enabled", "Off")], [{}, {}]))) == {"limit-12345678", "things-12345678"}
    assert list(azure_watch.check(signin, azure([sub("Disabled")], [{}]))) == ["things-12345678"]


@pytest.mark.parametrize("where", ["oauth2", "managementGroups", "/subscriptions?"])
def test_being_refused_is_itself_a_finding(signin, where):
    assert list(azure_watch.check(signin, azure(refuse=where))) == ["refused"]


def test_a_look_that_fails_is_not_called_clean(signin, tmp_path):
    with pytest.raises(CheckError):
        azure_watch.check(tmp_path / "none.json", azure())
    with pytest.raises(CheckError):
        azure_watch.ask("https://example.org/next")
    with pytest.raises(CheckError):  # an answer of the wrong shape
        azure_watch.check(signin, lambda url, **_: {"access_token": "t"} if "oauth2" in url else {})


def test_it_is_looked_at_only_once_set_up(signin, tmp_path):
    args = Namespace(colima="c", tailscale="t", oci="", oci_config="", compartment="", azure=tmp_path / "none.json")
    now = datetime(2027, 1, 4, tzinfo=UTC)
    assert "azure" not in infrastructure.look(args, {}, now)
    args.azure = signin
    assert "azure" in infrastructure.look(args, {}, now)
    empty = {"checked": {}, "unchecked": {}, "findings": {}}
    assert "azure" not in infrastructure.parts(empty)
    assert "azure" in infrastructure.parts(empty | {"unchecked": {"azure": "x"}})


def test_setup_keeps_the_secret_to_the_owner_and_looks_at_once(tmp_path, capsys):
    answers = [ID, ID]
    path = tmp_path / "watch.json"
    assert azure_watch.setup(path, prompt=lambda _: answers.pop(0), hidden=lambda _: "s", asking=azure()) == 0
    assert path.stat().st_mode & 0o777 == 0o600
    assert "nothing in Azure to look at" in capsys.readouterr().out
    def never(_):
        raise AssertionError("a kept sign-in isn't asked for again")

    assert azure_watch.setup(path, prompt=never, hidden=never, asking=azure()) == 0
    with pytest.raises(SystemExit):
        azure_watch.setup(path, prompt=lambda _: "nonsense", hidden=lambda _: "s", asking=azure(), again=True)
