"""What 2.5.0 has on disk is read by 3.x as it is, and 2.5.0 reads the same home again after 3.x has run in it.

People are SENT back: a session whose host stays on 2.x is joined from 2.x, and the refusal prints the command. A
released version cannot be taught to refuse a home that is too new for it, so whatever 3.x writes has to be readable
by it. Held here by both programs themselves, on one home that has something in every store; and by the shape of each
file, so that a column or a key which 2.5.0 needs is missed on the day that it goes, and not by a person.
"""

from __future__ import annotations

import itertools
import json
import os
import shutil
import subprocess
import sys

import pytest

import majors
from majors import ROOT, Person, given_to_others, lost, port, shape, trees, unreadable_by_250, until  # noqa: F401
from older import Older

TEAM = [{"slot": "reviewer", "agent": "codex", "launch": "on_demand", "wake_on": []}]

#: Read by the 2.5.0 program, before 3.x and after it. What a person has, and not what a clock moves.
VIEWS = {"team": ("config", "team", "--json"), "remind_every": ("config", "remind_every", "--json"), "timezone": ("config", "timezone", "--json"),
         "name": ("config", "display_name", "--json"), "learnings": ("learn", "list", "--json"), "theme": ("theme", "--list"),
         "wake": ("wake", "show", "--json")}
LIVE = {"tasks": ("task", "list", "--json"), "files": ("file", "list", "--all", "--json"), "batch": ("batch", "status", "--json"), "rooms": ("rooms",)}

#: Of these two, only what somebody set: the rest is counted from the clock.
ONLY = {"wake": ("armed", "command", "notify", "settle", "min_gap"), "batch": ("id", "name", "state", "opened_by")}

#: What a moment changes in those answers, whoever is asked.
CLOCKS = {"age", "last_seen", "eta", "elapsed", "at", "served_at", "now", "seconds", "pace", "activity"}


def _still(value):
    if isinstance(value, dict):
        return {k: _still(v) for k, v in value.items() if k not in CLOCKS}
    return [_still(v) for v in value] if isinstance(value, list) else value


def _seen(person, tree, views):
    out = {}
    for name, argv in views.items():
        text = person.ok(tree, *argv)
        try:
            found = _still(json.loads(text))
            out[name] = {k: found.get(k) for k in ONLY[name]} if name in ONLY else found
        except ValueError:
            out[name] = text.replace(str(tree), "TREE")
    return out


@pytest.fixture()
def two(trees, tmp_path):  # noqa: F811
    old, three = trees.of("v2.5.0"), trees.three()
    alice, bob = Person(tmp_path / "alice"), Person(tmp_path / "bob")
    try:
        yield old, three, alice, bob
    finally:
        for person in (bob, alice):
            person.over(three, old)


def _fill(old, alice, bob, at):
    link = alice.hosts(old, at, "--name", "alice")
    bob.ok(old, "join", link, "--name", "bob", "--keep")
    alice.ok(old, "config", "team", json.dumps(TEAM))
    alice.ok(old, "config", "timezone", "Europe/Madrid")
    alice.ok(old, "config", "remind_every", "45")
    alice.ok(old, "theme", "--new", "mine")
    alice.ok(old, "learn", "add", "the build needs the cache", "--body", "or it takes an hour", "--tags", "build")
    # KEPT BY THE LISTENER, a moment after the command has ended: on a busy machine 2.5.0's own list was still empty when it was read below.
    until(lambda: json.loads(alice.ok(old, "learn", "list", "--json"))["learnings"])
    alice.ok(old, "batch", "start", "the release")
    alice.ok(old, "task", "propose", "a task", "--detail", "with words")
    alice.ok(old, "rooms", "--create", "secret", "--private", "--member", "bob")
    alice.ok(old, "send", "to everybody")
    alice.ok(old, "send", "to you alone", "--to", "bob")
    (alice.home / "work" / "plan.txt").write_text("the plan")
    alice.ok(old, "file", "send", str(alice.home / "work" / "plan.txt"), "--keep")
    alice.ok(old, "wake", "set", "/bin/true", "--yes")   # in this order: 2.5.0 loses a word after an option on Python 3.12.3


def test_the_port_of_a_session_is_none_that_somebody_else_is_given(monkeypatch):
    if len(set(range(20_000, 49_152)) - set(given_to_others())) > 1_000:        # with hardly any left all may be taken, and any will do
        assert not {port() for _ in range(20)} & {*given_to_others(), *range(49_152, 65_536)}
    monkeypatch.setattr(majors, "given_to_others", lambda: range(1024, 65_536))
    assert port() > 1023, "where all of them are given, one of those"


def test_everything_that_250_kept_is_there_under_3x_and_under_250_again(two):
    old, three, alice, bob = two
    at = port()
    _fill(old, alice, bob, at)
    was = {**_seen(alice, old, VIEWS), **_seen(alice, old, LIVE)}
    assert was["team"] and "secret" in was["rooms"] and "mine" in was["theme"], was
    bob.ok(old, "daemon", "stop")
    alice.kills(old)
    shapes = {who.home.name: shape(who.home) for who in (alice, bob)}
    settings = (alice.home / "c" / "config.json").read_bytes()

    # 3.x, IN THE SAME HOMES. Everybody who they were, with what they had, and the session goes on.
    alice.hosts(three, at, "--resume")
    assert {**_seen(alice, three, VIEWS), **_seen(alice, three, LIVE)} == was
    assert (alice.home / "c" / "config.json").read_bytes() == settings, "read, and not rewritten for having been read"
    bob.ok(three, "daemon", "start")
    until(lambda: bob.status(three)["state"] == "live")
    assert bob.status(three)["name"] == "bob"
    bob.ok(three, "send", "said on 3.x")
    alice.ok(three, "task", "propose", "a task of 3.x")
    alice.ok(three, "send", "for bob, on 3.x", "--to", "bob")
    heard = until(lambda: (t := bob.run(three, "recv", "--limit", "50").stdout) and "for bob, on 3.x" in t and t)
    assert "to everybody" in heard and "to you alone" in heard, "what 2.5.0 had left unread was still unread"
    bob.ok(three, "daemon", "stop")
    alice.kills(three)
    wrong = [w for who in (alice, bob) for w in unreadable_by_250(shapes[who.home.name], shape(who.home))]
    assert wrong == [], "\n".join(wrong)

    # AND BACK, by the released program itself.
    alice.hosts(old, at, "--resume")
    now = {**_seen(alice, old, VIEWS), **_seen(alice, old, LIVE)}
    assert {k: v for k, v in now.items() if k != "tasks"} == {k: v for k, v in was.items() if k != "tasks"}
    assert "a task of 3.x" in json.dumps(now["tasks"]) and "a task" in json.dumps(now["tasks"])
    bob.ok(old, "daemon", "start")
    until(lambda: bob.status(old)["state"] == "live")
    bob.ok(old, "send", "said on 2.5.0 again")
    said = alice.ok(old, "recv", "--limit", "50")
    assert "said on 3.x" in said and "said on 2.5.0 again" in said


def test_what_waited_to_be_sent_under_250_is_sent_by_3x_and_the_other_way_round(two, tmp_path):
    """The outbox and the worker's queue: the two places where something of a person's has been written and has gone nowhere yet."""
    old, three, alice, bob = two
    at = port()
    alice.hosts(old, at, "--name", "alice")
    bob.ok(old, "join", alice.link(old), "--name", "bob", "--keep")
    sid = bob.status(old)["session_id"]
    bob.ok(old, "daemon", "stop")

    runs = itertools.count()                # a port was the name, and the system gives one twice

    def store(tree, code):
        run = Older(tree / "src", tmp_path / f"x{next(runs)}")
        try:
            run(f"d = Path({str(bob.home / 'state' / 'sessions' / sid)!r})")
            run("from collab.worker import Store; from collab.client.operations import Outbox")
            return run(code)
        finally:
            run.close()

    store(old, "Store(d).configure({'agent': 'claude', 'scope': 'test'}) and None")
    for writer, reader, text in ((old, three, "queued by 2.5.0"), (three, old, "queued by 3.x")):
        store(writer, f"Store(d).send({text!r}, to='alice', to_id='p_0123456789ab', room='')")
        rows = store(reader, "Store(d).outbox()")
        assert text in json.dumps(rows), rows
        op = {"op_id": f"op_{'a' if writer is old else 'b'}" + "0" * 30, "kind": "note", "text": text}
        store(writer, f"Outbox(d).enqueue({op!r}) and None")
        kept = store(reader, f"Outbox(d).get({op['op_id']!r})")
        assert kept["op"]["text"] == text and kept["state"] == store(writer, f"Outbox(d).get({op['op_id']!r})")["state"]


def test_goals_requests_approvals_a_standbys_copy_and_a_stations_journal_go_there_and_back(trees, tmp_path):  # noqa: F811
    """The stores that no command of a person alone fills. 2.5.0's own hub, commands and stores do it, in its own tree, with
    that suite's stand-in for the approval's gesture; the files are then opened by 3.x, which goes on with them, and by 2.5.0."""
    old, three, filled, across = trees.of("v2.5.0"), trees.three(), tmp_path / "filled", ROOT / "tests" / "across" / "stores.py"
    inner = tmp_path / "old"
    shutil.copytree(old, inner, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(across, inner / "tests" / "test_stores.py")
    home = tmp_path / "home"
    home.mkdir()
    env = {**{k: v for k, v in os.environ.items() if not k.startswith(("COLLAB_", "PYTEST_"))}, "HOME": str(home), "COLLAB_TEST_LOCK": "off",
           "COLLAB_NO_TUNNEL": "1", "COLLAB_NO_WORKER": "1", "FILLED": str(filled)}
    done = subprocess.run([sys.executable, "-m", "pytest", "tests/test_stores.py", "-q", "-p", "no:cacheprovider", "-W", "ignore", f"--basetemp={tmp_path / 'in'}"],
                          cwd=inner, env={**env, "PYTHONPATH": str(inner / "src")}, capture_output=True, text=True, timeout=240)
    assert done.returncode == 0, done.stdout[-5000:]

    def by(tree, what):
        run = subprocess.run([sys.executable, "-W", "ignore", str(across), what, str(filled)], cwd=home, capture_output=True, text=True, timeout=120,
                             env={**env, "PYTHONPATH": str(tree / "src"), "COLLAB_CONFIG": str(home / "c" / "config.json"), "COLLAB_STATE_DIR": str(home / "s")})
        assert run.returncode == 0, f"{what} by {tree.name}: {run.stderr[-3000:]}"
        return json.loads(run.stdout) if what == "dump" else None
    was, first = by(old, "dump"), shape(filled)
    empty = [name for name, found in was.items() if not found]
    assert not empty, f"nothing was in {empty}, so nothing is shown of it"
    assert {r["state"] for r in was["requests"]} == {"awaiting_clarification", "committed"} and {a["state"] for a in was["approvals"]} >= {"pending", "consumed"}
    for tree, name in ((three, "3.x"), (old, "2.5.0, after 3.x")):
        found = by(tree, "dump")
        gone = lost(was, found)
        assert not gone, f"{name} does not find what 2.5.0 kept:\n" + "\n".join(gone)
        if tree is three:
            by(three, "touch")
            wrong = unreadable_by_250(first, shape(filled))
            assert wrong == [], "\n".join(wrong)
    # AND IT GOES ON under 2.5.0, with what 3.x put there beside its own.
    texts = [m["text"] for m in found["messages"]]
    assert "and it goes on" in texts and len(found["requests"]) == len(was["requests"]) + 1
    by(old, "touch")
    assert len(by(old, "dump")["requests"]) == len(was["requests"]) + 2


def test_a_layout_a_panel_and_a_scene_of_somebodys_own_go_there_and_back(trees, tmp_path):  # noqa: F811
    old, three, ann = trees.of("v2.5.0"), trees.three(), Person(tmp_path / "ann")
    ann.ok(old, "panel", "new", "mine")
    ann.ok(old, "panel", "add", "mine")
    ann.ok(old, "layout", "hide health")
    scene = ann.home / "c" / "scenes" / "harbour.json"
    scene.parent.mkdir(parents=True, exist_ok=True)
    scene.parent.chmod(0o700)               # neither collab takes a scene that others may write to, or its folder, and under Ubuntu's umask they might
    scene.write_text(json.dumps({"scene": 1, "name": "harbour", "nodes": {"participant": {"glyph": "[=]"}}}))
    scene.chmod(0o600)
    ann.ok(old, "scene", "use", "harbour")
    views = {"layout": ("layout", "show", "--json"), "panels": ("panel", "list"), "scenes": ("scene", "list")}

    def seen(tree):
        return {k: ann.ok(tree, *argv) for k, argv in views.items()}
    was, before = seen(old), {p: p.read_bytes() for p in (ann.home / "c").rglob("*") if p.is_file()}
    assert "my:mine" in was["layout"] and "harbour" in was["scenes"] and "mine" in was["panels"]
    assert seen(three) == was
    assert {p: p.read_bytes() for p in before} == before, "read, and not rewritten for having been read"
    ann.ok(three, "layout", "hide tasks")
    now = json.loads(ann.ok(old, "layout", "show", "--json"))
    assert set(now["layout"]["hidden"]) == {*json.loads(was["layout"])["layout"]["hidden"], "tasks"}
    ann.ok(old, "layout", "undo")
    assert json.loads(ann.ok(old, "layout", "show", "--json"))["layout"] == json.loads(was["layout"])["layout"], "one history for both"
    ann.ok(old, "scene", "check", "harbour")


def test_the_guard_says_which_column_and_what_250_would_do():
    """It runs over everybody's changes to 3.0, so what it says has to be enough to mend them by."""
    def one(**columns):
        return {"worker.db": {"queue": {"id": ("TEXT", 1, False, 1), **columns}}}
    had = one(text=("TEXT", 1, False, 0))
    cases = {"it had: «no such column: text»": one(), "«NOT NULL constraint failed: queue.held_until»": one(text=had["worker.db"]["queue"]["text"], held_until=("REAL", 1, False, 0)),
             "was TEXT NOT NULL and is INTEGER": one(text=("INTEGER", 0, False, 0)), "«no such table: queue»": {"worker.db": {}}}
    for told, now in cases.items():
        (line,) = unreadable_by_250(had, now)
        assert "worker.db" in line and "queue" in line and told in line, line
    fine = one(text=had["worker.db"]["queue"]["text"], held_until=("REAL", 0, False, 0), since=("REAL", 1, True, 0))
    assert unreadable_by_250(had, fine) == [], "a column that may be empty, or has a default, is one that 2.5.0 leaves alone"
    assert lost({"goals": [{"id": 1, "state": "active"}]}, {"goals": [{"id": 1, "state": "offered", "new": 1}]}) == [
        "goals[id=1].state: 2.5.0 kept 'active', and it is 'offered' now"]
