"""A station outlives the window its terminal was handed over from.

Measured between two hosts, on 2.5.0: the owner typed `collab remote-launch allow` in tmux, closed that window and went on
working in the same session. Every launch from the other machine then came back as a bare `failed`; the machine stayed on
offer for the next one; and each attempt left a member on the roster, present, with a listener and no agent. Here: another
window of the same tmux session takes the agent; where the session has ended too, nobody is enrolled, whoever asked reads
one fixed sentence, and the machine goes off offer until its owner hands over a terminal again.

Real tmux servers, each on a socket of its own; the enrolment and the listener are stand-ins.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import time
from types import SimpleNamespace

import pytest

import test_the_station_launches_once as launches
from collab import orchestration_schema as schema, remote_launch_cli
from collab.client import remote_launch as remote, station as station_mod, station_forward, station_ipc
from collab.client.terminal_backend import BackendError, NoWindow
from collab.client.tmux_backend import TmuxBackend
from test_the_station_launches_once import station  # noqa: F401  (fixture)

SESSION = launches.SESSION
pytestmark = pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")


class Tmux:
    def __init__(self, sock):
        self.sock = str(sock)

    def __call__(self, *argv, check=True):
        return subprocess.run(["tmux", "-S", self.sock, "-f", "/dev/null", *argv], capture_output=True, text=True,
                              timeout=10, check=check).stdout.strip()

    def session(self, name):
        return self("new-session", "-d", "-P", "-F", "#{pane_id}", "-s", name, "-x", "120", "-y", "40", "sleep 600")


@pytest.fixture
def tmux(tmp_path):
    made = Tmux(tmp_path / "t.sock")
    yield made
    made("kill-server", check=False)


def _terminal(tmux, pane):
    return {"backend": "tmux", "decision": "tmux", "reason": "test", "automation": True, "stop": False,
            "socket": tmux.sock, "pane": pane}


@pytest.fixture
def given(station, tmux, monkeypatch, tmp_path):  # noqa: F811
    """The station with a real terminal handed over: the first window of the session `work`."""
    monkeypatch.setattr(station, "backend", lambda: station_mod.Station.backend(station))
    (tmp_path / "bin" / "fake-codex").write_text("#!/bin/sh\nexec sleep 600\n")
    pane = tmux.session("work")
    station.handle({"op": "set_terminal", "terminal": _terminal(tmux, pane)})
    return SimpleNamespace(station=station, tmux=tmux, pane=pane)


def _ask(st, slot="builder"):
    op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": SESSION, "body": {"slot": slot}}
    result = st.handle({"op": "execute", "operation": op, "issuer_id": "p_x", "session_policy": {"legacy": True}})
    deadline = time.monotonic() + 15
    while result["state"] in ("reserved", "started") and time.monotonic() < deadline:
        time.sleep(0.05)
        result = st.handle({"op": "status", "op_id": op["op_id"]})
    return op, result


def test_the_agent_opens_in_another_window_of_the_session_once_the_one_that_was_typed_in_has_gone(given):
    """It failed with «the caller's pane %0 is gone», before a person who sat in that very session."""
    given.tmux("new-window", "-d", "-t", "work:", "sleep 600")
    other = given.tmux.session("elsewhere")
    given.tmux("kill-pane", "-t", given.pane)
    _, result = _ask(given.station)
    assert result["state"] == "joined", result
    where = given.tmux("list-panes", "-a", "-F", "#{session_name} #{@collab_slot} #{pane_id}").splitlines()
    assert [row.split()[0] for row in where if " builder " in row] == ["work"], (where, other)
    assert not remote.no_window(SESSION)


def test_a_station_that_was_started_again_still_knows_the_session(given):
    """The place is kept beside the terminal: known to the process alone, one restart had the fault back."""
    given.tmux("new-window", "-d", "-t", "work:", "sleep 600")
    given.tmux("kill-pane", "-t", given.pane)
    given.station.terminal = given.station._load_terminal()
    assert _ask(given.station)[1]["state"] == "joined"


@pytest.mark.parametrize("ended", ["session", "server"])
def test_with_the_session_gone_nobody_is_enrolled_and_the_machine_goes_off_offer(given, ended, monkeypatch):
    """It enrolled the agent first and looked for a window afterwards: a member was left for every attempt."""
    monkeypatch.setattr(remote, "believed", lambda profile: "allow")
    who = SimpleNamespace(session_id=SESSION)
    if ended == "session":
        given.tmux.session("elsewhere")
        given.tmux("kill-session", "-t", "work")
    else:
        given.tmux("kill-server")
    assert remote.published(who) == "allow", "nobody has looked yet"
    op, result = _ask(given.station)
    assert (result["state"], result["class"], result["sentence"]) == ("needs_local_action", "other", "no_window")
    assert given.station.enrolled == []
    assert remote.published(who) == "", "or the hub goes on choosing it"
    said = station_forward.status_operation(op, result)["body"]
    assert said == {"of": op["op_id"], "state": "needs_local_action", "class": "other", "detail": station_forward.NO_WINDOW}

    # AND BACK, by the owner's own hand: another terminal.
    given.station.handle({"op": "set_terminal", "terminal": _terminal(given.tmux, given.tmux.session("again"))})
    assert remote.published(who) == "allow"
    assert _ask(given.station)[1]["state"] == "joined"


def test_a_new_server_on_the_same_socket_is_not_the_one_that_was_given(given):
    """tmux counts from `$0` and `%0` again. By number alone the agent opened in a session nobody had handed over."""
    given.tmux("kill-server")
    time.sleep(0.1)
    assert given.tmux.session("a-persons-own") == given.pane, "the same number, or this shows nothing"
    _, result = _ask(given.station)
    assert result["state"] == "needs_local_action"
    assert given.tmux("list-panes", "-a", "-F", "#{@collab_slot}") == ""


def test_a_server_that_does_not_answer_is_not_called_gone(given, monkeypatch):
    """Two seconds of a stopped tmux must not take the machine off offer until somebody types a command."""
    def silent(self, *commands, mutating):
        raise BackendError("tmux did not answer within 2 s", uncertain=mutating)
    monkeypatch.setattr(TmuxBackend, "_run", silent)
    assert given.station.window_gone() == ""
    assert not remote.no_window(SESSION)


def test_an_answer_that_cannot_be_read_does_not_say_that_the_session_ended(given, monkeypatch):
    """Another tmux may write its list in another way. Taken for «it has ended», the machine went off offer by a guess."""
    monkeypatch.setattr(TmuxBackend, "_run", lambda self, *commands, mutating: "%9 $9 5 77\n")
    assert given.station.window_gone() == "" and not remote.no_window(SESSION)


def test_the_listener_of_a_launch_that_found_no_window_is_ended_and_the_member_kept(given, monkeypatch):
    """The session can end while the agent is being enrolled. Left running, the listener had the member stand on the
    roster as present: messages went to it, and nobody was there."""
    stopped, begun = [], []
    monkeypatch.setattr(station_mod, "_stop_listener", lambda home, session: stopped.append(home) or True)
    enrol = station_mod._enrol

    def and_then_it_ends(*args):
        profile = enrol(*args)
        given.tmux("kill-server")
        return profile
    monkeypatch.setattr(station_mod, "_enrol", and_then_it_ends)
    _, result = _ask(given.station)
    assert (result["state"], result["sentence"]) == ("needs_local_action", "no_window")
    assert stopped == [str(given.station.enrolled[0]["home"])]
    member = given.station.slots.get("builder")["participant_id"]

    # THE NEXT LAUNCH IS THAT MEMBER, and has its listener again.
    monkeypatch.setattr("collab.client.daemon_files.is_running", lambda profile: False)
    monkeypatch.setattr("collab.client.onboard.spawn_daemon", lambda profile, follow: begun.append(profile.participant_id))
    given.station.handle({"op": "set_terminal", "terminal": _terminal(given.tmux, given.tmux.session("again"))})
    _, result = _ask(given.station)
    assert (result["state"], result["participant_id"]) == ("joined", member)
    assert begun == [member] and len(given.station.enrolled) == 1


def test_a_launch_nobody_knows_the_end_of_keeps_its_listener(station, monkeypatch):  # noqa: F811
    """`uncertain`: an agent may be at work in a window that was not seen, and would be cut off from the session."""
    stopped = []
    monkeypatch.setattr(station_mod, "_stop_listener", lambda home, session: stopped.append(home) or True)
    station.fake.fail_with = BackendError("tmux did not answer within 2 s", uncertain=True)
    assert _ask(station)[1]["state"] == "uncertain"
    assert stopped == []


@pytest.mark.parametrize("why", ["pane", "folder", "program", "exit"])
def test_no_word_of_the_stations_own_reaches_the_other_members(given, why, monkeypatch, tmp_path):
    """Every member can read a status. The station's detail names panes, folders and programs of a machine that is not theirs."""
    if why == "pane":
        given.tmux("kill-server")
    elif why == "folder":
        monkeypatch.setattr(station_mod, "_local_route", lambda sid: ("http://127.0.0.1:1#invite", str(tmp_path / "gone")))
    elif why == "program":
        (tmp_path / "bin" / "fake-codex").unlink()
    else:
        (tmp_path / "bin" / "fake-codex").write_text("#!/bin/sh\nexit 3\n")
    monkeypatch.setattr(station_mod, "_stop_listener", lambda home, session: True)
    op, result = _ask(given.station)
    assert result["state"] in ("needs_local_action", "unavailable", "failed") and result["detail"], result
    body = station_forward.status_operation(op, result)["body"]
    assert body.get("detail", "") in ("", station_forward.NO_WINDOW)
    assert set(body) <= {"of", "state", "class", "detail"}
    sent = json.dumps(body)
    for private in (str(tmp_path), given.pane, "fake-codex", given.tmux.sock):
        assert private not in sent


def test_the_command_says_that_it_is_allowed_and_that_there_is_no_window(given, monkeypatch, capsys):
    """`collab remote-launch` said «allow», and nothing of why every request to this machine came to nothing."""
    door = SimpleNamespace(_call=lambda op, **fields: given.station.handle({"op": op, **fields}),
                           status=lambda op_id="": given.station.handle({"op": "status", "op_id": op_id}))
    monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, sid: door))
    monkeypatch.setattr("collab.launch_cli.terminal_line", lambda setting: ("", False, None))
    monkeypatch.setattr(remote, "setting", lambda sid: {"mode": "allow", "participant": "p_me", "home": "", "approved": {}})
    monkeypatch.setattr(remote, "proof", lambda sid, kept=0.0: {"mode": "allow", "approved": {}})
    monkeypatch.setattr(remote, "asking", lambda profile: [])
    monkeypatch.setattr(remote_launch_cli, "_names", lambda profile: {})
    who = SimpleNamespace(session_id=SESSION, participant_id="p_me")
    show = SimpleNamespace(action="show", op=None, json=False)
    remote_launch_cli.run(show, who)
    assert "no window" not in capsys.readouterr().out
    assert remote_launch_cli._station(SESSION) == ""
    given.tmux("kill-server")
    remote_launch_cli.run(show, who)
    said = " ".join(capsys.readouterr().out.split())
    assert "allowed, but there is no window to start in" in said and "`collab remote-launch allow` inside tmux" in said
    assert remote_launch_cli._station(SESSION) == remote_launch_cli.GONE
    remote_launch_cli.run(SimpleNamespace(action="show", op=None, json=True), who)
    assert json.loads(capsys.readouterr().out)["window"] is False


def test_where_raises_only_for_what_is_known(tmux):
    """A backend that was never told a place, and whose pane has gone, cannot say which session it was."""
    pane = tmux.session("work")
    tmux("new-window", "-d", "-t", "work:", "sleep 600")
    tmux("kill-pane", "-t", pane)
    backend = TmuxBackend(tmux.sock, session=SESSION, anchor_pane=pane)
    backend.remember({"session": "$0", "created": 5, "server": ""})
    with pytest.raises(NoWindow):
        backend.where()


def test_a_pane_that_two_sessions_show_is_taken_for_the_one_it_was_handed_over_in(tmux):
    """`tmux new-session -t work` shows the same windows a second time, and tmux lists each pane once for either, by the
    sessions' names. The agent opened in the other session, which its owner may be about to end."""
    backend = TmuxBackend(tmux.sock, session=SESSION, anchor_pane=tmux.session("work"))
    first = backend.where()
    tmux("new-session", "-d", "-s", "a-second-look", "-t", "work")
    assert len(tmux("list-panes", "-a").splitlines()) == 2, "listed twice, or this shows nothing"
    assert backend.where() == first


def test_a_terminal_handed_over_while_the_last_one_is_looked_for_is_not_marked_as_gone(given):
    """Its owner types `collab remote-launch allow` again just then: the new window was noted as gone with the old one."""
    pane = given.tmux.session("again")

    class Slow:
        def where(self):
            given.station.handle({"op": "set_terminal", "terminal": _terminal(given.tmux, pane)})
            raise NoWindow("the tmux session it opened windows in has ended")
    assert given.station.window_gone(Slow())
    assert given.station.terminal["pane"] == pane and not remote.no_window(SESSION)


def test_a_terminal_kept_by_a_build_that_did_not_note_its_place_is_looked_at_when_a_station_begins(given):
    """The update comes while the window is still open, and it is closed afterwards: known only if somebody had looked."""
    given.station.terminal = {k: v for k, v in given.station.terminal.items() if k != "place"}
    given.station.recover_after_restart()
    given.tmux("new-window", "-d", "-t", "work:", "sleep 600")
    given.tmux("kill-pane", "-t", given.pane)
    assert _ask(given.station)[1]["state"] == "joined"


def test_a_station_that_was_never_given_a_terminal_says_the_same_sentence(given):
    given.station.terminal = None
    _, result = _ask(given.station)
    assert (result["state"], result["class"], result["sentence"]) == ("needs_local_action", "other", "no_window")


def test_the_listener_of_an_agent_that_is_there_is_not_ended_by_a_launch_that_failed(station, monkeypatch):  # noqa: F811
    """It came all the same, or another launch of that slot brought it: cut off from the session, it would hear nobody."""
    stopped = []
    monkeypatch.setattr(station_mod, "_stop_listener", lambda home, session: stopped.append(home) or True)
    monkeypatch.setattr(station.slots, "alive", lambda entry: True)
    station_mod._nobody_came(station, "builder", "/a/home")
    monkeypatch.setattr(station.slots, "alive", lambda entry: False)
    assert stopped == []
    station_mod._nobody_came(station, "builder", "/a/home")
    assert stopped == ["/a/home"], "the control"
