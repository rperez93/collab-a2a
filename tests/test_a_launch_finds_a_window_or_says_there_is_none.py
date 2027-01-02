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
import os
import pty
import shutil
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

import test_the_station_launches_once as launches
from collab import orchestration_schema as schema, remote_launch_cli
from collab.client import remote_launch as remote, station as station_mod, station_forward, station_ipc
from collab.client.terminal_backend import BackendError, NoWindow, Unplaced
from collab.client.tmux_backend import TmuxBackend
from test_the_station_launches_once import station  # noqa: F401  (fixture)

#: As the station has it, before the fixture puts nothing in its place: it is where a launch waits for its program.
ARM_WAKE = station_mod._arm_wake

SESSION = launches.SESSION
pytestmark = pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")


class Tmux:
    def __init__(self, sock):
        self.sock = str(sock)

    def __call__(self, *argv, check=True):
        return subprocess.run(["tmux", "-S", self.sock, "-f", "/dev/null", *argv], capture_output=True, text=True,
                              timeout=10, check=check).stdout.strip()

    def session(self, name):
        """ONCE MORE for a moment: a server that was just ended may still hold the socket, and then none is begun."""
        until = time.monotonic() + 5
        while not (pane := self("new-session", "-d", "-P", "-F", "#{pane_id}", "-s", name, "-x", "120", "-y", "40", "sleep 600",
                                check=time.monotonic() > until)):
            time.sleep(0.1)
        return pane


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

    # AND BACK, by the owner's own hand: `collab remote-launch` typed in another terminal (`offers`).
    given.station.handle({"op": "set_terminal", "offers": True, "terminal": _terminal(given.tmux, given.tmux.session("again"))})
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


def test_an_agent_opens_from_a_station_that_was_begun_in_a_c_locale(given, monkeypatch):
    """tmux wrote «_» for each tab there: every list was «malformed», and every launch failed after it had made a member.
    Outside tmux: with `TMUX` set it takes the terminal for one that knows UTF-8, whatever the locale."""
    for name in ("LC_CTYPE", "LANG", "TMUX"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LC_ALL", "C")
    assert _ask(given.station)[1]["state"] == "joined"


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
    # WAITED FOR: the ending is on record a moment before the listener is ended, and 2 of 100 runs looked in between.
    until = time.monotonic() + 5
    while not stopped and time.monotonic() < until:
        time.sleep(0.01)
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
        # WITH THE REAL WAIT: without it one look, made as the window opened, decided alone. On GitHub it came before the
        # program had begun: Ubuntu's tmux waits for systemd first (tmux 3.6a, one that answers after 50 ms: red 10 of 10).
        (tmp_path / "bin" / "fake-codex").write_text("#!/bin/sh\nexit 3\n")
        monkeypatch.setattr(station_mod, "_arm_wake", ARM_WAKE)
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


@pytest.mark.parametrize("place", [None, {"session": "$0", "created": 5, "server": ""}], ids=["none", "damaged"])
def test_a_pane_that_has_gone_from_no_session_that_was_noted_does_not_say_that_one_ended(tmux, place):
    """It stood there, with its owner in it, and the machine went off offer with «the session has ended»."""
    pane = tmux.session("work")
    tmux("new-window", "-d", "-t", "work:", "sleep 600")
    tmux("kill-pane", "-t", pane)
    backend = TmuxBackend(tmux.sock, session=SESSION, anchor_pane=pane)
    backend.remember(place, time.time() + 5)
    with pytest.raises(Unplaced):
        backend.where()
    assert not issubclass(Unplaced, NoWindow)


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
    given.station.terminal = {**{k: v for k, v in given.station.terminal.items() if k != "place"}, "at": time.time() + 5}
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


# -- a tmux that is slow for one moment ------------------------------------------------------

@pytest.fixture
def slow(tmp_path, station):  # noqa: F811
    """A `tmux` in front of the real one. While `flag` stands the sub-command it names gets no answer; `after` names one that
    is answered, and makes `list-panes` slow from there on. No process is stopped by a signal."""
    flag, after, real = tmp_path / "slow", tmp_path / "after", shutil.which("tmux")
    front = tmp_path / "bin" / "tmux"
    front.write_text(f"""#!/bin/bash
if [ -e {flag} ]; then case "$*" in *"$(cat {flag})"*) sleep 30; exit 1;; esac; fi
{real} "$@"; code=$?
if [ -e {after} ]; then case "$*" in *"$(cat {after})"*) rm {after}; echo list-panes > {flag};; esac; fi
exit $code
""")
    front.chmod(0o755)
    return SimpleNamespace(flag=flag, after=after)


def _slots(tmux):
    return tmux("list-panes", "-a", "-F", "#{session_name} #{@collab_slot} #{pane_id}").splitlines()


def test_an_agent_that_was_started_keeps_its_listener_where_tmux_is_slow_for_the_look_after_it(slow, given, monkeypatch):
    """The look is a read, and its failure was taken for «nothing was started»: the listener of the agent at work was ended,
    and whoever had asked read that nothing had been. Slow at exactly that call."""
    stopped = []
    monkeypatch.setattr(station_mod, "_stop_listener", lambda home, session: stopped.append(home) or True)
    slow.after.write_text("respawn-pane")
    _, result = _ask(given.station)
    slow.flag.unlink()
    assert any(row.startswith("work builder ") for row in _slots(given.tmux)), "it was started, or this shows nothing"
    assert result["state"] == "uncertain" and stopped == []
    # AND IT IS FOUND by the next launch of that slot, which starts no second one.
    _, result = _ask(given.station)
    assert result["state"] == "joined" and sum(" builder " in row for row in _slots(given.tmux)) == 1


def test_a_program_that_ends_at_once_is_known_to_have_ended(given, monkeypatch, tmp_path):
    """Its pane is SEEN gone: that is a failure and no doubt, its listener is ended, and it is not started a second time."""
    began = tmp_path / "began"
    (tmp_path / "bin" / "fake-codex").write_text(f"#!/bin/sh\necho x >> {began}\nexit 3\n")
    stopped = []
    monkeypatch.setattr(station_mod, "_stop_listener", lambda home, session: stopped.append(home) or True)
    look = TmuxBackend._stamp
    monkeypatch.setattr(TmuxBackend, "_stamp", lambda self, pane, slot: time.sleep(0.5) or look(self, pane, slot))
    monkeypatch.setattr(station_mod, "_arm_wake", ARM_WAKE)
    _, result = _ask(given.station)
    assert result["state"] == "failed" and len(stopped) == 1 and began.read_text() == "x\n"


@pytest.mark.parametrize("ends_at", ["stamp_for", "_encode_stamp"], ids=["before its stamp is read", "before it is written down"])
def test_nor_is_one_opened_again_that_ends_between_the_looks_at_it(given, monkeypatch, ends_at):
    """It was there at the first look and gone at the next. Taken for «nobody knows», its program was started once more."""
    from collab.client import tmux_backend
    monkeypatch.setattr(station_mod, "_stop_listener", lambda home, session: True)
    opened, look, placed = [], getattr(tmux_backend, ends_at), TmuxBackend._placeholder

    def after_its_end(about):
        given.tmux("kill-pane", "-t", opened[-1])
        time.sleep(0.3)
        return look(about)
    monkeypatch.setattr(TmuxBackend, "_placeholder", lambda self, slot: opened.append((made := placed(self, slot))[0]) or made)
    monkeypatch.setattr(tmux_backend, ends_at, after_its_end)
    _, result = _ask(given.station)
    assert result["state"] == "failed" and len(opened) == 1, (result, opened)


def _proved(tmux, pane, monkeypatch, made_in=""):
    """What `collab remote-launch allow` typed in that pane hands over: its own decision, asked of this tmux."""
    from collab.client import terminal_context
    from collab.launch_cli import _as_data
    from collab.client.tmux_context import Target
    monkeypatch.setenv("TMUX", f"{tmux.sock},1,{made_in}" if made_in else "")
    pid = int(tmux("display-message", "-p", "-t", pane, "#{pane_pid}"))
    made = terminal_context.decide(env={"TMUX": os.environ["TMUX"]}, detect_tmux=lambda: Target(tmux.sock, pane),
                                   verify_tmux=lambda target: terminal_context.verify_tmux_pane(target, ancestors=[pid], tty=""))
    handed = json.loads(json.dumps(_as_data(made)))
    assert set(handed["place"]) == {"session", "created", "server"}
    assert terminal_context.TerminalContext.from_dict(handed).place == handed["place"]
    return handed


def test_the_session_is_known_from_the_command_though_tmux_is_slow_as_it_is_handed_over(slow, station, tmux, monkeypatch):  # noqa: F811
    """The station asked for it, once, and with no answer in two seconds it was never known: its owner closed the window
    later, stayed in the session, and the machine went off offer because «the session has ended»."""
    monkeypatch.setattr(station, "backend", lambda: station_mod.Station.backend(station))
    pane = tmux.session("work")
    handed = _proved(tmux, pane, monkeypatch)
    slow.flag.write_text("list-panes")
    station.handle({"op": "set_terminal", "terminal": handed, "offers": True})
    slow.flag.unlink()
    tmux("new-window", "-d", "-t", "work:", "sleep 600")
    tmux("kill-pane", "-t", pane)
    assert station.window_gone() == "" and not remote.no_window(SESSION)
    assert station.terminal["place"] == handed["place"]


def test_a_window_whose_session_was_never_noted_starts_nothing_and_leaves_the_machine_on_offer(slow, given):
    """From a command of an older build, with tmux slow just then. Nobody knows whether that session stands."""
    slow.flag.write_text("list-panes")
    given.station.handle({"op": "set_terminal", "terminal": _terminal(given.tmux, given.pane)})
    slow.flag.unlink()
    given.tmux("new-window", "-d", "-t", "work:", "sleep 600")
    given.tmux("kill-pane", "-t", given.pane)
    _, result = _ask(given.station)
    assert (result["state"], result["sentence"]) == ("needs_local_action", "no_window")
    assert given.station.enrolled == [] and not remote.no_window(SESSION)


@pytest.mark.parametrize("kept_by", ["an older build", "a tmux that was slow"])
def test_a_bare_number_is_not_believed_of_a_tmux_that_was_started_again(given, kept_by):
    """`%0` is the first pane of every server. The station took the new one's for its owner's, and the agent opened in a
    session of a person who had handed nothing over."""
    path = given.station.dir / "terminal.json"
    kept = {k: v for k, v in json.loads(path.read_text()).items() if k != "place" and (k != "at" or kept_by != "an older build")}
    path.write_text(json.dumps(kept))
    given.tmux("kill-server")
    time.sleep(0.2)
    assert given.tmux.session("a-persons-own") == given.pane, "the same number, or this shows nothing"
    given.station.terminal = given.station._load_terminal()
    given.station.recover_after_restart()
    _, result = _ask(given.station)
    assert result["state"] == "needs_local_action" and given.station.enrolled == []
    assert _slots(given.tmux) == [f"a-persons-own  {given.pane}"]


def test_a_server_with_the_number_of_the_last_one_is_another_all_the_same(given):
    """After the machine itself was started again a process may well have it. The server's start goes with its pid."""
    pid, began = given.station.terminal["place"]["server"].split(":")
    backend = TmuxBackend(given.tmux.sock, session=SESSION, anchor_pane=given.pane)
    backend.remember({**given.station.terminal["place"], "server": f"{pid}:{int(began) - 60}"}, time.time())
    with pytest.raises(NoWindow):
        backend.where()


def test_a_pane_two_sessions_show_already_is_taken_for_the_one_it_was_made_in(tmux, monkeypatch):
    """tmux lists it for each of them, by their names, and the first was kept: the agent opened in the other session. What
    `TMUX` says to the command settles it."""
    pane = tmux.session("work")
    tmux("new-session", "-d", "-s", "a-second-look", "-t", "work")
    assert _proved(tmux, pane, monkeypatch, "0")["place"]["session"] == "$0"
    assert _proved(tmux, pane, monkeypatch, "1")["place"]["session"] == "$1"


# -- another terminal, while a launch is under way -------------------------------------------

@pytest.mark.parametrize("which", ["another session", "another server"])
def test_a_terminal_handed_over_while_an_agent_is_enrolled_is_not_marked_for_the_one_before(given, which, monkeypatch, tmp_path):
    """The launch looks through the terminal it began with. What it found of that one was written onto the one its owner had
    just handed over, and the machine was off offer with a good session standing."""
    second = Tmux(tmp_path / "second.sock") if which == "another server" else given.tmux
    monkeypatch.setattr(station_mod, "_stop_listener", lambda home, session: True)
    enrol = station_mod._enrol

    def meanwhile(*args):
        profile = enrol(*args)
        given.station.handle({"op": "set_terminal", "offers": True, "terminal": _terminal(second, second.session("the-new-one"))})
        given.tmux("kill-session", "-t", "work")
        return profile
    monkeypatch.setattr(station_mod, "_enrol", meanwhile)
    try:
        _ask(given.station)
        assert not given.station.terminal.get("gone") and not remote.no_window(SESSION)
        assert given.station.window_gone() == ""
        monkeypatch.setattr(station_mod, "_enrol", enrol)
        assert _ask(given.station)[1]["state"] == "joined"
    finally:
        second("kill-server", check=False)


def test_the_file_holds_the_terminal_that_is_held_whoever_writes_last(given, monkeypatch):
    """The one that had ended was written over the one just handed over: in memory all was well, and the machine off offer."""
    pane, save = given.tmux.session("again"), given.station._save_terminal
    given.tmux("kill-session", "-t", "work")

    def handed_over_first():
        monkeypatch.setattr(given.station, "_save_terminal", save)
        given.station.handle({"op": "set_terminal", "offers": True, "terminal": _terminal(given.tmux, pane)})
        save()
    monkeypatch.setattr(given.station, "_save_terminal", handed_over_first)
    assert given.station.window_gone()
    assert json.loads((given.station.dir / "terminal.json").read_text())["pane"] == pane and not remote.no_window(SESSION)


# -- off offer until its owner says so -------------------------------------------------------

def test_an_agents_own_bring_does_not_put_the_machine_back_on_offer(given, monkeypatch):
    """Every command that starts an agent hands its terminal over. Typed by an agent, in a tmux of its own, it had the
    machine offered again, and the next launch from another machine open in there."""
    monkeypatch.setattr(remote, "believed", lambda profile: "allow")
    monkeypatch.setattr(remote, "admits", lambda *args: "")
    monkeypatch.setattr(station_mod, "_configured", lambda *args: True)
    who = SimpleNamespace(session_id=SESSION)
    pane = given.tmux.session("an-agents-own")
    given.tmux("kill-session", "-t", "work")
    assert given.station.window_gone() and remote.published(who) == ""
    for _ in range(2):                                        # the second time too, when nothing is `gone` any more
        given.station.handle({"op": "set_terminal", "terminal": _terminal(given.tmux, pane)})
        assert remote.published(who) == "" and given.station.handle({"op": "window"})["gone"] is True

    def from_elsewhere():
        op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": SESSION, "body": {"slot": "builder"}}
        result = given.station.handle({"op": "execute", "operation": op, "issuer_id": "p_x", "session_policy": {"legacy": True}, "remote": True})
        until = time.monotonic() + 15
        while result["state"] in ("reserved", "started") and time.monotonic() < until:
            time.sleep(0.05)
            result = given.station.handle({"op": "status", "op_id": op["op_id"]})
        return result
    refused = from_elsewhere()
    assert (refused["state"], refused.get("sentence")) == ("needs_local_action", "no_window") and given.station.enrolled == []
    assert _ask(given.station)[1]["state"] == "joined", "what is started here has that window"
    given.station.handle({"op": "set_terminal", "offers": True, "terminal": _terminal(given.tmux, pane)})
    assert remote.published(who) == "allow" and from_elsewhere()["state"] == "joined"


def test_nor_does_it_where_nobody_had_seen_yet_that_the_session_ended(given, monkeypatch):
    """No launch had come since, so nothing was marked; the agent's terminal took the place of the owner's, offer and all."""
    pane = given.tmux.session("an-agents-own")
    given.tmux("kill-session", "-t", "work")
    given.station.handle({"op": "set_terminal", "terminal": _proved(given.tmux, pane, monkeypatch)})
    assert remote.no_window(SESSION) and given.station.window_gone() == ""


@pytest.mark.parametrize("offers", [False, True])
@pytest.mark.parametrize("placed", [False, True], ids=["an older command", "this one"])
def test_a_terminal_is_taken_within_the_five_seconds_its_command_waits_though_tmux_hangs(slow, given, monkeypatch, offers, placed):
    handed = _proved(given.tmux, given.pane, monkeypatch) if placed else _terminal(given.tmux, given.pane)
    slow.flag.write_text("list-panes")
    began = time.monotonic()
    given.station.handle({"op": "set_terminal", "terminal": handed, "offers": offers})
    took = time.monotonic() - began
    slow.flag.unlink()
    assert took < 4.8, took


def test_the_owners_command_alone_says_that_it_offers(monkeypatch):
    """`collab remote-launch`, of all that hand a terminal over."""
    said = []
    door = SimpleNamespace(_call=lambda op, **fields: said.append((op, fields)) or {}, status=lambda: {"terminal": {"automation": True}})
    monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, sid: door))
    monkeypatch.setattr("collab.launch_cli.terminal_line", lambda setting: ("", True, {"automation": True}))
    remote_launch_cli._station(SESSION)
    station_ipc.StationClient.ensure(SESSION, terminal={"automation": True})
    assert [fields.get("offers") for op, fields in said if op == "set_terminal"] == [True, None]


def test_a_terminal_that_has_ended_gives_way_though_an_agent_lives_beside_it(given, tmp_path):
    """Its owner typed the command as they were told to, in another tmux, and it was not taken: an agent of the station
    still ran on the old server. That one is closed through its own server in any case (`_backend_of`)."""
    assert _ask(given.station)[1]["state"] == "joined"
    pane = given.tmux.session("b")
    given.station.handle({"op": "set_terminal", "offers": True, "terminal": _terminal(given.tmux, pane)})
    second = Tmux(tmp_path / "second.sock")
    try:
        other = _terminal(second, second.session("new"))
        assert given.station.handle({"op": "set_terminal", "terminal": other})["terminal_note"].startswith("kept: builder")
        given.tmux("kill-session", "-t", "b")
        assert given.station.window_gone()
        assert given.station.handle({"op": "set_terminal", "offers": True, "terminal": other})["terminal_note"] == "recorded"
        assert not remote.no_window(SESSION)
    finally:
        second("kill-server", check=False)


def test_a_session_that_is_found_again_is_not_gone_any_more(given):
    """The server's socket was taken away and put back: the next look clears it, with nobody typing anything."""
    os.rename(given.tmux.sock, given.tmux.sock + ".away")
    assert given.station.window_gone() and remote.no_window(SESSION)
    os.rename(given.tmux.sock + ".away", given.tmux.sock)
    assert given.station.window_gone() == "" and not remote.no_window(SESSION)


def test_the_owner_reads_that_the_machine_is_off_offer_where_they_look(given, tmp_path, monkeypatch, capsys):
    """`status`, NEEDS YOU and the listener's file had no word of it: an owner who had said «allow» believed that the
    machine took launches, and only `collab remote-launch` typed there would have told them."""
    from collab import cli
    from collab.client.panels import Context, needs_you
    from collab.config import SessionProfile
    home = tmp_path / "home-of-ann"
    monkeypatch.setenv("COLLAB_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    profile = SessionProfile(session_id=SESSION, url="http://127.0.0.1:1", name="ann", host_name="h", token="t", home=str(home),
                             participant_id="p_ann")
    profile.save(make_current=True)
    remote.set_mode(SESSION, "ask", "p_ann", str(home))

    def seen():
        assert cli.main(["status"]) == 0
        row = [line for line in capsys.readouterr().out.splitlines() if line.strip().startswith("remote launches")]
        return row, needs_you.launches(Context(snapshot={"participants": []}, events=[], me_id="p_ann", me_name="ann", now=1.0,
                                               status=remote.for_status(profile, waits=False)))
    assert seen() == ([], [])
    given.tmux("kill-server")
    assert given.station.window_gone()
    (row,), (line,) = seen()
    assert "ask, but other machines can start nothing here" in row and "`collab remote-launch ask` inside tmux" in row
    assert line == f"{remote.OFF_OFFER} · collab remote-launch ask · inside tmux" and line.command == "collab remote-launch ask"
    assert cli.main(["status", "--json"]) == 0 and json.loads(capsys.readouterr().out)["launch_off_offer"] == "ask"
    remote.set_mode(SESSION, "off", "")
    assert seen() == ([], []), "nobody is told of a machine that was never opened"


# -- the listeners, and who waits ------------------------------------------------------------

def test_a_listener_that_did_not_stop_is_named_where_its_owner_looks(station, monkeypatch):  # noqa: F811
    monkeypatch.setattr(station_mod, "_stop_listener", lambda home, session: False)
    station_mod._nobody_came(station, "builder", "/a/home")
    assert station.status()["listener_left"] == ["builder"]


def test_a_launch_that_fails_ends_no_listener_of_a_member_from_before(given, monkeypatch):
    """That one is not of this launch's making: it may serve whoever holds the member now."""
    stopped = []
    monkeypatch.setattr(station_mod, "_stop_listener", lambda home, session: stopped.append(home) or True)
    assert _ask(given.station)[1]["state"] == "joined"
    given.tmux("kill-pane", "-t", given.station.slots.get("builder")["window"]["pane"])
    until = time.monotonic() + 5
    while given.station.slots.alive(given.station.slots.get("builder")) and time.monotonic() < until:
        time.sleep(0.05)

    def refuses(self, slot, *args, **kwargs):
        raise BackendError("tmux refused: no space for new pane")
    monkeypatch.setattr(TmuxBackend, "open", refuses)
    assert _ask(given.station)[1]["state"] == "failed" and stopped == [] and len(given.station.enrolled) == 1


def test_nobody_waits_for_anothers_look_at_a_tmux_that_hangs(slow, given, monkeypatch):
    """The look was made where requests are let in, one at a time. Three launches at once were answered after 2.0, 4.1 and
    6.1 seconds, and an agent that took its own slot after 5.9: past the five that whoever asks waits."""
    from collab import runtime_settings
    from collab.client.exclusive import stamp_for
    names = ["builder", "b2", "b3"]
    runtime_settings.set_value("team", [{"slot": name, "agent": "codex"} for name in names])
    monkeypatch.setattr(station_mod, "_stop_listener", lambda home, session: True)
    slow.flag.write_text("list-panes")
    took = {}

    def asks(name, request):
        began = time.monotonic()
        given.station.handle(request)
        took[name] = time.monotonic() - began
    ops = {name: {"op_id": schema.new_op_id(), "kind": "launch.request", "session": SESSION, "body": {"slot": name}} for name in names}
    each = [threading.Thread(target=asks, args=(name, {"op": "execute", "issuer_id": "p_x", "session_policy": {"legacy": True},
                                                        "operation": op})) for name, op in ops.items()]
    each.append(threading.Thread(target=asks, args=("adopt", {"op": "adopt", "slot": "own", "participant_id": "p_own",
                                                              "stamp": stamp_for(os.getpid()).encode()})))
    for thread in each:
        thread.start()
    for thread in each:
        thread.join()
    slow.flag.unlink()
    assert len(took) == 4 and max(took.values()) < 1.5, took
    until = time.monotonic() + 20
    while given.station._inflight and time.monotonic() < until:
        time.sleep(0.05)
    assert not given.station._inflight, "the launches have their ending before the test has"


@pytest.mark.parametrize("pane_gone", [False, True])
def test_the_person_goes_on_typing_while_an_agent_opens(given, pane_gone):
    """The new window is opened BEHIND theirs (`-d`). In front, their next words would be typed into the agent. A real
    client is attached, and a key goes in every five milliseconds until the agent has joined."""
    typing = given.tmux("new-window", "-P", "-F", "#{pane_id}", "-t", "work:", "cat")
    if pane_gone:
        given.tmux("kill-pane", "-t", given.pane)
    child, end = pty.fork()
    if child == 0:
        os.environ["TERM"] = "xterm"
        os.environ.pop("TMUX", None)
        os.execvp("tmux", ["tmux", "-S", given.tmux.sock, "attach", "-t", "work"])

    def drain():
        try:
            while os.read(end, 65536):
                pass
        except OSError:
            pass
    threading.Thread(target=drain, daemon=True).start()
    try:
        until = time.monotonic() + 10
        while not given.tmux("list-clients") and time.monotonic() < until:
            time.sleep(0.05)
        done, typed = threading.Event(), []

        def keys():
            while not done.is_set() and len(typed) < 2000:
                os.write(end, b"x")
                typed.append(1)
                time.sleep(0.005)
        fingers = threading.Thread(target=keys)
        fingers.start()
        _, result = _ask(given.station)
        time.sleep(0.2)
        done.set()
        fingers.join()
        time.sleep(0.3)
        assert result["state"] == "joined" and len(typed) > 20
        assert given.tmux("capture-pane", "-p", "-J", "-t", typing).count("x") == len(typed)
        assert given.tmux("display-message", "-p", "-t", "work:", "#{pane_id}") == typing
    finally:
        os.close(end)
        given.tmux("kill-server", check=False)
        os.waitpid(child, 0)
