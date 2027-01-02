"""The roadmap app and the pages beside it (B232, B240): who may change what, and what is refused."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import re
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from agent_platform import pages
from agent_platform.appliance import render
from agent_platform.identity.registry import load
from agent_platform.pages import server, signin
from agent_platform.pages.grouping import grouped
from agent_platform.pages.roadmap import MOST_NOTE, Refused, Roadmap, Stale, catalogue

ROOT = Path(__file__).resolve().parent.parent
ITEMS, EPICS = grouped(ROOT)
COMPOSE = yaml.safe_load((ROOT / "mac/pages/compose.yaml").read_text())
APPLIANCE = yaml.safe_load((ROOT / "mac/appliance/compose.yaml").read_text())
SERVICE = COMPOSE["services"]["pages"]
FEW = [
    {"id": "one", "kind": "new", "name": "One", "what": "The first", "state": "Next"},
    {"id": "two", "kind": "safe", "name": "Two", "needs": ["one"]},
    {"id": "gate", "kind": "gate", "name": "Gate"},
    {"id": "three", "kind": "improve", "name": "Three"},
    {"id": "later", "kind": "new", "name": "Later", "parked": "Not yet"},
    {"id": "old", "kind": "new", "name": "Old", "done": "2026-12-24"},
]
PASSWORD = "correct horse battery"


def roadmap(tmp_path, items=FEW) -> Roadmap:
    return Roadmap(items, tmp_path / "roadmap.json", lambda: datetime(2026, 12, 24, tzinfo=UTC))


def do(r: Roadmap, change: str, /, **rest) -> str:
    return r.change({"do": change, "rev": r.view()["rev"], **rest})["said"]


# --- the list ----------------------------------------------------------------------------------


def test_the_repositorys_items_are_sound_and_hold_nothing_private(tmp_path):
    view = Roadmap(ITEMS, tmp_path / "roadmap.json", epics=EPICS).view()
    assert len(view["order"]) + len(view["parked"]) + len(view["done"]) == len(ITEMS)
    place = {name: i for i, name in enumerate(view["order"])}
    for name in view["order"]:  # nothing starts above something it waits for
        mates = [n for n in view["items"][name].get("needs", []) if view["epic_of"][n] == view["epic_of"][name]]
        assert all(place.get(n, -1) < place[name] for n in mates), name


@pytest.mark.parametrize("items", [
    [], [{"id": "A", "kind": "new", "name": "x"}], [{"id": "own-1", "kind": "new", "name": "x"}],
    [{"id": "a", "kind": "odd", "name": "x"}], [{"id": "a", "kind": "new", "name": "x"}] * 2,
    [{"id": "a", "kind": "new", "name": "x", "needs": ["b"]}], [{"id": "a", "kind": "new", "name": ""}],
    [{"id": "a", "kind": "new", "name": "x", "colour": "red"}],
], ids=str)
def test_a_mistake_in_the_items_is_caught(items):
    with pytest.raises(ValueError):
        catalogue(items)


def test_everything_can_be_done_and_undone_and_is_still_there_after_a_restart(tmp_path):
    r = roadmap(tmp_path)
    assert r.view()["order"] == ["one", "two", "gate", "three"]
    seen = []

    def step(change, **rest):
        seen.append({k: v for k, v in r.view().items() if k not in ("rev", "log", "undo")})
        do(r, change, **rest)

    step("move", id="three", before="one")
    assert r.view()["order"] == ["three", "one", "two", "gate"]
    step("move", id="three", before=None)
    step("add", name="Mine", what="An idea", kind="new", before="two", epic="")
    mine = r.view()["order"][1]
    assert r.view()["items"][mine] == {"id": mine, "own": True, "kind": "new", "name": "Mine", "what": "An idea"}
    step("edit", id=mine, name="Mine too", what="")
    step("gate", id="gate", open=True)
    assert "gate" in r.view()["opened"]
    step("gate", id="gate", open=False)
    step("note", on=mine, kind="review", verdict="change", text="Too big")
    step("note", on=None, kind="thought", verdict=None, text="Slow down")
    note = next(k for k, n in r.view()["notes"].items() if n["kind"] == "thought")
    step("edit-note", id=note, text="Slow right down")
    step("remove-note", id=note)
    step("asked", id="one")
    step("park", id=mine, why="Later")
    step("back", id=mine)
    step("drop", id="two", why="")
    step("back", id="later")
    assert roadmap(tmp_path).view() == r.view()
    for before in reversed(seen):
        do(r, "undo")
        assert {k: v for k, v in r.view().items() if k not in ("rev", "log", "undo")} == before
    with pytest.raises(Refused, match="nothing to undo"):
        do(r, "undo")
    assert (tmp_path / "roadmap.json").stat().st_mode & 0o777 == 0o600


def test_an_install_adds_and_finishes_items_without_touching_chriss_order(tmp_path):
    r = roadmap(tmp_path)
    do(r, "move", id="three", before="one")
    do(r, "back", id="later")
    do(r, "drop", id="two", why="")
    now = [FEW[0], {"id": "fresh", "kind": "new", "name": "Fresh"}, *FEW[1:3], {**FEW[3], "done": "2026-12-25"}, *FEW[4:]]
    view = roadmap(tmp_path, now).view()
    assert view["order"] == ["one", "fresh", "gate", "later"]
    assert view["done"] == ["three", "old"] and list(view["dropped"]) == ["two"]


@pytest.mark.parametrize("ask", [
    {"do": "start-build"}, {"do": "move", "id": "one"}, {"do": "move", "id": "nope", "before": None},
    {"do": "move", "id": "one", "before": "one"}, {"do": "move", "id": "one", "before": "one", "path": "/etc"},
    {"do": "gate", "id": "one", "open": True}, {"do": "gate", "id": "gate", "open": "yes"},
    {"do": "edit", "id": "one", "name": "Changed", "what": ""},  # the repository's words aren't Chris's to change here
    {"do": "add", "name": " ", "what": "", "kind": "new", "before": None, "epic": ""},
    {"do": "add", "name": "x", "what": "", "kind": "agent", "before": None, "epic": ""},
    {"do": "add", "name": ["x"], "what": "", "kind": "new", "before": None, "epic": ""},
    {"do": "note", "on": "one", "kind": "review", "verdict": None, "text": ""},
    {"do": "note", "on": ["one"], "kind": "thought", "verdict": None, "text": "x"},
    {"do": "note", "on": None, "kind": "thought", "verdict": None, "text": "x" * (MOST_NOTE + 1)},
    {"do": "park", "id": {"one": 1}, "why": ""}, {"do": "_save"}, {"do": ["undo"]}, {},
], ids=str)
def test_anything_else_is_refused_and_changes_nothing(tmp_path, ask):
    r = roadmap(tmp_path)
    before = r.view()
    with pytest.raises(Refused):
        r.change({"rev": before["rev"], **ask})
    assert r.view() == before == roadmap(tmp_path).view()


def test_an_old_page_cannot_overwrite_a_newer_change(tmp_path):
    r = roadmap(tmp_path)
    old = r.view()["rev"]
    do(r, "move", id="one", before=None)
    with pytest.raises(Stale):
        r.change({"do": "move", "rev": old, "id": "two", "before": None})


def test_a_damaged_file_stops_the_app_and_is_left_as_it_was(tmp_path):
    for text in ("{", "[]", '{"version": 1}'):
        (tmp_path / "roadmap.json").write_text(text)
        with pytest.raises(ValueError):
            roadmap(tmp_path)
        assert (tmp_path / "roadmap.json").read_text() == text


def test_a_full_roadmap_says_so_and_keeps_what_it_had(tmp_path, monkeypatch):
    r = roadmap(tmp_path)
    before = r.view()
    monkeypatch.setattr("agent_platform.pages.roadmap.MOST_BYTES", 100)
    with pytest.raises(Refused, match="full"):
        do(r, "move", id="one", before=None)
    assert r.view() == before


def test_a_full_roadmap_has_room_again_once_something_is_removed(tmp_path, monkeypatch):
    monkeypatch.setattr("agent_platform.pages.roadmap.MOST_BYTES", 20_000)
    r = roadmap(tmp_path)
    write = {"on": None, "kind": "thought", "verdict": None, "text": "x" * 3000}
    with pytest.raises(Refused, match="full"):
        for _ in range(20):
            do(r, "note", **write)
    do(r, "remove-note", id=next(iter(r.view()["notes"])))
    do(r, "note", **write)


def test_text_is_kept_as_plain_words(tmp_path):
    r = roadmap(tmp_path)
    do(r, "note", on=None, kind="thought", verdict=None, text="<b>\x1b[31m\x00\ud800hi\nthere")
    assert [n["text"] for n in r.view()["notes"].values()] == ["<b>[31mhi\nthere"]


# --- signing in --------------------------------------------------------------------------------


def test_signing_in_needs_the_password_and_slows_down_guesses(tmp_path):
    now = [1000.0]
    s = signin.SignIn(tmp_path / "password.json", lambda: now[0])
    assert not s.ready() and s.enter(PASSWORD) is None
    (tmp_path / "password.json").write_text(signin.make(PASSWORD))
    assert PASSWORD not in (tmp_path / "password.json").read_text()
    token = s.enter(PASSWORD)
    assert s.ready() and s.known(token) and not s.known("x") and not s.known(None)
    for _ in range(signin.FREE_TRIES):
        assert s.enter("wrong") is None
    with pytest.raises(signin.TooMany):
        s.enter(PASSWORD)
    assert s.known(token), "guesses must not sign Chris out"
    now[0] += 6
    assert s.known(s.enter(PASSWORD))
    now[0] += signin.IDLE
    assert not s.known(token)


def test_a_new_password_or_signing_out_ends_a_session(tmp_path):
    file = tmp_path / "password.json"
    file.write_text(signin.make(PASSWORD))
    s = signin.SignIn(file)
    one, two = s.enter(PASSWORD), s.enter(PASSWORD)
    s.leave(one)
    assert not s.known(one) and s.known(two)
    file.write_text(signin.make(PASSWORD + "!"))
    assert not s.known(two) and s.enter(PASSWORD) is None


def test_a_short_password_is_refused():
    with pytest.raises(ValueError):
        signin.make("elevenchars")


# --- over HTTP ---------------------------------------------------------------------------------


@pytest.fixture
def doors(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    (site / "home.html").write_text("<p>home</p>")
    (site / "learning.html").write_text("<script>let a=1</script><p>learn</p>")
    (tmp_path / "password.json").write_text(signin.make(PASSWORD))
    here = {"address": "127.0.0.1", "bind": 0}
    made = {"home": server.HomeDoor(site, **here),
            "roadmap": server.RoadmapDoor(roadmap(tmp_path), signin.SignIn(tmp_path / "password.json"), **here)}
    for door in made.values():
        threading.Thread(target=door.serve_forever, daemon=True).start()
    yield made
    for door in made.values():
        door.shutdown()
        door.server_close()


def ask(door, method, path, body=None, **headers):
    headers = {"Host": f"localhost:{door.port}", **{k.replace("_", "-"): v for k, v in headers.items()}}
    if body is not None:
        headers = {"Origin": f"http://localhost:{door.port}", "Content-Type": "application/json", **headers}
    c = http.client.HTTPConnection("127.0.0.1", door.server_address[1], timeout=10)
    c.request(method, path, body if body is None or isinstance(body, bytes) else json.dumps(body),
              {k: v for k, v in headers.items() if v is not None})
    r = c.getresponse()
    r.text = r.read().decode()
    c.close()
    return r


def signed_in(door) -> str:
    r = ask(door, "POST", "/api/sign-in", {"password": PASSWORD})
    cookie = r.getheader("Set-Cookie")
    assert r.status == 200 and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    return cookie.split(";")[0]


MOVE = {"do": "move", "rev": 0, "id": "one", "before": None}


def test_the_roadmap_needs_a_sign_in(doors):
    door = doors["roadmap"]
    for path in ("/", "/roadmap.js", "/roadmap.css"):
        r = ask(door, "GET", path)
        assert r.status == 200 and "The first" not in r.text
    for cookie in (None, "roadmap=x", "roadmap=", '="'):
        assert ask(door, "GET", "/api/roadmap", Cookie=cookie).status == 401
        assert ask(door, "POST", "/api/change", MOVE, Cookie=cookie).status == 401
    assert ask(door, "POST", "/api/sign-in", {"password": "wrong"}).status == 401
    assert ask(door, "POST", "/api/sign-in", {"password": ["x"]}).status == 401
    assert ask(door, "POST", "/api/sign-in", {"password": "\ud800" * 12}).status == 401
    cookie = signed_in(door)
    r = ask(door, "POST", "/api/change", MOVE, Cookie=cookie)
    assert r.status == 200 and json.loads(r.text)["roadmap"]["order"][-1] == "one"
    assert ask(door, "POST", "/api/change", MOVE, Cookie=cookie).status == 409
    assert ask(door, "POST", "/api/sign-out", {}, Cookie=cookie).status == 200
    assert ask(door, "GET", "/api/roadmap", Cookie=cookie).status == 401


@pytest.mark.parametrize("headers", [
    {"Origin": None}, {"Origin": "null"}, {"Origin": "http://localhost:8301"}, {"Origin": "http://127.0.0.1:8300"},
    {"Origin": "https://localhost:8300"}, {"Origin": "https://example.com"}, {"Content_Type": "text/plain"},
    {"Content_Type": "application/x-www-form-urlencoded"}, {"Sec_Fetch_Site": "same-site"}, {"Sec_Fetch_Site": "cross-site"},
], ids=str)
def test_an_order_from_any_other_page_is_refused(doors, headers):
    door = doors["roadmap"]
    cookie = signed_in(door)
    assert ask(door, "POST", "/api/change", MOVE, Cookie=cookie, **headers).status == 403
    assert json.loads(ask(door, "GET", "/api/roadmap", Cookie=cookie).text)["order"][0] == "one"


def test_a_finished_page_may_run_its_own_script_and_no_other():
    page = "<p>a &amp; b</p><SCRIPT>if (1 < 2) { x('&amp;') }</SCRIPT ><style>p{}</style>"
    inside = base64.b64encode(hashlib.sha256(b"if (1 < 2) { x('&amp;') }").digest()).decode()
    assert server.policy_for(page).endswith(f"script-src 'sha256-{inside}'")
    assert server.policy_for("<p>x</p>").endswith("script-src 'none'")


def test_the_home_and_learning_pages_take_no_orders(doors):
    door = doors["home"]
    assert "home" in ask(door, "GET", "/").text and "learn" in ask(door, "GET", "/learning").text
    for method, path in (("POST", "/"), ("POST", "/api/change"), ("GET", "/api/roadmap"), ("GET", "/roadmap.js"), ("GET", "/../state")):
        assert ask(door, method, path, {} if method == "POST" else None).status == 404


@pytest.mark.parametrize("name", ["home", "roadmap"])
def test_only_our_own_address_is_answered_and_every_answer_is_locked_down(doors, name):
    door = doors[name]
    for host in ("localhost", "evil.example:8300", "127.0.0.1:8300", ""):
        assert ask(door, "GET", "/", Host=host).status == 421
    for r in (ask(door, "GET", "/"), ask(door, "GET", "/gone")):
        policy = r.getheader("Content-Security-Policy")
        assert "default-src 'none'" in policy and "frame-ancestors 'none'" in policy
        assert not re.search(r"script-src[^;]*unsafe", policy)
        assert r.getheader("X-Content-Type-Options") == "nosniff" and r.getheader("Cache-Control") == "no-store"
        assert not r.getheader("Access-Control-Allow-Origin")


@pytest.mark.parametrize(("body", "headers", "status"), [
    (b"{", {}, 400), (b"[]", {}, 400), (b"[" * 30000, {}, 400), (b"x" * (server.MOST_BODY + 1), {}, 413),
    (b"{}", {"Content_Length": "-1"}, 411), (b"{}", {"Content_Length": "two"}, 411),
])
def test_a_strange_request_gets_a_plain_no(doors, body, headers, status):
    door = doors["roadmap"]
    assert ask(door, "POST", "/api/change", body, Cookie=signed_in(door), **headers).status == status


def test_the_roadmap_page_works_under_a_policy_that_refuses_inline_script():
    script = (server.WEB / "roadmap.js").read_text()
    assert "unsafe" not in server.PAGE_POLICY
    page = (server.WEB / "roadmap.html").read_text()
    assert "<script>" not in page and not re.search(r"\son\w+=|\sstyle=|<style", page), "the policy refuses inline script and style"
    assert not re.search(r"\bstyle=\"|eval\(|https?://", script)


# --- on the Mac --------------------------------------------------------------------------------


def test_the_container_is_locked_down_with_one_folder_to_write_to():
    assert SERVICE["image"] == yaml.safe_load((ROOT / "mac/agents/compose.yaml").read_text())["services"]["ops"]["image"]
    assert SERVICE["read_only"] is True and SERVICE["cap_drop"] == ["ALL"]
    assert SERVICE["security_opt"] == ["no-new-privileges:true"] and SERVICE["mem_limit"] == "128m"
    assert [v for v in SERVICE["volumes"] if not v.endswith(":ro")] == ["./state:/state"]
    assert {"./digest:/digest:ro", "./analyses:/analyses:ro"} <= set(SERVICE["volumes"])
    assert "ports" not in SERVICE and "extra_hosts" not in SERVICE and SERVICE["user"].startswith("${PLATFORM_UID")


def test_the_container_can_reach_nothing_but_the_gateway():
    assert SERVICE["networks"] == ["pages"]
    name = COMPOSE["networks"]["pages"]["name"]
    assert APPLIANCE["networks"]["pages"] == {"name": name, "internal": True}
    assert [n for n, s in APPLIANCE["services"].items() if "pages" in s["networks"]] == ["envoy"]


def test_the_pages_are_published_to_this_mac_only_and_agents_are_refused():
    published = APPLIANCE["services"]["envoy"]["ports"]
    ports = [*(port for port, _ in pages.DOORS.values()), pages.FRONT_DOOR_PORT]  # the last is the one sign-in (B365)
    assert published == [f"127.0.0.1:{port}:{port}" for port in ports]
    [subnet] = APPLIANCE["networks"]["egress"]["ipam"]["config"]
    assert subnet == {"subnet": render.EGRESS_SUBNET}
    listeners = {item["name"]: item for item in render.envoy_config(load(), "10.20.1.10")["static_resources"]["listeners"]}
    for name, (port, routes) in pages.DOORS.items():
        listener = listeners[f"pages_{name}"]
        assert listener["address"]["socket_address"]["port_value"] == port
        first, web = listener["filter_chains"][0]["filters"]
        [policy] = first["typed_config"]["rules"]["policies"].values()
        assert policy["principals"] == [{"direct_remote_ip": {"address_prefix": render.PUBLISHED_FROM, "prefix_len": 32}}]
        [host] = web["typed_config"]["route_config"]["virtual_hosts"]
        assert host["domains"] == [f"localhost:{port}"]
        assert [(r["match"]["headers"][0]["string_match"]["exact"], r["match"]["path"]) for r in host["routes"]] == list(routes)


def test_the_playbook_starts_it_with_pages_it_has_built_and_backs_up_what_chris_writes():
    ansible = ROOT / "mac/ansible"
    mac = yaml.safe_load((ansible / "group_vars/all.yml").read_text())
    assert mac["backup_when_there"] == ["{{ pages_dir }}/state/roadmap.json", "{{ pages_dir }}/state/ratings.json", "{{ pages_dir }}/state/question-marks.json",
                                        "{{ pages_dir }}/analyses-kept/analyses.jsonl"]
    assert mac["pages_dir"].endswith("/data/pages")
    assert "--if-there" in (ansible / "roles/backup/templates/backup.plist.j2").read_text()
    roles = yaml.safe_load((ansible / "site.yml").read_text())[0]["roles"]
    assert roles.index("appliance") < roles.index("pages") < roles.index("home")
    build = next(t for t in yaml.safe_load((ansible / "roles/pages/tasks/main.yml").read_text()) if "loop" in t and "make" in str(t["loop"]))
    for item in build["loop"]:
        argv = ["-m", *("" if "report_host" in a else a for a in item["make"]), "--out", "-"]
        done = subprocess.run([sys.executable, *argv], capture_output=True, text=True, check=True,
                              env={"PYTHONPATH": str(ROOT / "src"), "PATH": "/usr/bin:/bin"})
        assert "'none'" not in server.policy_for(done.stdout).split("script-src")[1] or item["page"] == "home"
        assert not re.search(r'href="[^"#]*\.html', done.stdout), "a hosted page can't link to a file"


def test_the_service_needs_nothing_but_python():
    """It gets no packages, so an import of one would stop it on the Mac."""
    subprocess.run([sys.executable, "-I", "-S", "-c",
                    f"import sys; sys.path.insert(0, {str(ROOT / 'src')!r}); import agent_platform.pages.server"], check=True)
