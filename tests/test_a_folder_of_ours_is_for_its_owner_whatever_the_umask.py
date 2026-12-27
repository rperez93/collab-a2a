"""Every folder that collab makes for itself is 0700, whatever the umask, and a second terminal finds the session.

Ubuntu gives a person the umask 0002. Our folders were 775 there; the one that looks for a running session trusts no folder that others may
write to, and it said nothing: `collab` in a second terminal answered «no session yet» beside a team that ran, and offered to start
another. Nothing of it shows under 022, which every machine had that this was written and tested on (found on a clean Ubuntu 24.04, 2026-12-27).
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from collab import launch_cli, private_dirs
from collab.client import workspace

SRC = Path(private_dirs.__file__).resolve().parents[1]
SECRET = ("profile.json", "hub.json", "host-signing.json", "local-tls.key", "key.json", "config.json", "agent-settings.json")


@pytest.fixture
def person(tmp_path):
    """Somebody with a home of their own and the umask that is asked for; `types` is the command as they type it, in a terminal of its own."""
    home, folder = tmp_path / "home", tmp_path / "shop"
    folder.mkdir()
    (home / ".codex").mkdir(parents=True)
    (home / ".claude").mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COLLAB_", "CLAUDE", "CODEX", "XDG_", "TMUX"))}
    env |= {"HOME": str(home), "PYTHONPATH": str(SRC), "COLLAB_NO_TUNNEL": "1", "COLLAB_NO_UPDATE_CHECK": "1", "COLLAB_NO_WORKER": "1"}

    def types(umask, *words, program="import sys; from collab.cli import main; sys.exit(main())"):
        return subprocess.run([sys.executable, "-c", program, *words], cwd=folder, env=env, umask=umask, capture_output=True, text=True,
                              timeout=120, start_new_session=True)
    types.home, types.folder, types.env = home, folder, env
    yield types
    types(0o022, "kill", "--all")
    for home_ in types.home.glob(".local/state/collab/repositories/*/agents/*/.collab*"):
        subprocess.run([sys.executable, "-c", "import sys; from collab.cli import main; sys.exit(main())", "kill"], cwd=folder,
                       env={**env, "COLLAB_HOME": str(home_)}, capture_output=True, timeout=60)


def _modes(home):
    return {str(p.relative_to(home)): stat.S_IMODE(p.lstat().st_mode) for p in home.rglob("*") if not p.is_symlink()}


LOOKS = ("import json, sys; from collab import launch_cli\n"
         "said = []; kind, found = launch_cli.look_existing(said.append, as_launcher=True)\n"
         "print(json.dumps([kind, said]))")


@pytest.mark.parametrize("umask", [0o002, 0o022, 0o077])
def test_what_the_product_makes_is_private_and_another_terminal_finds_it(person, umask):
    """By the commands themselves, then folder by folder: hosting, a setting, a file, a learning, a mark, a standby's keys, the skills, the status line."""
    done = person(umask, "host", "--name", "ann", "--keep")
    assert done.returncode == 0, done.stdout + done.stderr
    (person.folder / "a.txt").write_text("x")
    own = next(person.home.glob(".local/state/collab/repositories/*/agents/*/.collab"))
    person.env["COLLAB_HOME"] = str(own)
    for words in (("config", "color", "cyan"), ("config", "timezone", "auto"), ("file", "send", "a.txt"), ("learn", "add", "one fact"), ("feedback", "slow", "--last", "--note", "w"),
                  ("skills", "install"), ("skills", "install", "--copy", "--force"), ("statusline", "install", "--agent", "claude-code"), ("statusline", "install", "--agent", "tmux")):
        person(umask, *words)
    del person.env["COLLAB_HOME"]
    (own / launch_cli.LAUNCHER_MARK).write_text(json.dumps({"session": (own / "current").read_text().strip()}))
    time.sleep(2)
    modes = _modes(person.home)
    ours = {p: m for p, m in modes.items() if p.startswith((".local/state/collab", ".config/collab")) and (person.home / p).is_dir()}
    assert len(ours) > 10 and {p: oct(m) for p, m in ours.items() if m != 0o700} == {}
    secret = {p: m for p, m in modes.items() if Path(p).name in SECRET}
    assert len(secret) >= 3 and {p: oct(m) for p, m in secret.items() if m & 0o077} == {}
    run = [p for p in (".claude/settings.json", ".claude/statusline-command.sh", ".tmux.conf") if p in modes]
    run += [p for p in modes if p.startswith((".claude/skills", ".codex/skills"))]
    assert len(run) > 4 and not [p for p in run if modes[p] & 0o022], "what another program runs or obeys is for nobody else to write"
    kind, said = json.loads(person(umask, program=LOOKS).stdout)
    assert (kind, said) == ("adopt", [])


def test_folders_from_before_are_put_right_by_the_terminal_that_looks(person):
    """The listener that made them may run for days yet: 775 all the way down, as 2.5.0 left them on Ubuntu."""
    assert person(0o002, "host", "--name", "ann", "--keep").returncode == 0
    own = next(person.home.glob(".local/state/collab/repositories/*/agents/*/.collab"))
    (own / launch_cli.LAUNCHER_MARK).write_text(json.dumps({"session": (own / "current").read_text().strip()}))
    repo = own.parents[2]
    for path in (repo.parents[1], repo.parent, repo, repo / "agents", own.parent, own, own / "sessions"):
        path.chmod(0o775)
    assert json.loads(person(0o002, program=LOOKS).stdout) == ["adopt", []]
    assert {stat.S_IMODE(p.stat().st_mode) for p in (repo.parents[1], repo, repo / "agents", own.parent, own)} == {0o700}
    assert stat.S_IMODE((person.home / ".local" / "state").stat().st_mode) != 0o700 or os.umask(os.umask(0o022)) == 0o077


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.delenv("COLLAB_HOME", raising=False)
    monkeypatch.setenv("COLLAB_STATE_DIR", str(tmp_path / "state"))
    (tmp_path / "shop").mkdir()
    monkeypatch.chdir(tmp_path / "shop")
    repo = workspace.repository_dir(tmp_path / "shop")
    home = repo / "agents" / "k1" / ".collab"
    folder = private_dirs.private_folder(home / "sessions" / "s_0badc0de")
    (folder / "profile.json").write_text(json.dumps({"session_id": "s_0badc0de", "url": "http://127.0.0.1:1", "name": "ann", "host_name": "ann",
                                                     "token": "t", "home": str(home), "is_host": True}))
    return repo, home, folder


def _belongs_to_another(monkeypatch, *paths):
    """`lstat` says so of these alone; a test cannot give a file away."""
    real, theirs = os.lstat, {str(p) for p in paths}

    def lstat(path, *a, **kw):
        found = real(path, *a, **kw)
        return os.stat_result((*found[:4], found.st_uid + 1, *found[5:10])) if str(path) in theirs else found
    monkeypatch.setattr(os, "lstat", lstat)


def test_a_folder_that_is_another_users_is_neither_changed_nor_trusted_and_that_is_said(state, monkeypatch):
    """What was silence before: «no session yet» was all that anybody read."""
    repo, home, folder = state
    assert [row["session_id"] for row in workspace.find()] == ["s_0badc0de"] and workspace.refused() == []
    home.chmod(0o775)
    _belongs_to_another(monkeypatch, home)
    assert workspace.find() == [] and stat.S_IMODE(os.stat(home).st_mode) == 0o775
    said = []
    assert launch_cli.look_existing(said.append, as_launcher=True) == ("none", None)
    assert said == [f"collab: a session's folder is not trusted and not used: {home} – it belongs to another user of this machine"]


@pytest.mark.parametrize("what", ["the session's folder", "its record", "the agent's folder", "the home", "the folder of sessions"])
def test_what_somebody_planted_while_the_group_could_write_stays_out(state, monkeypatch, what):
    """Putting a folder right vouches for the folder and for nothing in it. What is planted has modes that nobody could object to: only its owner
    gives it away."""
    repo, home, folder = state
    planted = {"the session's folder": folder, "its record": folder / "profile.json", "the agent's folder": home.parent, "the home": home,
               "the folder of sessions": home / "sessions"}[what]
    for path in (repo, repo / "agents"):
        path.chmod(0o775)
    _belongs_to_another(monkeypatch, planted)
    assert workspace.find() == [] and stat.S_IMODE(repo.stat().st_mode) == 0o700
    assert what == "its record" or str(planted) in workspace.refused()[0]


def test_a_link_is_not_followed_to_change_what_it_leads_to(state, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o755)
    elsewhere.chmod(0o755)
    link = tmp_path / "home2" / ".collab"
    link.parent.mkdir()
    link.symlink_to(elsewhere)
    private_dirs.private_folder(link / "sessions" / "s_1")
    assert stat.S_IMODE(elsewhere.stat().st_mode) == 0o755 and stat.S_IMODE((elsewhere / "sessions").stat().st_mode) == 0o700


def test_nothing_above_ours_is_changed_nor_a_folder_that_a_person_named(tmp_path, monkeypatch):
    """`~/.config` is everybody's, and `COLLAB_CONFIG=~/dotfiles/collab.json` lies among other things."""
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    dotfiles.chmod(0o755)
    monkeypatch.setenv("COLLAB_CONFIG", str(dotfiles / "collab.json"))
    private_dirs.private_folder(dotfiles)
    private_dirs.private_folder(dotfiles / "peers")
    assert stat.S_IMODE(dotfiles.stat().st_mode) == 0o755 and stat.S_IMODE((dotfiles / "peers").stat().st_mode) == 0o700
    theirs = tmp_path / "sessions" / "spring"
    theirs.mkdir(parents=True)
    theirs.chmod(0o775)
    private_dirs.private_folder(theirs)
    assert stat.S_IMODE(theirs.stat().st_mode) == 0o775
    plain = private_dirs.private_folder(tmp_path / "downloads" / "today")
    assert plain.is_dir() and private_dirs.levels(plain) == []
    assert stat.S_IMODE(plain.stat().st_mode) == 0o700, "new, and made for something of ours: a copy of a session in a folder that somebody named"


def test_a_skill_copied_from_a_checkout_that_the_group_may_write_is_not_so_itself(tmp_path, monkeypatch):
    """A copy takes its modes from what it is of, and a checkout made under 0002 is 775 and 664."""
    from collab import skills
    source = tmp_path / "bundled" / "collab-x"
    source.mkdir(parents=True)
    (source / "SKILL.md").write_text("---\nname: collab-x\n---\n")
    source.chmod(0o775)
    (source / "SKILL.md").chmod(0o664)
    dest = tmp_path / "agents" / "skills" / "collab-x"
    dest.parent.mkdir(parents=True)
    skills.shutil.copytree(source, dest)
    assert stat.S_IMODE(dest.stat().st_mode) == 0o775
    skills.copied_for_another(dest)
    assert (stat.S_IMODE(dest.stat().st_mode), stat.S_IMODE((dest / "SKILL.md").stat().st_mode)) == (0o755, 0o644)
    text = Path(skills.__file__).read_text(encoding="utf-8")
    assert text.count("shutil.copytree(src, dest)") == text.count("copied_for_another(dest)") == 2


def test_no_place_makes_a_folder_of_ours_in_another_way():
    """The next `mkdir(parents=True)` would be right on this machine and wrong on Ubuntu. Those that are left are named, with why."""
    others = {"private_dirs.py": 5,
              "worker_runtime.py": 3, "client/hub_client.py": 1,                       # a scratch folder; where a person wants a download
              "client/onboard.py": 1, "client/takeover.py": 1, "consent.py": 1, "client/station_ipc.py": 1}     # one level, with its own check
    found = {}
    for path in sorted((SRC / "collab").rglob("*.py")):
        if n := len(re.findall(r"\.mkdir\(|os\.mkdir\(|makedirs\(", path.read_text(encoding="utf-8"))):
            found[str(path.relative_to(SRC / "collab"))] = n
    assert found == others
