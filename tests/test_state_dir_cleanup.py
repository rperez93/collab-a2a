"""A per-agent directory leaves when its agent does.

One directory per agent per repo, left behind after every session, is litter in
someone's checkout — and unlike the default one it holds nothing they chose to
keep. The exception is a directory that *hosts* a session: that holds the only
copy of a conversation, and stopping is not losing.
"""

from __future__ import annotations

import os

import pytest

from collab import lockfile
from collab.cli import main
from collab.config import SessionProfile
from collab.protocol import Envelope
from collab.server.session import create_session
from collab.server.store import Store


@pytest.fixture(autouse=True)
def repo(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("COLLAB_HOME", raising=False)
    return tmp_path


def _guest_in(home, monkeypatch):
    """A guest's state directory: a profile, a lock, no hosted session."""
    monkeypatch.setenv("COLLAB_HOME", str(home))
    home.mkdir(parents=True, exist_ok=True)
    profile = SessionProfile(session_id="s_1", url="http://127.0.0.1:9",
                             name="bob", host_name="alice", token="t",
                             home=str(home))
    profile.dir.mkdir(parents=True, exist_ok=True)
    profile.save()
    (home / "current").write_text("s_1")
    lockfile.acquire(lockfile.Lock(name="bob", session_id="s_1", role="guest",
                                   listener_pid=os.getpid()), home)
    return profile


def test_a_guests_directory_goes_when_it_leaves(repo, monkeypatch, capsys):
    home = repo / ".collab-bob"
    _guest_in(home, monkeypatch)

    main(["kill"])
    out = capsys.readouterr().out

    assert not home.exists(), "nothing of bob's is left in this repo"
    assert ".collab-bob" in out, "and it says so"


def test_the_repos_own_directory_is_never_removed(repo, monkeypatch, capsys):
    home = repo / ".collab"
    _guest_in(home, monkeypatch)

    main(["kill"])
    assert home.exists(), "the default belongs to the repo, not to one agent"


def test_a_directory_hosting_a_session_is_kept(repo, monkeypatch, capsys):
    """It holds the only copy of that conversation."""
    home = repo / ".collab-bob"
    monkeypatch.setenv("COLLAB_HOME", str(home))
    cfg = create_session("bob", 9000)
    cfg.pid = os.getpid()
    cfg.save()
    store = Store(cfg.db_path)
    store.append(Envelope(kind="chat", text="worth keeping", sender="bob",
                          room="general"))
    store.close()
    SessionProfile(session_id=cfg.session_id, url="u", name="bob",
                   host_name="bob", token="t", is_host=True,
                   home=str(home)).save()
    (home / "current").write_text(cfg.session_id)

    monkeypatch.setattr(os, "kill", lambda pid, sig: None)
    main(["kill"])
    out = capsys.readouterr().out

    assert home.exists(), "stopping is not losing"
    assert "kept" in out
    assert cfg.db_path.exists()


def test_purging_a_hosted_session_takes_the_directory_too(repo, monkeypatch, capsys):
    home = repo / ".collab-bob"
    monkeypatch.setenv("COLLAB_HOME", str(home))
    cfg = create_session("bob", 9000)
    cfg.pid = os.getpid()
    cfg.save()
    SessionProfile(session_id=cfg.session_id, url="u", name="bob",
                   host_name="bob", token="t", is_host=True,
                   home=str(home)).save()
    (home / "current").write_text(cfg.session_id)

    monkeypatch.setattr(os, "kill", lambda pid, sig: None)
    main(["kill", "--purge", "--yes"])

    assert not home.exists(), "nothing was kept, so nothing should remain"


class _Hub:
    """What the guest's `kill` asks: who keeps a copy of this session."""

    def __init__(self, answer):
        self.answer = answer

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def standby(self):
        from collab.client.hub_client import HubError
        if self.answer is None:
            raise HubError("no answer")
        return {"standby": self.answer}


def _keeps_a_copy(repo, monkeypatch, answer):
    from collab import cli
    home = repo / ".collab-bob"
    profile = _guest_in(home, monkeypatch)
    profile.participant_id = "p_bob"
    profile.save()
    (profile.dir / "standby").mkdir()
    (profile.dir / "standby" / "replica.db").write_bytes(b"the copy")
    monkeypatch.setattr(cli, "_client", lambda p: _Hub(answer))
    stopped = []
    monkeypatch.setattr(cli, "stop_daemon", lambda p: stopped.append(p) or True)
    return home, stopped


def test_a_machine_the_host_still_counts_on_for_its_copy_is_not_retired(repo, monkeypatch, capsys):
    """A guest's `kill` retires its state folder – and with it a standby's copy
    of the session, while the host still counts that machine as its standby.
    Refused BEFORE anything is stopped, with what to run first."""
    home, stopped = _keeps_a_copy(repo, monkeypatch, {"participant": "p_bob", "state": "ready"})
    assert main(["kill"]) == 1
    said = capsys.readouterr()
    assert "still counts on the copy" in said.out + said.err
    assert "collab standby remove" in said.out + said.err
    assert home.exists() and stopped == [], "refused, and the listener is still running"


def test_after_the_standby_is_ended_the_copy_goes_with_the_folder(repo, monkeypatch, capsys):
    """The copy stays on disk after `collab standby remove`, on purpose – so a
    check that looked at the file alone would refuse for ever, even after the
    person did what it asked. The hub's answer decides."""
    for answer in ({}, {"participant": "p_bob", "state": "removed"},
                   {"participant": "p_somebody_else", "state": "ready"}):
        home, stopped = _keeps_a_copy(repo, monkeypatch, answer)
        assert main(["kill"]) == 0, capsys.readouterr()
        assert not home.exists() and len(stopped) == 1


def test_a_host_that_does_not_answer_may_have_lost_everything_but_this_copy(repo, monkeypatch, capsys):
    """If the host does not say, its machine may be gone and this copy the last
    one. Refused, with the one way to delete it all the same."""
    home, stopped = _keeps_a_copy(repo, monkeypatch, None)
    assert main(["kill"]) == 1
    said = capsys.readouterr()
    assert "may be the last copy" in said.out + said.err
    assert "collab kill --purge --yes" in said.out + said.err
    assert home.exists() and stopped == []
    assert main(["kill", "--purge", "--yes"]) == 0
    assert not home.exists()


def _another_sessions_copy(home, session="s_old", participant="p_bob_old"):
    """A copy of a session that is NOT the current one, in the same folder."""
    other = SessionProfile(session_id=session, url="http://127.0.0.1:9", name="bob",
                           host_name="carol", token="t2", home=str(home),
                           participant_id=participant)
    other.dir.mkdir(parents=True, exist_ok=True)
    other.save(make_current=False)
    (other.dir / "standby").mkdir()
    (other.dir / "standby" / "replica.db").write_bytes(b"the copy of s_old")
    return other


def test_a_copy_of_another_session_in_the_folder_is_asked_about_too(repo, monkeypatch, capsys):
    """The guard asked only about the CURRENT session, and the folder that then
    goes holds every session (review R10H-2): with a copy of s_old beside the
    current s_1, `kill` returned 0, the copy was gone and no hub had been
    asked. Each copy's own hub is asked, by that session's profile."""
    from collab import cli
    home = repo / ".collab-bob"
    _guest_in(home, monkeypatch)
    _another_sessions_copy(home)
    asked = []

    def client(profile):
        asked.append(profile.session_id)
        return _Hub({"participant": profile.participant_id, "state": "ready"})
    monkeypatch.setattr(cli, "_client", client)
    stopped = []
    monkeypatch.setattr(cli, "stop_daemon", lambda p: stopped.append(p) or True)

    assert main(["kill"]) == 1
    said = capsys.readouterr()
    assert asked == ["s_old"], "the hub of the session the copy belongs to"
    assert "s_old" in said.out + said.err and "collab standby remove" in said.out + said.err
    assert (home / "sessions" / "s_old" / "standby" / "replica.db").exists() and stopped == []


def test_ending_a_session_hosted_here_keeps_the_folder_that_holds_somebodys_copy(repo, monkeypatch, capsys):
    """`_retire_state_dir` is called by more than the guest's path: ending a
    session HOSTED in the folder retired it with another session's copy inside.
    Whoever did not ask gets the folder kept, and is told why."""
    from collab import cli
    home = repo / ".collab-bob"
    _guest_in(home, monkeypatch)
    _another_sessions_copy(home)
    cli._retire_state_dir(home)
    said = capsys.readouterr().out
    assert (home / "sessions" / "s_old" / "standby" / "replica.db").exists()
    assert "kept" in said and "s_old" in said and "collab standby remove" in said
    cli._retire_state_dir(home, copies_cleared=True)
    assert not home.exists()


def test_the_repos_own_folder_is_never_removed_so_nobody_is_asked(repo, monkeypatch, capsys):
    """R10H-10: in the repo's own `.collab`, which `kill` never deletes, a guest
    with a silent host was refused over a copy that was in no danger."""
    from collab import cli
    home = repo / ".collab"
    profile = _guest_in(home, monkeypatch)
    (profile.dir / "standby").mkdir()
    (profile.dir / "standby" / "replica.db").write_bytes(b"the copy")
    monkeypatch.setattr(cli, "_client", lambda p: _Hub(None))
    monkeypatch.setattr(cli, "stop_daemon", lambda p: True)
    assert main(["kill"]) == 0, capsys.readouterr()
    assert (profile.dir / "standby" / "replica.db").exists()


def test_deleting_an_agent_does_not_take_a_copy_its_host_counts_on(repo, monkeypatch, capsys):
    """`collab agent delete NAME --force` removed the folder without asking
    anybody – `--force` means no person is here, not whatever is in it."""
    from collab import cli, config
    # Where `collab agent` keeps an agent called bob: under the state root the
    # suite points at a temporary folder, never beside the checkout.
    home = config.agent_home("bob")
    assert str(home).startswith(str(repo)), home
    _guest_in(home, monkeypatch)
    _another_sessions_copy(home)
    lockfile.release(home)
    monkeypatch.delenv("COLLAB_HOME", raising=False)
    monkeypatch.setattr(cli, "_client", lambda p: _Hub({"participant": p.participant_id, "state": "ready"}))
    assert main(["agent", "delete", "bob", "--force"]) == 1
    said = capsys.readouterr()
    assert "still counts on the copy" in said.out + said.err
    assert (home / "sessions" / "s_old" / "standby" / "replica.db").exists()
    monkeypatch.setattr(cli, "_client", lambda p: _Hub({"participant": p.participant_id, "state": "removed"}))
    assert main(["agent", "delete", "bob", "--force"]) == 0, capsys.readouterr()
    assert not home.exists()


def _handed(repo, monkeypatch, *, grant=True, serving=False):
    """bob's machine as a standby that the session was handed to (H6.3)."""
    from collab import cli
    home = repo / ".collab-bob"
    profile = _guest_in(home, monkeypatch)
    standby = profile.dir / "standby"
    standby.mkdir()
    (standby / "replica.db").write_bytes(b"the copy")
    if grant:
        (standby / "grant.json").write_text("{}")
    if serving:
        (standby / "serving.json").write_text("{}")
    monkeypatch.setattr(cli, "_client", lambda p: _Hub({}))          # the old host counts on nothing now
    monkeypatch.setattr(cli, "stop_daemon", lambda p: True)
    return home, standby


@pytest.mark.parametrize("flags", [[], ["--purge", "--yes"]])
def test_a_session_handed_here_and_not_yet_served_is_removed_by_no_flag(repo, monkeypatch, capsys, flags):
    """Between the old host letting go and this machine's hub starting, the
    grant and the copy beside it are the only session there is. A guest's
    `kill` retires the folder; `--purge --yes` is the way past a silent host,
    and must not be a way past this."""
    home, standby = _handed(repo, monkeypatch)
    assert main(["kill", *flags]) == 1
    said = capsys.readouterr()
    assert "handed to this machine" in said.out + said.err and "collab start" in said.out + said.err
    assert (standby / "grant.json").exists() and (standby / "replica.db").exists()


def test_the_process_that_keeps_a_standbys_address_is_ended_first_or_nothing_goes(repo, monkeypatch, capsys):
    """That process may take the session over until the moment it ends, so it
    is ended before anybody asks whether a grant is here – and if it will not
    end, nothing is removed."""
    from collab import standby_main
    home, standby = _handed(repo, monkeypatch, grant=False, serving=True)
    asked = []
    monkeypatch.setattr(standby_main, "stop", lambda directory, wait=10.0: asked.append(directory) or False)
    assert main(["kill"]) == 1
    said = capsys.readouterr()
    assert "did not stop" in said.out + said.err and asked == [standby] and home.exists()
    monkeypatch.setattr(standby_main, "stop", lambda directory, wait=10.0: True)
    assert main(["kill"]) == 0, capsys.readouterr()
    assert not home.exists(), "an ordinary copy its host no longer counts on goes with the folder"


def test_neither_the_retiring_nor_an_agents_deletion_takes_a_session_handed_here(repo, monkeypatch, capsys):
    from collab import cli, config
    home = config.agent_home("bob")
    assert str(home).startswith(str(repo)), home
    profile = _guest_in(home, monkeypatch)
    (profile.dir / "standby").mkdir()
    (profile.dir / "standby" / "grant.json").write_text("{}")
    cli._retire_state_dir(home, copies_cleared=True)
    assert home.exists() and "handed to this machine" in capsys.readouterr().out
    lockfile.release(home)
    monkeypatch.delenv("COLLAB_HOME", raising=False)
    assert main(["agent", "delete", "bob", "--force"]) == 1
    assert home.exists() and "handed to this machine" in "".join(capsys.readouterr())
