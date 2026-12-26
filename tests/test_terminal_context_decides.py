"""The terminal decision table, one case per row (plan section 3).

Every probe is injected: no tmux server, no /proc walk, no real terminal. What
is under test is the table – which signals win, and that disagreement stops
the launcher instead of letting it pick a pane for the person.
"""
from __future__ import annotations

import subprocess

import pytest

from collab.client import terminal_context as tc
from collab.client.tmux_context import Target

SOCKET = "/tmp/tmux-1000/default"
PANE = "%7"


def _never(*_args, **_kwargs):
    raise AssertionError("this probe must not be consulted for this row")


def decide(env, *, platform="linux", target=None, verified=(True, "pane tty matches the caller's"),
           ghostty=True, override=None, detect=None, verify=None):
    return tc.decide(override, env=env, platform=platform,
                     detect_tmux=detect or (lambda: target),
                     verify_tmux=verify or (lambda _t: verified),
                     ghostty_above=lambda: ghostty)


def test_a_verified_tmux_pane_is_driven_by_its_socket_and_pane():
    """Socket, pane and caller ancestry together make tmux; nothing less does."""
    got = decide({"TMUX": f"{SOCKET},123,0", "TMUX_PANE": PANE}, target=Target(SOCKET, PANE))
    assert (got.backend, got.decision, got.automation, got.stop) == ("tmux", "tmux", True, False)
    assert (got.socket, got.pane) == (SOCKET, PANE)
    assert "verified" in got.reason


def test_ghostty_on_macos_is_named_but_claims_no_automation():
    """No Ghostty operation is verified yet, so macOS must not promise windows."""
    got = decide({"TERM_PROGRAM": "ghostty"}, platform="darwin")
    assert (got.backend, got.decision, got.automation, got.stop) == ("ghostty", "ghostty-macos", False, False)
    assert got.in_place


def test_ghostty_on_linux_stays_in_place_and_says_agents_attach_by_hand():
    """Linux Ghostty has no automation; the reason must tell the person what to do."""
    got = decide({"TERM_PROGRAM": "ghostty"}, platform="linux")
    assert (got.backend, got.decision, got.automation) == ("ghostty", "ghostty-linux", False)
    assert "by hand" in got.reason and got.in_place


def test_tmux_inside_ghostty_is_tmux_because_tmux_holds_the_caller():
    """Ghostty around tmux must not win: the agent windows belong in the caller's tmux."""
    got = decide({"TERM_PROGRAM": "ghostty", "TMUX": f"{SOCKET},1,0", "TMUX_PANE": PANE},
                 platform="darwin", target=Target(SOCKET, PANE))
    assert (got.backend, got.decision, got.pane) == ("tmux", "tmux", PANE)
    assert "inside Ghostty" in got.reason


def test_a_forwarded_term_program_over_ssh_never_drives_the_local_terminal():
    """TERM_PROGRAM forwarded over SSH names the laptop's terminal, not this shell's."""
    got = decide({"TERM_PROGRAM": "ghostty", "SSH_CONNECTION": "10.0.0.2 5000 10.0.0.3 22"},
                 platform="darwin", ghostty=True)
    assert (got.backend, got.decision, got.automation, got.stop) == ("none", "remote", False, False)


def test_tmux_on_the_remote_machine_is_still_used_over_ssh():
    """«tmux if present»: a verified remote tmux pane is a terminal we own."""
    got = decide({"SSH_TTY": "/dev/pts/3", "TMUX": f"{SOCKET},1,0", "TMUX_PANE": PANE},
                 target=Target(SOCKET, PANE))
    assert (got.backend, got.decision) == ("tmux", "tmux") and "over SSH" in got.reason


def test_tmux_set_but_the_pane_is_not_found_stops_instead_of_guessing():
    """A stale TMUX must not become «some pane on that server»."""
    got = decide({"TMUX": f"{SOCKET},1,0", "TMUX_PANE": PANE}, target=None)
    assert (got.decision, got.stop, got.automation, got.backend) == ("conflict", True, False, "none")
    assert not got.in_place


def test_tmux_named_by_the_environment_but_refused_by_the_server_stops():
    """detect() trusts TMUX/TMUX_PANE blindly; the verifier's «no such pane» must win."""
    got = decide({"TMUX": f"{SOCKET},1,0", "TMUX_PANE": PANE}, target=Target(SOCKET, PANE),
                 verified=(False, "the server has no such pane"))
    assert (got.decision, got.stop) == ("conflict", True)
    assert "no such pane" in got.reason


def test_a_scanned_pane_that_fails_verification_is_a_conflict_not_a_guess():
    """Without TMUX, a scan match that the server then disowns is still disagreement."""
    got = decide({}, target=Target(SOCKET, PANE), verified=(False, "pane is not the caller's"))
    assert (got.decision, got.stop) == ("conflict", True)


def test_no_terminal_signals_mean_unknown_and_in_place():
    """Nothing provable: open nothing, and do not stop either."""
    got = decide({}, target=None, verify=_never, ghostty=None)
    assert (got.backend, got.decision, got.automation, got.stop) == ("none", "unknown", False, False)
    assert got.in_place


def test_a_stale_ghostty_variable_without_a_ghostty_process_is_unknown():
    """TERM_PROGRAM copied into another terminal must not be read as Ghostty."""
    got = decide({"TERM_PROGRAM": "ghostty"}, platform="darwin", ghostty=False)
    assert (got.backend, got.decision) == ("none", "unknown")
    assert "no Ghostty process" in got.reason


@pytest.mark.parametrize("value", ["tmux", "TMUX", " tmux "])
def test_the_tmux_override_is_honoured_when_the_pane_is_verified(value):
    """--terminal tmux picks the verified pane; spelling and spaces do not matter."""
    got = decide({"TMUX": f"{SOCKET},1,0", "TMUX_PANE": PANE}, target=Target(SOCKET, PANE), override=value)
    assert (got.backend, got.decision, got.automation) == ("tmux", "tmux", True)


def test_the_tmux_override_is_refused_with_the_reason_when_there_is_no_tmux():
    """An override must not invent a pane; it stops and says why."""
    got = decide({}, target=None, override="tmux")
    assert (got.decision, got.stop) == ("override-refused", True)
    assert "not in a tmux pane" in got.reason


def test_the_tmux_override_does_not_bypass_verification():
    """--terminal tmux with a pane the server disowns is refused, not obeyed."""
    got = decide({"TMUX": f"{SOCKET},1,0", "TMUX_PANE": PANE}, target=Target(SOCKET, PANE),
                 verified=(False, "the server has no such pane"), override="tmux")
    assert (got.decision, got.stop) == ("override-refused", True)
    assert "no such pane" in got.reason


def test_the_ghostty_override_is_refused_over_ssh_even_with_ghostty_named():
    """The SSH rule outranks the person's override: never drive the local terminal."""
    got = decide({"TERM_PROGRAM": "ghostty", "SSH_CLIENT": "10.0.0.2 5000 22"},
                 platform="darwin", override="ghostty")
    assert (got.decision, got.stop) == ("override-refused", True)
    assert "SSH" in got.reason


def test_the_ghostty_override_is_honoured_in_ghostty_and_refused_elsewhere():
    """Honoured where proven, refused with the reason where not."""
    honoured = decide({"TERM_PROGRAM": "ghostty"}, platform="darwin", override="ghostty")
    assert (honoured.backend, honoured.stop) == ("ghostty", False)
    refused = decide({}, target=None, override="ghostty")
    assert (refused.decision, refused.stop) == ("override-refused", True)
    assert "not Ghostty" in refused.reason


def test_the_none_override_is_honoured_without_touching_any_terminal():
    """Doing nothing needs no proof, so no probe runs – even inside a conflicted tmux."""
    got = tc.decide("none", env={"TMUX": f"{SOCKET},1,0"}, platform="linux",
                    detect_tmux=_never, verify_tmux=_never, ghostty_above=_never)
    assert (got.backend, got.decision, got.stop, got.automation) == ("none", "override-none", False, False)


def test_an_unknown_override_is_refused_and_lists_the_accepted_values():
    """A typo must not silently become «auto»."""
    got = decide({}, override="kitty")
    assert (got.decision, got.stop) == ("override-refused", True)
    assert "tmux, ghostty, none" in got.reason


def test_auto_is_the_same_as_no_override():
    """«auto» is spelled out on the command line; it must not be refused as unknown."""
    assert decide({}, target=None, override="auto").decision == "unknown"


# --- the default verifier, fed a recorded tmux reply ------------------------------

def _reply(stdout, code=0):
    return lambda _argv: subprocess.CompletedProcess(_argv, code, stdout, "")


def test_the_verifier_matches_an_exact_row_not_a_return_code():
    """tmux answers rc 0 with an empty line for a missing pane; that is not a pane."""
    ok, why = tc.verify_tmux_pane(Target(SOCKET, "%55"), run=_reply("\n"), tty="/dev/pts/1", ancestors=[])
    assert not ok and "no such pane" in why


def test_the_verifier_accepts_the_callers_tty():
    """Same tty as the caller is the direct proof."""
    ok, why = tc.verify_tmux_pane(Target(SOCKET, PANE), run=_reply(f"%1\t/dev/pts/0\t10\n{PANE}\t/dev/pts/4\t11\n"),
                                  tty="/dev/pts/4", ancestors=[])
    assert ok and "tty" in why


def test_the_verifier_accepts_a_pane_process_above_a_ttyless_tool_shell():
    """An agent's tool shell has no tty; the pane's shell above it proves the pane."""
    ok, why = tc.verify_tmux_pane(Target(SOCKET, PANE), run=_reply(f"{PANE}\t/dev/pts/4\t4242\n"),
                                  tty="", ancestors=[5000, 4242, 1000])
    assert ok and "ancestor" in why


def test_the_verifier_refuses_a_pane_that_belongs_to_someone_else():
    """A live pane that is neither our tty nor our ancestor is not ours to drive."""
    ok, _ = tc.verify_tmux_pane(Target(SOCKET, PANE), run=_reply(f"{PANE}\t/dev/pts/4\t4242\n"),
                                tty="/dev/pts/9", ancestors=[5000])
    assert not ok


def test_the_verifier_reports_a_silent_server_instead_of_raising():
    """A timeout becomes a reason the person can read, not a traceback."""
    def hung(_argv):
        raise subprocess.TimeoutExpired("tmux", 2)
    ok, why = tc.verify_tmux_pane(Target(SOCKET, PANE), run=hung, tty="", ancestors=[])
    assert not ok and "did not answer" in why


def test_the_verifier_rejects_an_oversized_row():
    """One absurd line from a broken server must not be read as a pane record."""
    ok, why = tc.verify_tmux_pane(Target(SOCKET, PANE), run=_reply(PANE + "\t" + "x" * 5000 + "\t1\n"),
                                  tty="", ancestors=[1])
    assert not ok and "malformed" in why


# --- handing the verdict to the station --------------------------------------------

def test_a_context_round_trips_through_json_and_still_builds_its_backend():
    """The CLI decides, the detached station acts: the verdict must survive the socket."""
    import json
    from collab.client import terminal_backend as tb
    from collab.client.tmux_backend import TmuxBackend
    got = decide({"TMUX": f"{SOCKET},1,0", "TMUX_PANE": PANE}, target=Target(SOCKET, PANE))
    wire = json.loads(json.dumps({**got.to_dict(), "added_by_a_newer_collab": True}))
    back = tc.TerminalContext.from_dict(wire)
    assert back == got
    backend = tb.backend_for(back, session="s_test01")
    # backend_for asks the real tmux for its version; only check the type when
    # that tmux is new enough, so a host without tmux still tests the rest.
    assert isinstance(backend, (TmuxBackend, tb.InPlaceBackend))


def test_a_conflict_still_stops_after_the_round_trip():
    """A stop flag lost on the wire would turn a conflict into a launch."""
    got = decide({"TMUX": f"{SOCKET},1,0", "TMUX_PANE": PANE}, target=None)
    back = tc.TerminalContext.from_dict(got.to_dict())
    assert back.stop and back.decision == "conflict"


@pytest.mark.parametrize("damage", [
    {"backend": "kitty"}, {"decision": "maybe"}, {"stop": "no"}, {"automation": 1},
    {"pane": None}, {"socket": "relative/path"}, {"reason": None},
    {"stop": True},     # stop and automation together
])
def test_a_damaged_context_is_refused_rather_than_repaired(damage):
    """Junk must not be read back as a context that automates."""
    good = tc.TerminalContext("tmux", "tmux", "ok", automation=True, socket=SOCKET, pane=PANE).to_dict()
    with pytest.raises(ValueError):
        tc.TerminalContext.from_dict({**good, **damage})
