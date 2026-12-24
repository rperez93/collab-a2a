"""Which repository a participant works in (`repo_access`): published as keys, compared by `who-can --repo` (R3.11).

The faults looked for: a folder's name taken for proof; a fork, a clone by another address or a worktree taken for another
project, whose people were then ruled out; a name that can be read out of what is published, or followed from one session
to the next; and git started at every beat.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import learnings
from collab import orchestration_schema as schema
from collab.client import capabilities, repo_access
from collab.client import who_can as W
from collab.config import SessionProfile, repo_for_home
from test_who_can_take_it_is_shown_and_nothing_more import Hub, _codes, _publishes, ready, team  # noqa: F401 – fixtures

PROJECT = "https://github.com/acme/billing.git"


def _git(folder, *args):
    subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True, capture_output=True)


@pytest.fixture
def folder(tmp_path):
    repo_access._known.clear()

    def make(name, **remotes):
        made = tmp_path / name
        made.mkdir()
        _git(made, "init", "-q")
        for remote, url in remotes.items():
            _git(made, "remote", "add", remote, url)
        return made
    return make


def _same(a, b):
    return bool(set(repo_access.keys("s_1", a)) & set(repo_access.keys("s_1", b)))


@pytest.mark.parametrize("other", [{"origin": "git@github.com:acme/billing.git"}, {"origin": "https://me:token@GitHub.com/Acme/Billing"},
                                   {"origin": "ssh://git@github.com:22/acme/billing"},
                                   {"origin": "https://github.com/me/billing.git", "upstream": "git@github.com:acme/billing"}])
def test_one_project_by_another_address_or_in_a_fork_is_the_same(folder, other):
    assert _same(folder("a", origin=PROJECT), folder("somewhere-else", **other))


def test_two_folders_of_one_name_are_not_one_project_and_a_worktree_of_another_name_is(folder, tmp_path):
    ours = folder("billing", origin=PROJECT)
    (tmp_path / "x").mkdir()
    assert not _same(ours, folder("x/billing", origin="https://github.com/other/billing.git"))
    _git(ours, "commit", "-q", "--allow-empty", "-m", "x")
    _git(ours, "worktree", "add", "-q", str(tmp_path / "wt-7"))
    assert _same(ours, tmp_path / "wt-7")


@pytest.mark.parametrize("remotes", [{}, {"origin": "/srv/git/billing.git"}, {"origin": "file:///srv/git/billing.git"}, {"origin": "work:acme/billing.git"},
                                     {"origin": "git@github.com-work:acme/billing.git"}, {"origin": "../billing.git"}])
def test_what_another_machine_would_not_call_the_same_is_not_said(folder, remotes):
    """An alias of one's own ssh settings made one project two, and its people «another repository»."""
    assert repo_access.keys("s_1", folder("a", **remotes)) == []


def test_a_folder_that_is_no_repository_or_is_gone_says_nothing(tmp_path):
    repo_access._known.clear()
    assert repo_access.keys("s_1", tmp_path) == [] == repo_access.keys("s_1", tmp_path / "gone")


def test_a_key_gives_no_name_away_and_is_another_in_another_session(folder):
    one = folder("a", origin=PROJECT, upstream="https://gitlab.com/x/y")
    here, there = repo_access.keys("s_1", one), repo_access.keys("s_2", one)
    assert len(here) == 2 and not set(here) & set(there) and "acme" not in json.dumps(here) and "billing" not in json.dumps(here)
    assert repo_access.keys("", one) == []


def test_as_many_as_the_schema_takes_are_said_the_projects_own_first(folder):
    many = folder("a", **{f"m{n}": f"https://example.com/m/{n}" for n in range(9)}, origin=PROJECT)
    assert len(repo_access.keys("s_1", many)) == repo_access.MOST and repo_access.remotes(many)[0] == "github.com/acme/billing"
    schema.CAPABILITIES({"rev": 1, "cli": "codex", "repo": repo_access.keys("s_1", many)}, "capabilities")


def test_git_is_asked_once_and_no_answer_is_not_no_remote(folder, monkeypatch):
    """The document is built at every beat. And a git that timed out had a participant withdraw its repository."""
    one, asked, real, clock = folder("a", origin=PROJECT), [], learnings._git, [1000.0]
    monkeypatch.setattr(learnings, "_git", lambda *a, **kw: asked.append(a) or real(*a, **kw))
    monkeypatch.setattr(repo_access.time, "monotonic", lambda: clock[0])
    first = {repo_access.remotes(one) for _ in range(100)}
    assert first == {("github.com/acme/billing",)} and len(asked) == 1
    clock[0] += repo_access.KEPT + 1
    monkeypatch.setattr(learnings, "_git", lambda *a, **kw: None)
    assert repo_access.remotes(one) == ("github.com/acme/billing",)
    monkeypatch.setattr(learnings, "_git", real)
    _git(one, "remote", "set-url", "origin", "https://github.com/acme/renamed")
    assert repo_access.remotes(one) == ("github.com/acme/renamed",), "asked again at once, once git answers"


@pytest.fixture
def me(folder):
    checkout = folder("billing", origin=PROJECT)
    profile = SessionProfile(session_id="s_test", url="http://127.0.0.1:1", name="ann", host_name="h", token="t", home=str(checkout / ".collab"),
                             participant_id="p_ann")
    profile.save(make_current=False)
    assert repo_for_home(profile.home) == checkout
    return profile


def test_it_is_in_the_document_that_is_published_and_absent_where_nothing_is_known(me):
    doc = capabilities.build(me, skills_count=0, wake_armed=False)
    assert doc["repo"] == repo_access.of(me) and len(doc["repo"]) == 1
    schema.CAPABILITIES({"rev": 1, **doc}, "capabilities")
    _git(Path(me.home).parent, "remote", "remove", "origin")
    repo_access._known.clear()
    assert "repo" not in capabilities.build(me, skills_count=0, wake_armed=False)


@pytest.mark.parametrize("asked", [".", "billing"])
def test_who_works_in_another_repository_is_ruled_out_and_who_does_not_say_is_not(ready, me, asked):  # noqa: F811
    """Through the real hub. bob is in the same one under another folder's name, cal in another, and far says nothing."""
    _publishes(ready, "bob", account="acc_bob", repo=repo_access.of(me))
    _publishes(ready, "cal", account="acc_cal", repo=["r_" + "0" * 32])
    name, keys = W.this_repository(me, asked)
    choice, names, notes = W.ask(Hub(ready), skill="review", repo=name, repo_keys=keys)
    rows = {names[row.id]: row for row in (*choice.ranked, *choice.others)}
    assert not _codes(rows["bob"]) and not rows["bob"].warnings
    assert _codes(rows["cal"]) == ["other_repo"]
    assert not _codes(rows["far"]) and [w.code for w in rows["far"].warnings] == ["repo_unknown"]
    assert "another repository" in "\n".join(W.lines(choice, names, notes, skill="review", repo=name))


def test_of_a_repository_that_is_not_the_askers_only_the_name_is_known(ready, me):  # noqa: F811
    assert W.this_repository(me, "ledger") == ("ledger", ()) and W.this_repository(me, "") == ("", ())
    assert W.this_repository(SimpleNamespace(session_id="s_test"), ".") == (".", ())
    _publishes(ready, "cal", account="acc_cal", repo=["r_" + "0" * 32])
    choice, names, _ = W.ask(Hub(ready), skill="review", repo="ledger")
    assert "cal" in {names[row.id] for row in choice.ranked}


@pytest.mark.parametrize("bad", ["r_1", {"a": 1}, [1, None], []])
def test_what_is_no_list_of_keys_is_not_said(bad):
    [one] = W.candidates([{"id": "p_1"}], [{"id": "p_1", "capabilities": {"repo": bad}}], [], [])
    assert one.repo_keys == ()
