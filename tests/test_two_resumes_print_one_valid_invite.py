"""Two resumes of one stopped host end holding ONE invite, and it opens the door.

M5.6. Before this, two `collab host --resume` started together each rotated
the invite. The database is atomic, so it ended with one row — but each caller
came away holding the invite IT had minted, and one of the two was already
retired by the other: measured, 40 of 40 process pairs. That caller's later
whole-object saves (`cmd_host` saves the config three more times after the
resume, and the hub saves it once more after its tunnel comes up) wrote the dead
invite back over `hub.json`, which is what `collab url` and the join line read.

The second half is a crash: a rotation commits to the database and then writes
`hub.json`, and a process that dies between the two leaves `hub.json` naming an
invite the database has deleted. A resume heals that in passing, a daemon revive
did not.

Every test here goes through real files, a real SQLite database and, where it
says so, real separate processes. Nothing is mocked but the crash itself.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

import collab
from collab.server import session as session_mod
from collab.server.session import (HubConfig, InviteBusy, create_session,
                                   invite_lock, reconcile_invite,
                                   resume_session, rotate_invite,
                                   save_keeping_invite)
from collab.server.store import Store

#: This worktree's `src`, ABSOLUTE: a child spawned from another cwd with a
#: relative path imports the installed collab instead, which is not the code
#: under test (see the repository's CLAUDE.md).
SRC = str(Path(collab.__file__).resolve().parent.parent)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    return tmp_path / ".collab"


def _state(cfg: HubConfig, code: str) -> str:
    store = Store(cfg.db_path)
    try:
        return store.invite_state(code)
    finally:
        store.close()


def _rows(cfg: HubConfig) -> int:
    con = sqlite3.connect(cfg.db_path)
    try:
        return con.execute("SELECT COUNT(*) FROM invites").fetchone()[0]
    finally:
        con.close()


def _on_disk(cfg: HubConfig) -> str:
    loaded = HubConfig.load(cfg.session_id, cfg.home)
    assert loaded is not None
    return loaded.invite


def _child_env(home: Path) -> dict[str, str]:
    return {**os.environ, "PYTHONPATH": SRC, "COLLAB_HOME": str(home),
            "COLLAB_PEERS_DIR": str(home.parent / "peers")}


# --- concurrency ----------------------------------------------------------

_RESUME_IN_A_CHILD = textwrap.dedent("""
    import sys, time
    import collab
    from collab.server.session import HubConfig, resume_session
    cfg = HubConfig.load(sys.argv[1])
    go = float(sys.argv[2])
    while time.time() < go:          # both children leave the line together
        pass
    cfg = resume_session(cfg, int(sys.argv[3]))
    # What cmd_host does next: saves the whole config again, more than once.
    cfg.title = "resumed"
    cfg.save()
    cfg.save()
    print(collab.__file__)
    print(cfg.invite)
""")


def test_two_resumes_in_separate_processes_end_on_the_same_live_invite(home):
    """The fault as it was reported: two hosts restarting one stopped session at
    once. Before the fix one caller held a retired invite in every pair; now both
    hold the same one, `hub.json` names it, the database accepts it, and there
    is exactly one row."""
    for _ in range(5):
        cfg = create_session("alice", 9000)
        go = time.time() + 0.8
        children = [subprocess.Popen(
            [sys.executable, "-c", _RESUME_IN_A_CHILD, cfg.session_id, str(go),
             str(port)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=_child_env(home)) for port in (9101, 9102)]
        held = []
        for child in children:
            out, err = child.communicate(timeout=60)
            assert child.returncode == 0, err
            module, invite = out.split()
            assert module.startswith(SRC), f"the child imported {module}, not this tree"
            held.append(invite)
        assert held[0] == held[1], "the two resumes came away with different invites"
        assert _on_disk(cfg) == held[0]
        assert _state(cfg, held[0]) == "live"
        assert _rows(cfg) == 1


def test_eight_threads_resuming_at_once_agree_on_one_invite():
    """The same race inside one process, where `flock` must still exclude:
    each thread opens its own descriptor (a shared one would exclude nobody)."""
    cfg = create_session("alice", 9000)
    copies = [HubConfig.load(cfg.session_id) for _ in range(8)]
    gate = threading.Barrier(len(copies))
    held: list[str] = []
    failures: list[BaseException] = []

    def resume(copy: HubConfig, port: int) -> None:
        gate.wait()
        try:
            held.append(resume_session(copy, port).invite)
        except BaseException as exc:                  # noqa: BLE001
            failures.append(exc)

    threads = [threading.Thread(target=resume, args=(c, 9100 + i))
               for i, c in enumerate(copies)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not failures, failures
    assert len(set(held)) == 1, f"{len(set(held))} different invites handed out"
    assert held[0] != cfg.invite, "the resume did not retire the old link"
    assert _on_disk(cfg) == held[0]
    assert _state(cfg, held[0]) == "live"
    assert _rows(cfg) == 1


def test_a_stale_save_after_another_resume_cannot_bring_back_a_dead_invite():
    """The interleave that put a dead link in `hub.json`, forced rather than
    hoped for: A resumes, B resumes, then A saves its whole config again (as
    `cmd_host` does). B used to mint a second invite, so A's save wrote back the
    one B had just retired."""
    cfg = create_session("alice", 9000)
    a = HubConfig.load(cfg.session_id)
    b = HubConfig.load(cfg.session_id)
    resume_session(a, 9101)
    resume_session(b, 9102)
    a.save()
    assert a.invite == b.invite
    assert _state(cfg, _on_disk(cfg)) == "live"


def test_a_rotation_after_a_resume_still_rotates():
    """Adoption is for a rotation somebody ELSE made after this caller looked.
    A caller that has seen the current invite and asks again gets a new one:
    `collab url --rotate` after a leak must never be a no-op."""
    cfg = create_session("alice", 9000)
    resumed = resume_session(HubConfig.load(cfg.session_id), 9101)
    first = resumed.invite
    second = rotate_invite(HubConfig.load(cfg.session_id)).invite
    assert second != first
    assert _state(cfg, first) == "absent"
    assert _state(cfg, second) == "live"


def test_members_keep_their_tokens_whichever_resume_wins():
    """It is the open door that is shared out, not anybody's own key."""
    cfg = create_session("alice", 9000)
    store = Store(cfg.db_path)
    try:
        store.add_participant("bob", "bob-token")
    finally:
        store.close()
    a = HubConfig.load(cfg.session_id)
    b = HubConfig.load(cfg.session_id)
    resume_session(a, 9101)
    resume_session(b, 9102)
    store = Store(cfg.db_path)
    try:
        assert store.participant_for_token("bob-token").name == "bob"
        assert store.participant_for_token(cfg.host_token).is_host
    finally:
        store.close()


def test_the_hubs_late_save_keeps_a_rotation_made_while_its_tunnel_came_up():
    """The hub loads its config, spends seconds starting a tunnel, then saves it
    whole. A `collab url --rotate` inside those seconds used to be undone:
    `hub.json` back on the retired invite, the database on the new one."""
    cfg = create_session("alice", 9000)
    hub_copy = HubConfig.load(cfg.session_id)          # loaded at hub start
    rotated = rotate_invite(HubConfig.load(cfg.session_id)).invite
    hub_copy.public_url = "https://example.invalid/s/" + cfg.session_id
    save_keeping_invite(hub_copy)
    assert _on_disk(cfg) == rotated
    assert _state(cfg, rotated) == "live"
    assert HubConfig.load(cfg.session_id).public_url.endswith(cfg.session_id), \
        "the hub's own fields must still be written"


# --- the crash between the database and hub.json ---------------------------

def _crash_after_the_database(monkeypatch, cfg: HubConfig) -> str:
    """Rotate, and die at the `hub.json` write — after the commit."""
    old = cfg.invite

    def dies(*_, **__):
        raise OSError("killed between the database and hub.json")

    with monkeypatch.context() as patched:
        # Whichever writes it: the invite alone, or the whole where that cannot.
        patched.setattr(session_mod, "update_fields", dies)
        patched.setattr(HubConfig, "save", dies)
        with pytest.raises(OSError):
            rotate_invite(cfg)
    return old


def test_a_rotation_that_died_after_the_database_is_repaired_on_the_next_start(
        monkeypatch, home):
    """`hub.json` names an invite the database has deleted. Reconciling — what
    a starting hub now does — mints a fresh one and writes it, so the printed
    link and the database agree again. Done once; a second pass changes
    nothing."""
    cfg = create_session("alice", 9000)
    old = _crash_after_the_database(monkeypatch, cfg)
    assert _on_disk(cfg) == old
    assert _state(cfg, old) == "absent", "the crash did not happen where it should"

    fresh = HubConfig.load(cfg.session_id)
    assert reconcile_invite(fresh) is True
    assert fresh.invite == _on_disk(cfg) != old
    assert _state(cfg, fresh.invite) == "live"
    assert _rows(cfg) == 1
    assert reconcile_invite(HubConfig.load(cfg.session_id)) is False


def test_the_next_rotation_also_repairs_a_crashed_one(monkeypatch, home):
    """Without waiting for a hub start: a resume after the crash sees `hub.json`
    holding what it loaded and rotates, rather than adopting anything."""
    cfg = create_session("alice", 9000)
    old = _crash_after_the_database(monkeypatch, cfg)
    resumed = resume_session(HubConfig.load(cfg.session_id), 9101)
    assert resumed.invite != old
    assert _on_disk(cfg) == resumed.invite
    assert _state(cfg, resumed.invite) == "live"


def test_an_expired_invite_is_not_reconciled_into_a_new_one():
    """«Expired» is an old link doing what old links do. Minting a new one
    behind the host's back is a decision about the door that is theirs."""
    cfg = create_session("alice", 9000)
    con = sqlite3.connect(cfg.db_path)
    con.execute("UPDATE invites SET expires_at=?", (time.time() - 1,))
    con.commit()
    con.close()
    assert reconcile_invite(HubConfig.load(cfg.session_id)) is False
    assert _on_disk(cfg) == cfg.invite
    assert _state(cfg, cfg.invite) == "expired"


def test_a_starting_hub_repairs_the_invite_a_crash_left_behind(monkeypatch, home):
    """By execution, not by reading `hub_main`: the real hub process, started
    the way the daemon revives one (no resume, so no rotation), comes up with a
    `hub.json` whose invite the database accepts."""
    from collab.server.tunnel import free_port
    cfg = create_session("alice", free_port())    # a real hub binds this
    old = _crash_after_the_database(monkeypatch, cfg)
    env = {**_child_env(home), "COLLAB_NO_TUNNEL": "1"}
    env.pop("COLLAB_OWNER_PID", None)
    hub = subprocess.Popen([sys.executable, "-m", "collab.hub_main", cfg.session_id],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           env=env, start_new_session=True)
    try:
        deadline = time.monotonic() + 20
        repaired = ""
        while time.monotonic() < deadline:
            now = HubConfig.load(cfg.session_id)
            if now is not None and now.pid == hub.pid and now.invite != old:
                repaired = now.invite
                break
            time.sleep(0.1)
        assert repaired, "the hub came up without repairing the invite"
        assert _state(cfg, repaired) == "live"
    finally:
        # Only the pid this test started, and only while it is still ours.
        if hub.poll() is None:
            hub.terminate()
            try:
                hub.wait(timeout=10)
            except subprocess.TimeoutExpired:
                hub.kill()
                hub.wait()


# --- a stuck holder --------------------------------------------------------

_HOLD_THE_LOCK = textwrap.dedent("""
    import fcntl, os, sys, time
    fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    print("held", flush=True)
    time.sleep(30)
""")


def test_a_stuck_holder_makes_a_rotation_fail_quickly_and_change_nothing(
        monkeypatch, home):
    """Another process holds the lock and never lets go. The rotation must not
    hang, and must not proceed unlocked either — that is the race again. It
    says so, within its bound, and the old link still works."""
    cfg = create_session("alice", 9000)
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLD_THE_LOCK,
         str(cfg.dir / session_mod.INVITE_LOCK_FILE)],
        stdout=subprocess.PIPE, text=True, env=_child_env(home))
    try:
        assert holder.stdout.readline().strip() == "held"
        monkeypatch.setattr(session_mod, "INVITE_LOCK_WAIT", 0.3)
        started = time.monotonic()
        with pytest.raises(InviteBusy):
            rotate_invite(HubConfig.load(cfg.session_id))
        waited = time.monotonic() - started
        assert 0.3 <= waited < 2.0, f"waited {waited:.2f} s for a 0.3 s bound"
        assert _on_disk(cfg) == cfg.invite
        assert _state(cfg, cfg.invite) == "live"
    finally:
        if holder.poll() is None:
            holder.kill()
        holder.wait()


def test_a_stuck_holder_does_not_stop_the_hub_from_saving_its_start(
        monkeypatch, home):
    """The hub's start-up save waits on the invite lock now. A holder that
    never lets go must cost a warning and the old unlocked save, never the hub:
    a hub that dies here takes every member's session down over a link. And
    the save still keeps the invite hub.json holds, not the one it loaded."""
    from collab import hub_main

    cfg = create_session("alice", 9000)
    hub_copy = HubConfig.load(cfg.session_id)
    rotated = rotate_invite(HubConfig.load(cfg.session_id)).invite
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLD_THE_LOCK,
         str(cfg.dir / session_mod.INVITE_LOCK_FILE)],
        stdout=subprocess.PIPE, text=True, env=_child_env(home))
    try:
        assert holder.stdout.readline().strip() == "held"
        monkeypatch.setattr(session_mod, "INVITE_LOCK_WAIT", 0.3)
        hub_copy.public_url = "https://example.invalid/s/" + cfg.session_id
        hub_main.save_at_start(hub_copy)
        on_disk = HubConfig.load(cfg.session_id)
        assert on_disk.public_url == hub_copy.public_url, "the save did not happen"
        assert on_disk.invite == rotated
        assert _state(cfg, rotated) == "live"
    finally:
        if holder.poll() is None:
            holder.kill()
        holder.wait()


def test_the_lock_is_a_file_of_its_own_that_is_never_removed(tmp_path):
    """Not `hub.lock`, which a running hub holds for its life (a rotation on a
    live hub could never take it), and never unlinked, or two processes end up
    locking different inodes."""
    with invite_lock(tmp_path):
        pass
    lock = tmp_path / session_mod.INVITE_LOCK_FILE
    assert lock.exists()
    assert session_mod.INVITE_LOCK_FILE != "hub.lock"
    assert oct(lock.stat().st_mode & 0o777) == "0o600"
