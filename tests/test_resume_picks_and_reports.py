"""`collab resume` picks by project, goal and date, and reports before it dispatches (plan M5.4).

The faults:
- a picker that hides the goal, the last activity or whether you hosted it;
- «resume yesterday's authentication work» resuming the wrong session, or
  PICKING ONE of two that fit equally instead of asking;
- a report that calls an agent «resumed» whose process is gone, or says
  nothing of a request the station left uncertain, a goal maybe typed, or a
  request still waiting for the hub – the things a resume must not replay;
- a report that writes anything, or takes an unreadable record for an empty one;
- a goal's words or a name reaching the terminal as anything but text.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from collab import resume_picker as R
from collab import resume_report as Rep
from collab.config import SessionProfile

DAY = 86400


def _session(home: Path, sid: str, *, project: str, goal: str = "", age: float = 0.0,
             host: bool = False) -> Path:
    folder = home.parent / "work" / project
    folder.mkdir(parents=True, exist_ok=True)
    profile = SessionProfile(session_id=sid, url="http://127.0.0.1:1", name="me", host_name="host",
                             token="t", is_host=host, home=str(home), participant_id="p_me",
                             working_path=str(folder))
    profile.dir.mkdir(parents=True, exist_ok=True)
    profile.save(make_current=False)
    snapshot = {"you_id": "p_me", "participants": [], "tasks": []}
    if goal:
        snapshot["goal"] = {"id": "g_1", "revision": 1, "objective": goal, "checks": []}
    (profile.dir / "snapshot.json").write_text(json.dumps(snapshot))
    when = time.time() - age
    for name in ("snapshot.json", "profile.json"):
        os.utime(profile.dir / name, (when, when))
    return profile.dir


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    h = tmp_path / "home" / ".collab"
    h.mkdir(parents=True)
    return h


# --- the picker and the match --------------------------------------------------------------

def test_the_picker_shows_project_goal_last_activity_and_role(home):
    _session(home, "s_auth", project="billing-api", goal="move login to the new authentication service",
             age=3 * 3600, host=True)
    found = R.candidates(home)
    shown = R.line(1, found[0])
    for part in ("billing-api", "move login to the new authentication", "last active 3h ago", "host", "s_auth"):
        assert part in shown, (part, shown)


def _noon(days_ago: int) -> float:
    """Seconds ago to noon, `days_ago` days back – a time that is on that date whatever the hour now."""
    from datetime import datetime, timedelta
    noon = (datetime.now() - timedelta(days=days_ago)).replace(hour=12, minute=0, second=0, microsecond=0)
    return time.time() - noon.timestamp()


def test_yesterdays_authentication_work_finds_the_one_session_that_fits(home):
    _session(home, "s_auth", project="billing-api", goal="authentication rewrite", age=_noon(1))
    _session(home, "s_pay", project="payments", goal="refund flow", age=600)
    _session(home, "s_old", project="identity", goal="authentication audit", age=_noon(9))
    found = R.match(R.candidates(home), "resume yesterday's authentication work")
    assert [c.session_id for c in found] == ["s_auth"]
    assert [c.session_id for c in R.match(R.candidates(home), "auth")] in (["s_auth", "s_old"],
                                                                           ["s_old", "s_auth"])
    assert R.match(R.candidates(home), "the kubernetes migration") == []


def test_two_that_fit_equally_are_asked_about_never_picked(home):
    _session(home, "s_a", project="web", goal="authentication for web", age=600)
    _session(home, "s_b", project="mobile", goal="authentication for mobile", age=900)
    said, asked = [], []
    chosen = R.pick(R.candidates(home), request="authentication", ask=lambda q: asked.append(q) or "",
                    out=said.append)
    assert chosen is None and asked, "two equal matches were decided without asking"
    assert "2 sessions match equally" in said[0]
    chosen = R.pick(R.candidates(home), request="authentication", ask=lambda q: "2", out=said.append)
    assert chosen == "s_b"
    assert R.pick(R.candidates(home), request="mobile authentication", ask=lambda q: "1",
                  out=said.append) == "s_b"


def test_a_hostile_goal_is_shown_as_text(home):
    _session(home, "s_x", project="web", goal="evil\x1b[2J\u202e\nsecond line", age=60)
    shown = R.line(1, R.candidates(home)[0])
    assert "\x1b" not in shown and "\n" not in shown and "\u202e" not in shown


# --- the report ------------------------------------------------------------------------------

def _station(tmp_path) -> Path:
    from collab.client.exclusive import stamp_for
    station = tmp_path / "station"
    station.mkdir()
    (station / "slots.json").write_text(json.dumps({
        "builder": {"name": "builder", "started_by": "station", "stamp": stamp_for(os.getpid()).encode()},
        "reviewer": {"name": "reviewer", "started_by": "station", "stamp": stamp_for(os.getpid()).encode()
                     .replace(str(os.getpid()), "999999", 1)},
    }))
    from collab.client.dispatch_journal import DispatchJournal
    journal = DispatchJournal(station / "journal")
    journal.reserve("op_" + "d" * 32, "x" * 64)
    journal.mark("op_" + "d" * 32, "uncertain")
    return station


def test_the_report_names_what_runs_what_must_start_and_what_is_held(home, tmp_path):
    session = _session(home, "s_r", project="web", age=60)
    snapshot = json.loads((session / "snapshot.json").read_text())
    snapshot["participants"] = [{"id": "p_me", "name": "me", "connected": True},
                                {"id": "p_f", "name": "friday", "connected": False}]
    snapshot["tasks"] = [{"id": "T1", "state": "TASK_STATE_COMPLETED"}, {"id": "T2", "state": "TASK_STATE_WORKING"}]
    (session / "snapshot.json").write_text(json.dumps(snapshot))
    from collab.client.goal_delivery import Deliveries
    box = Deliveries(session)
    box.note(goal_id="g_held", revision=1, handle="th_1", generation=1, seq=5, issuer="p_x",
             intake={"id": "in_1", "revision": 1}, objective="o", checks=["c"])
    box.move("g_held", 1, frm="pending", to="uncertain", reason="test")
    box.note(goal_id="g_noth", revision=1, handle="th_1", generation=1, seq=6, issuer="p_x",
             intake={"id": "in_2", "revision": 1}, objective="o", checks=["c"])
    box.move("g_noth", 1, frm="pending", to="unsupported", reason="test")
    box.note(goal_id="g_wait", revision=1, handle="th_1", generation=1, seq=7, issuer="p_x",
             intake={"id": "in_3", "revision": 1}, objective="o", checks=["c"])
    from collab.client.operations import Outbox
    from collab import orchestration_schema as schema
    Outbox(session).enqueue({"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_r",
                             "body": {"slot": "helper"}})
    station = _station(tmp_path)
    before = {p: p.read_bytes() for p in list(session.rglob("*")) + list(station.rglob("*")) if p.is_file()}

    class Verdict:
        state = "verified"
    facts = Rep.build(session, station_dir=station, public_url="https://x.example", session_id="s_r",
                      probe=lambda url, sid: Verdict())
    said = Rep.line(facts)
    assert "resumed: builder (still running)" in said, said
    assert "to start: reviewer" in said
    assert "offline: friday" in said and "already done: T1" in said and "T2" not in said
    assert f"uncertain: op_{'d' * 32} – held, not replayed" in said
    assert "goal delivery uncertain: g_held" in said
    assert "uncertain: goals with no thread here to type into: g_noth" in said
    assert "1 goal held here, waiting to be typed" in said
    assert "1 request still to reach the hub" in said
    assert "public route: verified" in said
    after = {p: p.read_bytes() for p in list(session.rglob("*")) + list(station.rglob("*")) if p.is_file()}
    assert {p: b for p, b in after.items() if p in before} == before, "the report wrote to a record"


def test_no_public_url_is_not_checked_and_an_unreadable_record_is_said(home, tmp_path):
    session = _session(home, "s_u", project="web", age=60)
    station = tmp_path / "station"
    (station / "journal").mkdir(parents=True)
    (station / "journal" / "dispatch.db").write_bytes(b"not a database at all" * 100)
    said = Rep.line(Rep.build(session, station_dir=station))
    assert "public route: not checked" in said
    assert "could not read: station journal" in said


def test_a_resume_whose_report_cannot_be_built_says_so_and_a_broken_list_names_the_way_by_id(
        monkeypatch, capsys):
    """The report line is where a person learns what is held and must not be
    replayed; skipped in silence, a resume reads as «nothing is held». And a
    picker that cannot list the saved sessions must end with the command that
    still works, not a traceback. Both were reachable with one hostile
    snapshot on disk (200,000 «[»)."""
    import argparse
    import contextlib
    from collab import cli, resume_picker, resume_report

    def deep(*args, **kwargs):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(resume_picker, "candidates", deep)
    monkeypatch.setattr(cli, "collab_home", lambda: __import__("pathlib").Path("/nonexistent-home"))
    args = argparse.Namespace(session_id="yesterday billing", home="", keep=False,
                              no_daemon=True, no_tunnel=True)
    assert cli.cmd_resume(args) == 1
    said = capsys.readouterr()
    assert "could not be listed (RecursionError)" in said.out + said.err
    assert "collab resume SESSION_ID" in said.out + said.err


def test_a_report_that_cannot_be_built_is_said_before_the_resume_goes_on(tmp_path, monkeypatch, capsys):
    """Through the real `cmd_resume` on a saved session: the report raises, the
    resume says the line could not be read and what to use instead, and then
    carries on to its own next step (here a hub that is not there)."""
    import argparse
    from collab import cli, resume_report
    from collab.config import SessionProfile
    home = tmp_path / "home"
    work = tmp_path / "work"
    work.mkdir()
    profile = SessionProfile(session_id="s_saved", url="http://127.0.0.1:9", name="me",
                             host_name="host", token="t", home=str(home), participant_id="p_me")
    profile.cwd = str(work) if hasattr(profile, "cwd") else None
    profile.save(make_current=False)
    from collab import saved_sessions as saved
    monkeypatch.setattr(saved, "working_directory", lambda record: work)
    monkeypatch.setattr(saved, "saved_sessions", lambda h: [{"session_id": "s_saved"}])

    def deep(*args, **kwargs):
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(resume_report, "build", deep)
    monkeypatch.chdir(tmp_path)
    args = argparse.Namespace(session_id="s_saved", home=str(home), keep=False,
                              no_daemon=True, no_tunnel=True)
    assert cli.cmd_resume(args) == 1                 # no hub at that address
    said = capsys.readouterr()
    text = said.out + said.err
    assert "resume report: could not be read (RecursionError)" in text
    assert "collab status" in text
    assert "cannot resume s_saved" in text, "the resume went on to its own step after saying so"


# --- the adversarial pass (A1, A2, A7): hostile records on disk ------------------------------

def test_a_snapshot_nested_past_the_parser_neither_crashes_the_picker_nor_hides_the_report(home):
    """A1: a snapshot of 200,000 «[» raised RecursionError out of `candidates()` (crashing
    `collab resume`) and out of the report (silently absent). Now: no goal in the picker,
    and the report names the record it could not read."""
    session = _session(home, "s_deep", project="web", goal="x", age=60)
    (session / "snapshot.json").write_text("[" * 200000)
    found = R.candidates(home)
    assert [c.session_id for c in found] == ["s_deep"] and found[0].goal == ""
    said = Rep.line(Rep.build(session))
    assert "could not read: roster snapshot" in said, said


def test_a_hostile_folder_name_and_session_id_are_shown_as_text(home, tmp_path):
    """A2: the project (the working folder's name) reached the terminal uncleaned."""
    folder = tmp_path / "proj\x1b[2Jevil\u202e"
    folder.mkdir()
    profile = SessionProfile(session_id="s_ok", url="http://x", name="me", host_name="h", token="t",
                             home=str(home), participant_id="p", working_path=str(folder))
    profile.dir.mkdir(parents=True)
    profile.save(make_current=False)
    shown = R.line(1, R.candidates(home)[0])
    assert "\x1b" not in shown and "\u202e" not in shown and "evil" in shown, repr(shown)


def test_an_unreadable_outbox_and_slot_book_are_named_not_taken_for_empty(home, tmp_path):
    """A7: `Outbox.figures` gives empty figures for a file it cannot read, which the line
    reported as nothing waiting."""
    session = _session(home, "s_o", project="web", age=60)
    from collab.client.operations import Outbox
    Outbox(session).path.write_bytes(b"not a database" * 64)
    station = tmp_path / "station"
    station.mkdir()
    (station / "slots.json").write_text("[" * 200000)
    said = Rep.line(Rep.build(session, station_dir=station))
    assert "outbox" in said.split("could not read:")[1] and "station slot book" in said, said


def test_a_snapshot_with_hostile_shapes_does_not_raise(home):
    session = _session(home, "s_shape", project="web", age=60)
    (session / "snapshot.json").write_text(json.dumps({"participants": "abc", "tasks": {"T": 1}}))
    Rep.line(Rep.build(session))
