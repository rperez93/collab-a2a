"""When a reviewer last looked, told to the session and to the person on its machine.

Nothing served it: a reviewer whose passes had stopped seeing anything was drawn
as covering its subjects like any other.
"""
from __future__ import annotations

import json
import time

import pytest

from collab.client import review_status
from collab.client.daemon import DaemonPaths
from collab.client.hub_client import HubClient
from test_the_daemon_reviews_without_a_model import TWO, _list, _wiring, every, world  # noqa: F401
from whole_daemon import until


def _roster(world):
    with HubClient(world.live["base"], "hal-token") as hub:
        return {p["name"]: p.get("stats") or {} for p in hub.participants()["participants"]}


def _said(world):
    status = json.loads((DaemonPaths(world.profile.dir).root / "status.json").read_text())
    return review_status.figures(status, running=True)


def test_the_time_of_the_last_whole_pass_is_on_the_roster_and_leaves_it_with_the_review(world, every):
    cal = world.people["cal"].id

    def meanwhile(daemon):
        until(lambda: _roster(world)["cal"].get("reviewed_at"), "the time on the roster", 40)
        first = _roster(world)["cal"]["reviewed_at"]
        assert abs(first - time.time()) < 30
        until(lambda: _roster(world)["cal"]["reviewed_at"] > first, "a later one", 40)
        assert "reviewed_at" not in _roster(world)["hal"], "hal runs no review"
        until(lambda: (_said(world) or {}).get("reviewed_at"), "the same in the status file")
        said = _said(world)
        assert said["on"] and cal in said["reviewing"] and said["saw_everything"] is True
        every(0)
        until(lambda: "reviewed_at" not in _roster(world)["cal"], "it gone", 40)
        until(lambda: not _said(world)["on"], "the status file to say off")

    world.run(meanwhile, 120)


def test_a_pass_that_did_not_see_everything_is_no_review(tmp_path):
    wiring, snapshot = _wiring(tmp_path, *TWO)
    wiring.run(snapshot, live=False, now=60.0, wall=5000.0)
    assert wiring.reviewed_at is None and wiring.began == 5000.0
    wiring.note_clock({}, {"server_time": 5100.0}, 5000.0)
    wiring.run(snapshot, live=True, now=60.0, wall=5000.0)
    assert wiring.reviewed_at == 5100.0, "by the hub's clock, which every reader shares"
    wiring.run(snapshot, live=False, now=61.0, wall=5001.0)
    assert wiring.reviewed_at == 5100.0
    figures = wiring.figures(61.0, 5001.0, 2)
    assert figures["complete"] is False and figures["waiting"] == 2 and figures["began_at"] == 5001.0
    assert 5001.0 < figures["due_at"] <= 5061.0
    assert figures["reviewing"] == {"p_ann": "self-review", "p_bob": "local"}


def _figures(**extra):
    return {"every": 60.0, "began_at": 1000.0, "reviewed_at": 1000.0, "complete": True, "due_at": 1060.0,
            "reviewing": {"p_bob": "local"}, "found": 1, "waiting": 0, **extra}


@pytest.mark.parametrize("found, line", [
    ({}, "reviews bob (same machine) · last pass 20 s ago · next in 40 s"),
    ({"waiting": 1}, "reviews bob (same machine) · last pass 20 s ago · next in 40 s"
                     " · 1 finding not at the hub yet"),
    ({"complete": False, "due_at": 1010.0}, "reviews bob (same machine) · last pass 20 s ago, without seeing"
                                            " everything · next one due now"),
    ({"reviewing": {}, "began_at": None}, "reviews nobody · no pass yet · next in 40 s"),
    ({"every": 0, "due_at": None}, "off: this machine reviews nobody (orchestration_review_interval_seconds is 0)"),
    ({"reviewing": {f"p_{n}": "local" for n in range(8)}, "began_at": None, "due_at": None},
     "reviews " + ", ".join(f"p_{n} (same machine)" for n in range(6)) + " and 2 more · no pass yet"),
    # A file is read as it is found.
    ({"reviewing": 3, "began_at": "x", "due_at": float("inf"), "waiting": True}, "reviews nobody · no pass yet")])
def test_the_line_for_a_person(found, line):
    said = review_status.figures({"review": _figures(**found)}, running=True)
    assert review_status.line(said, 1020.0, {"p_bob": "bob"}) == line


def test_a_daemon_that_is_not_running_reviews_nobody_however_fresh_its_file(tmp_path):
    assert review_status.figures({"review": _figures()}, running=False) is None
    assert review_status.figures({}, running=True) is None


def test_collab_status_says_whom_this_machine_reviews_and_nothing_when_it_is_stopped(
        tmp_path, monkeypatch, capsys):
    """The figures were in a file and the line in a function, and the command a
    person reads printed neither. Run through `collab status` itself: the line
    with the roster's name, the same figures under `--json`, and with the
    listener stopped no `review` at all – nobody is reviewed then, however
    fresh the file."""
    import os

    from collab import cli
    from collab.config import SessionProfile

    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    profile = SessionProfile(session_id="s_rev", url="http://127.0.0.1:1", name="ann", host_name="h",
                             token="t", home=str(tmp_path / "home"), participant_id="p_ann")
    profile.save(make_current=True)
    root = DaemonPaths(profile.dir).root
    root.mkdir(parents=True, exist_ok=True)
    now = time.time()
    (root / "status.json").write_text(json.dumps({"review": _figures(
        began_at=now - 20, reviewed_at=now - 20, due_at=now + 40, waiting=1)}))
    (root / "snapshot.json").write_text(json.dumps(
        {"participants": [{"id": "p_bob", "name": "bob\x1b[2J"}]}))

    monkeypatch.setattr(cli, "is_running", lambda p: os.getpid())
    assert cli.main(["status", "--json"]) == 0
    review = json.loads(capsys.readouterr().out)["review"]
    assert review["reviewing"] == {"p_bob": "local"} and review["to_send"] == 1
    assert cli.main(["status"]) == 0
    line = next(row for row in capsys.readouterr().out.splitlines() if row.strip().startswith("review "))
    assert "reviews bob" in line and "(same machine)" in line and "1 finding not at the hub yet" in line
    assert "\x1b[2J" not in line, "a peer's name is printed clean"

    monkeypatch.setattr(cli, "is_running", lambda p: None)
    assert cli.main(["status", "--json"]) == 0
    assert "review" not in json.loads(capsys.readouterr().out)
    assert cli.main(["status"]) == 0
    assert not [row for row in capsys.readouterr().out.splitlines() if row.strip().startswith("review ")]
