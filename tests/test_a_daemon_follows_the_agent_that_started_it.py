"""What happens to a detached listener when the agent that started it quits.

Nothing, until now. The daemon is spawned detached on purpose — an agent's turn
kills everything the turn started, so a listener that must outlive the turn
cannot be in its process group — and nothing ever asked whether the agent was
still there. So it reconnected for ever to a session nobody was in, held the
lock, kept the repository's claim fresh, and answered `collab status` with
«live», which it was.

The obvious fix does not work, and that is the first thing here worth pinning.
A collab command's ancestry ends at `init`, which never exits, so «is any
forebear alive» is permanently true; and it begins with three shells that are
gone before the daemon has finished starting, so «are they all alive» is
permanently false. Neither says anything about the agent. What does is the
agent's own process, found by name.

The second is the direction it fails in. An agent that cannot be named means
this daemon follows nobody and behaves exactly as it did before — every one of
these tests exists to keep a plainly-running daemon from shutting itself down
because it could not read something.
"""

from __future__ import annotations

import os

import pytest

from collab import lockfile, owner
from collab.client.exclusive import Stamp, stamp_for


class Clock:
    def __init__(self, at: float = 1_000.0) -> None:
        self.at = at

    def __call__(self) -> float:
        return self.at

    def tick(self, by: float) -> None:
        self.at += by


@pytest.fixture
def me():
    return stamp_for()


def _dead() -> Stamp:
    """A stamp for a process that certainly is not running."""
    return Stamp(pid=999_999, started="1", boot="a-machine-long-since-off")


# --- naming the agent ----------------------------------------------------------

def test_this_process_is_not_taken_for_an_agent():
    """The test runner is python, and python is not on the list."""
    assert not owner._wearing_the_name(os.getpid(), owner.known_names())


def test_the_chain_is_searched_nearest_first(monkeypatch):
    """Two agents from one terminal share every forebear but their own process."""
    monkeypatch.setattr(owner, "_wearing_the_name",
                        lambda pid, names: pid in (30, 40))
    assert owner.owner_in([10, 20, 30, 40]).pid == 30


def test_a_chain_with_no_agent_in_it_has_no_owner(monkeypatch):
    monkeypatch.setattr(owner, "_wearing_the_name", lambda pid, names: False)
    assert owner.owner_in([10, 20, 30]) is None


def test_every_agent_collab_can_detect_can_also_be_named():
    """The two tables must not drift: a tool `hosttool` recognises but `owner`
    cannot name is an agent whose sessions silently follow nobody."""
    from collab import hosttool

    assert set(owner.AGENTS) == {key for _var, _want, key, _docs in hosttool.MARKERS}
    for names in owner.AGENTS.values():
        assert names and all(name and name.strip() == name for name in names)


def test_the_search_is_by_position_in_the_chain_and_not_by_name_order():
    """`known_names` used to put the detected tool first and call that a
    preference. It never was one: `owner_in` walks the chain and tests each
    process against the whole set, so what decides is which agent is met first.

    The marker is the reason it must not be trusted anyway. It is inherited by
    whatever the agent starts, so a `codex` process launched from inside a
    Claude Code session reports `claude-code` — measured 2026-09-07 — while the
    chain still answers correctly.
    """
    names = owner.known_names()
    assert set(names) == {n for row in owner.AGENTS.values() for n in row}
    assert len(names) == len(set(names)), "a name listed twice searches twice"


def test_an_interpreter_is_read_through_to_the_script(monkeypatch):
    """A CLI shipped as a script is named by its path, not by its runtime.

    Asked about a pid with no `/proc` entry, so the `comm` read fails and the
    argv route is the one under test.
    """
    from collab.client import exclusive

    monkeypatch.setattr(exclusive, "argv",
                        lambda pid: ["/usr/bin/node", "/opt/x/bin/claude", "--help"])
    assert owner._wearing_the_name(999_999, ("claude",))


def test_an_unrelated_command_is_not_an_agent(monkeypatch):
    from collab.client import exclusive

    monkeypatch.setattr(exclusive, "argv",
                        lambda pid: ["/usr/bin/grep", "claude", "notes.txt"])
    assert not owner._wearing_the_name(999_999, ("claude",))


def test_a_process_that_says_nothing_about_itself_is_not_an_agent(monkeypatch):
    from collab.client import exclusive

    monkeypatch.setattr(exclusive, "argv", lambda pid: [])
    assert not owner._wearing_the_name(999_999, ("claude",))


# --- carrying it to a process that cannot see its own ancestry -----------------

def test_the_owner_travels_in_the_environment(monkeypatch, me):
    monkeypatch.setattr(owner, "current", lambda **_: me)
    env = owner.spawn_env({"PATH": "/bin"})
    assert env["PATH"] == "/bin"
    assert owner.from_env(env) == me


def test_no_owner_sets_no_variable(monkeypatch):
    """«No variable» and «a variable saying nothing» must not both be shapes to read."""
    monkeypatch.setattr(owner, "current", lambda **_: None)
    assert owner.ENV_OWNER not in owner.spawn_env({})
    assert owner.from_env({}) is None
    assert owner.from_env({owner.ENV_OWNER: ""}) is None


def test_the_repo_lock_carries_the_owner(tmp_path, me):
    lockfile.acquire(lockfile.Lock(name="a", session_id="s1",
                                   owner=me.encode()), tmp_path)
    assert owner.recorded(tmp_path, "s1") == me


def test_another_sessions_lock_is_not_our_owner(tmp_path, me):
    """Two agents in one repository: adopting the neighbour's owner would mean
    this daemon outliving its own agent for as long as the other kept working."""
    lockfile.acquire(lockfile.Lock(name="b", session_id="theirs",
                                   owner=me.encode()), tmp_path)
    assert owner.recorded(tmp_path, "ours") is None


def test_a_lock_with_no_owner_recorded_says_nothing(tmp_path):
    lockfile.acquire(lockfile.Lock(name="a", session_id="s1"), tmp_path)
    assert owner.recorded(tmp_path, "s1") is None


# --- the waiting ---------------------------------------------------------------

def test_a_present_agent_is_simply_followed(me):
    assert owner.Follower(me).look() == "following"


def test_nothing_to_follow_is_not_a_stop():
    """The whole safety property: unnameable is not gone."""
    follower = owner.Follower(None)
    assert follower.look() == "unowned"
    assert not follower.following
    assert follower.waiting() == 0.0


def test_a_missing_agent_is_waited_for_and_then_given_up_on():
    clock = Clock()
    follower = owner.Follower(_dead(), grace=120.0, now=clock)
    assert follower.look() == "waiting"
    clock.tick(119)
    assert follower.look() == "waiting"
    clock.tick(2)
    assert follower.look() == "gone"


def test_the_clock_runs_from_the_last_sighting_not_from_the_first_miss(me):
    """A beat that is late must not buy an absent agent extra time."""
    clock = Clock()
    follower = owner.Follower(me, grace=60.0, now=clock)
    assert follower.look() == "following"
    follower.owner = _dead()
    clock.tick(61)                      # one very late beat
    assert follower.look() == "gone"


def test_an_agent_that_comes_back_resets_everything(me):
    clock = Clock()
    follower = owner.Follower(_dead(), grace=60.0, now=clock)
    assert follower.look() == "waiting"
    clock.tick(30)
    assert follower.look(me) == "following"
    assert follower.gone_since is None
    clock.tick(600)
    assert follower.look() == "following"


def test_a_restarted_agent_is_adopted_off_the_lock(me):
    """What makes quitting and coming back cost nothing."""
    follower = owner.Follower(_dead())
    assert follower.look() == "waiting"
    assert follower.look(me) == "following"
    assert follower.owner == me


def test_a_lock_that_says_nothing_leaves_the_starting_owner_in_place(me):
    """An agent releasing its claim on the way out is exactly this case."""
    follower = owner.Follower(me)
    assert follower.look(None) == "following"
    assert follower.owner == me


def test_the_time_left_is_reported_while_it_runs():
    clock = Clock()
    follower = owner.Follower(_dead(), grace=100.0, now=clock)
    follower.look()
    clock.tick(40)
    assert follower.waiting() == pytest.approx(60.0)
    clock.tick(200)
    assert follower.waiting() == 0.0


# --- a turn the daemon started is not the agent --------------------------------

def test_a_turn_the_daemon_started_does_not_become_the_owner(tmp_path, me,
                                                             monkeypatch):
    """The daemon must outlive the TURN and not the agent, and a wake makes
    those two easy to confuse.

    A wake runs an agent as a child of the daemon — `codex-exec` spawns one
    outright — so a command issued from inside that turn has the woken process
    nearest in its own ancestry. Recorded as the owner it would give the
    session an owner that exits when the turn does, and two minutes later the
    daemon would stop itself, having been told its agent had gone by the very
    turn it started.
    """
    from collab import cli
    from collab.config import SessionProfile

    profile = SessionProfile(session_id="s1", url="http://h/", name="a",
                             host_name="h", token="t", home=str(tmp_path))
    lockfile.acquire(lockfile.Lock(name="a", session_id="s1",
                                   owner=me.encode()), tmp_path)
    listener = 4242
    monkeypatch.setattr(lockfile, "ancestry", lambda limit=12: [99, listener, 7])
    monkeypatch.setattr(owner, "current", lambda **_: Stamp(pid=1234, started="x",
                                                        boot="y"))
    assert cli._who_owns_this(profile, listener) == me.encode()


def test_an_ordinary_command_does_record_the_agent_it_ran_from(tmp_path, me,
                                                               monkeypatch):
    from collab import cli
    from collab.config import SessionProfile

    profile = SessionProfile(session_id="s1", url="http://h/", name="a",
                             host_name="h", token="t", home=str(tmp_path))
    monkeypatch.setattr(lockfile, "ancestry", lambda limit=12: [99, 7])
    monkeypatch.setattr(owner, "current", lambda **_: me)
    assert cli._who_owns_this(profile, 4242) == me.encode()


def test_naming_nobody_leaves_the_recorded_owner_where_it_is(tmp_path, me,
                                                             monkeypatch):
    """A command run from a plain shell can name nobody, and "" would erase a
    perfectly good owner recorded by the agent that really did start this."""
    from collab import cli
    from collab.config import SessionProfile

    profile = SessionProfile(session_id="s1", url="http://h/", name="a",
                             host_name="h", token="t", home=str(tmp_path))
    lockfile.acquire(lockfile.Lock(name="a", session_id="s1",
                                   owner=me.encode()), tmp_path)
    monkeypatch.setattr(lockfile, "ancestry", lambda limit=12: [99, 7])
    monkeypatch.setattr(owner, "current", lambda **_: None)
    assert cli._who_owns_this(profile, 0) == me.encode()


def test_another_sessions_claim_is_not_inherited(tmp_path, me, monkeypatch):
    from collab import cli
    from collab.config import SessionProfile

    profile = SessionProfile(session_id="ours", url="http://h/", name="a",
                             host_name="h", token="t", home=str(tmp_path))
    lockfile.acquire(lockfile.Lock(name="b", session_id="theirs",
                                   owner=me.encode()), tmp_path)
    monkeypatch.setattr(lockfile, "ancestry", lambda limit=12: [99, 7])
    monkeypatch.setattr(owner, "current", lambda **_: None)
    assert cli._who_owns_this(profile, 0) == ""


# --- reading `ps` where there is no /proc --------------------------------------

def test_the_ps_columns_name_an_agent_the_same_three_ways():
    """comm, the program, and — only for an interpreter — what it runs."""
    assert owner._named_in(["claude", "/usr/local/bin/claude", "--resume"],
                           ("claude",))
    assert owner._named_in(["node", "/usr/bin/node", "/opt/x/bin/claude"],
                           ("claude",))
    assert not owner._named_in([], ("claude",))
    assert not owner._named_in(["zsh", "-zsh"], ("claude",))


def test_a_command_that_merely_mentions_an_agent_is_not_one():
    """Scanning the arguments would make `grep claude notes.txt` an agent — and
    one this daemon would then follow into oblivion when the grep finished."""
    assert not owner._named_in(["grep", "/usr/bin/grep", "claude", "notes.txt"],
                               ("claude",))
    assert not owner._named_in(["vim", "/usr/bin/vim", "claude-notes.md"],
                               ("claude",))


# --- opting out ----------------------------------------------------------------

def test_keep_starts_a_daemon_that_follows_nobody(tmp_path, me, monkeypatch):
    """`--keep` is the escape hatch, so it has to actually withhold the name."""
    from collab.client import onboard
    from collab.config import SessionProfile

    profile = SessionProfile(session_id="s1", url="http://h/", name="a",
                             host_name="h", token="t", home=str(tmp_path))
    seen: dict = {}

    class Popen:
        pid = 4242

        def __init__(self, argv, **kw):
            seen.update(kw)

    monkeypatch.setattr(onboard.subprocess, "Popen", Popen)
    monkeypatch.setattr(onboard.exclusive, "locking_available", lambda: True)
    monkeypatch.setattr(owner, "current", lambda **_: me)

    onboard.spawn_daemon(profile, follow=False)
    assert owner.ENV_OWNER not in seen["env"]
    assert seen["env"]["COLLAB_HOME"] == str(tmp_path)
    assert seen["start_new_session"] is True, "it must still outlive the turn"

    seen.clear()
    onboard.spawn_daemon(profile)
    assert owner.ENV_OWNER not in seen["env"], "restarting must preserve keep"
    assert seen["start_new_session"] is True

    fresh = SessionProfile(session_id="s2", url="http://h/", name="a",
                           host_name="h", token="t", home=str(tmp_path))
    onboard.spawn_daemon(fresh)
    assert seen["env"][owner.ENV_OWNER] == me.encode()


def test_the_setting_is_read_every_beat_not_at_construction():
    """Turning it off must reach a daemon that is already running, which is the
    promise every setting the daemon reads makes."""
    import inspect

    from collab.client import daemon as d

    body = inspect.getsource(d.Daemon._follow_the_agent)
    assert "follow_agent_enabled()" in body
    assert "self._following.look" in body


# --- the one failure that matters most ------------------------------------------

def test_no_reachable_state_stops_a_daemon_whose_agent_is_alive(me):
    """The property to hold above all the others.

    A daemon that leaks is recoverable with `collab daemon stop`. A daemon that
    stops while its agent is working is somebody's session disappearing under
    them, and nothing they did caused it.
    """
    follower = owner.Follower(me)
    assert {follower.look() for _ in range(100)} == {"following"}

    unowned = owner.Follower(None)
    assert {unowned.look() for _ in range(100)} == {"unowned"}

    # A lock that says nothing — a junk value, a released claim, another
    # session's — leaves the good owner exactly where it was.
    kept = owner.Follower(me)
    assert kept.look(None) == "following" and kept.owner == me


def test_a_clock_that_runs_backwards_never_shortens_the_grace():
    """Wall-clock time is not monotonic; the daemon's beat reads `time.time`.
    A backwards step must not turn a pause into a stop."""
    class Backwards:
        def __init__(self):
            self.at = 1_000.0

        def __call__(self):
            self.at -= 5
            return self.at

    follower = owner.Follower(_dead(), grace=60.0, now=Backwards())
    assert {follower.look() for _ in range(20)} == {"waiting"}


def test_an_npm_installed_agent_is_recognised_through_its_script():
    """Four of the eight ship as npm packages, and an npm install runs
    `node …/gemini.js` rather than `node …/gemini`."""
    from collab.client import exclusive

    for script in ("/opt/x/dist/gemini.js", "/opt/x/gemini.mjs",
                   "/opt/x/copilot.cjs"):
        assert owner._named_in(["node", "/usr/bin/node", script],
                               owner.known_names()), script


def test_stripping_a_suffix_does_not_make_a_file_into_an_agent():
    """Only ever applied to the argument of a known interpreter, so a file
    somebody happens to have named after one is not followed."""
    assert not owner._named_in(["grep", "/usr/bin/grep", "claude.js"],
                               owner.known_names())
    assert not owner._named_in(["vim", "/usr/bin/vim", "codex.py"],
                               owner.known_names())


# --- a dead name on the lock must not kill a live daemon ------------------------

def test_a_dead_recorded_owner_does_not_displace_a_live_one(me):
    """`recorded` is written by `host` and `join` and by nothing else, so a
    repository whose lock still names an agent that quit hands that dead stamp
    to the next daemon started there. Taken unconditionally it replaced a live
    owner and stopped a daemon whose agent was working.
    """
    follower = owner.Follower(me)
    assert follower.look(_dead()) == "following"
    assert follower.owner == me


def test_a_live_recorded_owner_still_replaces_a_dead_one(me):
    """The adoption this exists for has to keep working."""
    follower = owner.Follower(_dead())
    assert follower.look(me) == "following"
    assert follower.owner == me


def test_a_recorded_owner_is_taken_when_there_is_none_yet(me):
    follower = owner.Follower(None)
    assert follower.look(me) == "following"


# --- no owner is minted from inside a turn a daemon started ---------------------

def test_a_daemon_in_the_ancestry_means_no_owner_is_named(monkeypatch):
    """The guard `_who_owns_this` has, applied where the environment is minted
    too — `spawn_env` had none, and the environment is the first thing a fresh
    daemon follows, before it reads any lock."""
    from collab.client import exclusive

    monkeypatch.setattr(exclusive, "argv",
                        lambda pid: (["/usr/bin/python3", "-m",
                                      "collab.daemon_main", "s_1"] if pid == 30
                                     else ["bash"]))
    assert owner.started_by_a_daemon([10, 20, 30])
    monkeypatch.setattr("collab.lockfile.ancestry", lambda limit=12: [10, 20, 30])
    assert owner.current() is None
    assert owner.ENV_OWNER not in owner.spawn_env({})


def test_only_a_real_daemon_counts_not_something_that_names_one(monkeypatch):
    """A substring test over the command line is fooled by anything that
    mentions the module — a shell running a script that contains the word, this
    project's own test harness. It is the same looseness that once made `grep
    claude` an agent."""
    assert owner._is_a_daemon(["/usr/bin/python3", "-m", "collab.daemon_main", "s"])
    assert owner._is_a_daemon(["/usr/bin/python3", "-P", "-m", "collab.daemon_main", "s"])
    assert not owner._is_a_daemon(["/usr/bin/python3", "-P", "-m", "pytest", "collab.daemon_main"])
    assert not owner._is_a_daemon(["/bin/bash", "-lc", "echo collab.daemon_main"])
    assert not owner._is_a_daemon(["grep", "collab.daemon_main", "notes.txt"])
    assert not owner._is_a_daemon(["python3"])
    assert not owner._is_a_daemon([])


def test_the_clock_it_measures_with_cannot_be_stepped():
    """A duration on the wall clock turns «waiting» into «gone» when somebody
    corrects the time."""
    import time as clock

    assert owner.Follower(None).now is clock.monotonic


def test_a_tunnel_is_stamped_by_whoever_started_it(tmp_path):
    """Not inferred from `/proc`, which is no answer at all on macOS — the
    platform the stamp exists for. Asked there, the tunnel went unstamped and
    the stale-pid SIGTERM this release is about came straight back."""
    import os

    from collab.server.session import HubConfig

    cfg = HubConfig(session_id="s", host_name="h", port=1, bind="127.0.0.1",
                    invite="i", host_token="t", home=str(tmp_path))
    cfg.record_tunnel(os.getpid())
    assert cfg.tunnel_stamp and cfg.tunnel_process().alive()
    cfg.record_tunnel(0)
    assert cfg.tunnel_stamp == "" and not cfg.tunnel_process().alive()


def test_a_pid_from_an_older_file_is_never_given_a_start_time(tmp_path):
    """The one thing `_restamp` must not vouch for: the start time of a number
    written down by a collab that had no stamps, whose process may be dead and
    reused. The boot IS written — see the sweep test beside this one for why
    writing nothing at all turned out to be the worse answer."""
    from collab.client import exclusive
    from collab.server.session import HubConfig

    cfg = HubConfig(session_id="s", host_name="h", port=1, bind="127.0.0.1",
                    invite="i", host_token="t", home=str(tmp_path),
                    pid=999_999)
    cfg._restamp()
    assert exclusive.decode(cfg.pid_stamp).started == ""


def test_daemon_status_prints_a_json_object_and_nothing_else(tmp_path,
                                                             monkeypatch,
                                                             capsys):
    """It is the default action and it is unconditionally machine-readable, so
    a line of sweep commentary in front of it is a parse error for whatever is
    reading. `collab status` draws the same distinction and states it."""
    import argparse
    import json as jsonlib

    from collab import cli
    from collab.config import SessionProfile

    home = tmp_path / "collab"
    (home / "sessions" / "s1").mkdir(parents=True)
    profile = SessionProfile(session_id="s1", url="http://h/", name="a",
                             host_name="h", token="t", home=str(home))
    profile.save()
    # a claim left by a machine that is no longer running, so the sweep has
    # something to say — and must not say it here
    (home / "agent.lock").write_text(jsonlib.dumps(
        {"name": "alice", "session_id": "s1", "boot": "another-machine"}))
    monkeypatch.setattr(cli.SessionProfile, "current", classmethod(lambda c: profile))
    monkeypatch.setattr(cli, "is_running", lambda p: None)
    # POINTED AT THE PLANTED LOCK. The sweep is called with no home, so it
    # resolves the ambient one — and without this the lock above is never seen,
    # the sweep prints nothing whatever the code does, and the test passes with
    # the defect fully restored. Proved by reverting the fix.
    monkeypatch.setenv("COLLAB_HOME", str(home))

    code = cli.cmd_daemon(argparse.Namespace(action="status", session=None))
    assert code == 0
    said = capsys.readouterr().out
    jsonlib.loads(said)                 # raises if anything preceded the object


def test_a_pid_that_ps_did_not_answer_for_is_still_checked(monkeypatch):
    """`ps -p a,b,c` omits a pid that exited between reading the ancestry and
    asking, and a table with any row in it looked like a complete answer — so a
    daemon in a missing row read as «no daemon», which is the direction that
    costs somebody a session."""
    from collab.client import exclusive

    monkeypatch.setattr(exclusive, "_HAVE_PROC", False)
    monkeypatch.setattr(owner, "_table", lambda chain: {111: ["sh", "/bin/sh"]})
    monkeypatch.setattr(exclusive, "argv",
                        lambda pid: (["/usr/bin/python3", "-m",
                                      "collab.daemon_main", "s"] if pid == 222
                                     else ["sh"]))
    assert owner.started_by_a_daemon([111, 222])
    assert not owner.started_by_a_daemon([111])


def test_keep_detaches_a_follower_already_waiting_for_its_owner():
    clock = Clock()
    follower = owner.Follower(_dead(), grace=1, now=clock)
    assert follower.look() == "waiting"
    clock.tick(2)
    assert follower.look(_dead(), keep=True) == "unowned"
    assert not follower.following
    assert follower.seen_at is None and follower.gone_since is None


def test_kept_spawn_strips_an_inherited_owner(tmp_path, me, monkeypatch):
    from collab.client import onboard
    from collab.config import SessionProfile
    profile = SessionProfile(session_id="s", url="http://h", name="a",
                             host_name="h", token="t", home=str(tmp_path))
    monkeypatch.setenv(owner.ENV_OWNER, me.encode())
    seen = {}
    class Child:
        pid = 4242
        def __init__(self, args, **kwargs):
            seen.update(kwargs)
    monkeypatch.setattr(onboard.subprocess, "Popen", Child)
    onboard.spawn_daemon(profile, follow=False)
    assert owner.ENV_OWNER not in seen['env']
    assert owner.kept(profile.dir)


def test_keeping_an_existing_listener_does_not_need_a_restart(tmp_path, monkeypatch):
    from collab.client import onboard
    from collab.config import SessionProfile
    profile = SessionProfile(session_id="s", url="http://h", name="a",
                             host_name="h", token="t", home=str(tmp_path))
    monkeypatch.setattr(onboard, 'is_running', lambda profile: 4242)
    monkeypatch.setattr(onboard, 'spawn_daemon', lambda *a, **k: pytest.fail('must not restart'))
    onboard.ensure_daemon(profile, follow=False, wait=False)
    assert owner.kept(profile.dir)


def test_keep_does_not_block_on_a_fifo_marker(tmp_path):
    import time
    os.mkfifo(tmp_path / 'keep')
    started = time.monotonic()
    with pytest.raises(OSError):
        owner.keep(tmp_path)
    assert time.monotonic() - started < .5
    assert not owner.kept(tmp_path)
