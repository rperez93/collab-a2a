"""L1.10: a new terminal finds this user's sessions for its repository.

The agent key that separates two agents in one checkout also hid a session
from the next terminal, which then hosted a second one beside it. These tests
hold the private per-repository index and its fallback scan to three rules:
only this OS user's state is read, two candidates are never collapsed into a
guess, and liveness is a verified fact, not a file's say-so.
"""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from collab.client import station_ipc, workspace
from collab.config import SessionProfile


@pytest.fixture
def repo(tmp_path, monkeypatch):
    path = tmp_path / "repo"
    path.mkdir()
    monkeypatch.chdir(path)
    return path


def _home(key: str, name: str = "") -> Path:
    repo_dir = workspace.repository_dir()
    return repo_dir / "agents" / key / (".collab" + (f"-{name}" if name else ""))


def _profile(repo, key, session_id, *, name="alice", host=False, index=True) -> SessionProfile:
    profile = SessionProfile(session_id=session_id, url="http://127.0.0.1:1", name=name,
                             host_name="alice", token="t", is_host=host,
                             home=str(_home(key)), participant_id=f"p_{name}",
                             working_path=str(repo))
    profile.save(make_current=False)
    if index:
        assert workspace.record(profile)
    return profile


def test_a_new_terminal_with_another_agent_key_finds_the_session(repo):
    """The session was opened under one agent key; the question is asked
    under no key at all — only the repository is known."""
    _profile(repo, "terminal-one", "s_aaaa", host=True)
    rows = workspace.find(repo)
    assert [(r["session_id"], r["role"], r["indexed"]) for r in rows] == [("s_aaaa", "host", True)]
    assert workspace.choose(repo)["session_id"] == "s_aaaa"


def test_a_session_from_before_the_index_is_found_by_scanning(repo):
    """An upgrade must lose nothing: no index entry, still found."""
    _profile(repo, "old-key", "s_bbbb", index=False)
    rows = workspace.find(repo)
    assert [(r["session_id"], r["indexed"]) for r in rows] == [("s_bbbb", False)]


def test_a_host_and_a_guest_of_one_session_are_two_rows_and_one_choice(repo):
    """Same user hosting in one agent and joining from another: both rows
    stay, with their roles; it is still one session to choose."""
    _profile(repo, "key-host", "s_cccc", name="alice", host=True)
    _profile(repo, "key-guest", "s_cccc", name="bob")
    rows = workspace.find(repo)
    assert sorted(r["role"] for r in rows) == ["guest", "host"]
    chosen = workspace.choose(repo)
    assert chosen["session_id"] == "s_cccc" and len(chosen["rows"]) == 2


def test_two_sessions_with_a_reused_name_are_never_guessed_between(repo):
    """Same participant name, same title, different sessions: both returned,
    and `choose` refuses to pick."""
    _profile(repo, "k1", "s_dddd", name="alice", host=True)
    _profile(repo, "k2", "s_eeee", name="alice", host=True)
    with pytest.raises(workspace.Ambiguous) as caught:
        workspace.choose(repo)
    assert {r["session_id"] for r in caught.value.candidates} == {"s_dddd", "s_eeee"}
    assert workspace.choose(repo, session_id="s_eeee")["session_id"] == "s_eeee"


def test_another_users_state_is_never_read(repo, monkeypatch):
    """Seen as another uid, every directory and the index are foreign: nothing
    is returned, and nothing is followed."""
    _profile(repo, "k1", "s_ffff", host=True)
    monkeypatch.setattr(os, "getuid", lambda: os.geteuid() + 4242)
    assert workspace.find(repo) == []


def test_a_planted_symlink_home_is_skipped(repo, tmp_path):
    """A home that is a symlink to elsewhere is not this user's state to adopt."""
    elsewhere = tmp_path / "elsewhere" / ".collab"
    profile = SessionProfile(session_id="s_gggg", url="http://x", name="mallory", host_name="m",
                             token="t", home=str(elsewhere), working_path=str(repo))
    profile.save(make_current=False)
    link_parent = workspace.repository_dir() / "agents" / "planted"
    link_parent.mkdir(parents=True)
    (link_parent / ".collab").symlink_to(elsewhere)
    assert workspace.find(repo) == []


def test_an_index_entry_pointing_outside_the_repository_is_ignored(repo, tmp_path):
    """The index is a hint; the files decide, and only under this repository."""
    outside = tmp_path / "other" / ".collab"
    profile = SessionProfile(session_id="s_hhhh", url="http://x", name="x", host_name="x",
                             token="t", home=str(outside), working_path=str(repo))
    profile.save(make_current=False)
    assert workspace.record(profile)
    assert workspace.find(repo) == []


def test_a_station_record_whose_process_is_gone_is_stale_not_live(repo):
    """A record proves nothing about a process; its stamp does."""
    _profile(repo, "k1", "s_iiii", host=True)
    path = station_ipc.record_path("s_iiii")
    path.write_text(json.dumps({"pid": 2**22 - 7, "stamp": "4194297\x1f1\x1fnot-this-boot"}))
    os.chmod(path, 0o600)
    (row,) = workspace.find(repo)
    assert row["station"] == "stale" and row["daemon"] == "stopped"


def test_concurrent_index_writes_lose_no_entry(repo):
    """Every participant's daemon writes the index as it starts; sixteen at
    once must leave sixteen entries."""
    profiles = [_profile(repo, f"k{n}", f"s_{n:04d}", index=False) for n in range(16)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(pool.map(workspace.record, profiles))
    rows = workspace._read_index(workspace.index_path(repo))
    assert len(rows) == 16
    assert oct(os.stat(workspace.index_path(repo)).st_mode & 0o777) == "0o600"


def test_finding_sessions_creates_no_directory(repo):
    """Review finding 9: listing a session asked for its station record through
    a path helper that CREATED stations/<session>/ — for every session listed,
    dead ones included. A read is a read; so is `StationClient.connect`."""
    _profile(repo, "k1", "s_read", host=True)
    stations = station_ipc.stations_root()
    before = sorted(p.name for p in stations.iterdir()) if stations.exists() else []
    workspace.find(repo)
    with pytest.raises(station_ipc.StationNotRunning):
        station_ipc.StationClient.connect("s_read")
    after = sorted(p.name for p in stations.iterdir()) if stations.exists() else []
    assert after == before
