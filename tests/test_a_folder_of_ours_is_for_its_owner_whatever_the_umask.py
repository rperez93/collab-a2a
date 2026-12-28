"""Every folder that collab makes for itself is 0700, whatever the umask, and a second terminal finds the session.

Ubuntu gives a person the umask 0002. Our folders were 775 there; the one that looks for a running session trusts no folder that others may
write to, and it said nothing: `collab` in a second terminal answered «no session yet» beside a team that ran, and offered to start
another. Nothing of it shows under 022, which every machine had that this was written and tested on (found on a clean Ubuntu 24.04, 2026-12-27).
"""
from __future__ import annotations

import json
import os
import re
import shutil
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
    # A NAME OF THEIR OWN FOR WHOEVER TYPES HERE. Each command below is a process of its own, and collab finds the session of a
    # command by the agent among its ancestors. Run by a coding agent, as this suite was while the file was written, that was the
    # same agent every time and the commands found one another's session. On GitHub's runners, and in any shell that no agent
    # started, there is none: `collab url` after `collab host` answered «no active collab session» out of another namespace, and
    # the walk of every command failed on all four Pythons in the file's first run there (2026-12-27). Named, they are one
    # person wherever the suite runs – as `conftest.py` names the agent of the tests that run in this process.
    env |= {"HOME": str(home), "PYTHONPATH": str(SRC), "COLLAB_NO_TUNNEL": "1", "COLLAB_NO_UPDATE_CHECK": "1", "COLLAB_NO_WORKER": "1",
            "COLLAB_AGENT_ID": "the-person-of-these-tests"}

    def types(umask, *words, program="import sys; from collab.cli import main; sys.exit(main())"):
        # IN THE FOLDER THAT THE TEST NAMED (`types.folder`), and not in the one of before: every layout below was typed beside the repository it is about.
        return subprocess.run([sys.executable, "-c", program, *words], cwd=types.folder, env=env, umask=umask, capture_output=True, text=True,
                              timeout=120, start_new_session=True)
    types.home, types.folder, types.env = home, folder, env
    yield types
    # EVERY SESSION THAT THERE IS, by the record it keeps, wherever its folders are. Looked for where the state is by default, those of a test that puts
    # it elsewhere were missed: a hub and a listener stayed behind for each, for days, where no agent was above the test to be known by.
    # A GUEST'S TOO, which has no record of a hub: its listener stayed behind.
    sessions = {kept.parent for name in ("hub.json", "profile.json") for kept in tmp_path.rglob(f"sessions/*/{name}")}
    for home_ in {one.parents[1] for one in sessions}:
        for words in (("daemon", "stop"), ("kill",)):               # the listener first: it brings back a hub that is gone
            subprocess.run([sys.executable, "-c", "import sys; from collab.cli import main; sys.exit(main())", *words], cwd=types.folder,
                           env={**env, "COLLAB_HOME": str(home_)}, capture_output=True, timeout=60)
    left = {f"{file.name} {pid}" for one in sessions for file in (one / "hub.json", one / "daemon.pid") if (pid := _pid(file)) and _ours(pid, tmp_path)}
    until = time.monotonic() + 20
    while left and time.monotonic() < until:
        time.sleep(0.1)
        left = {one for one in left if _ours(int(one.split()[1]), tmp_path)}
    assert not left, "still running after the test that started them"


def _pid(file):
    """Of a hub's record, or of a listener's file: its number, and in the next line when that process began. Read as one, no listener was ever seen here."""
    try:
        said = json.loads(file.read_text() if file.suffix == ".json" else file.read_text().partition("\n")[0])
    except (OSError, ValueError):
        return 0
    said = said.get("pid") if isinstance(said, dict) else said
    return said if type(said) is int else 0


def _ours(pid, top):
    """Does it run, and in a folder of this test's: a number is used again."""
    try:
        return os.readlink(f"/proc/{pid}/cwd").startswith(str(top)) and Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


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


def _folders(top):
    return {str(p.relative_to(top)): stat.S_IMODE(p.stat().st_mode) for p in (top, *top.rglob("*")) if p.is_dir() and not p.is_symlink()}


def _shop(top, where):
    """A person's folders as they had them, of names that collab uses too, and a repository in one."""
    for one in (".config/other", ".local/state/other", "peers-of-mine", "sessions/spring", "sessions/s_0123abcd/notes", "themes/blue", "learnings/french", "stations/old", "kinds/of/tea",
                "repositories/mine", "agents/x", where):
        (top / one).mkdir(parents=True, exist_ok=True)
    for one in sorted(top.rglob("*")):
        one.chmod(0o755 if len(str(one)) % 2 else 0o775)
    top.chmod(0o755)
    subprocess.run(["git", "init", "-q", str(top / where)], check=True)
    return top / where


#: (where the repository is, the variables, folders that are collab's because their person said so)
LAYOUTS = {
    "a config FILE in the home, a home in the repository": ("projects/shop", {"COLLAB_CONFIG": "collab.json", "COLLAB_HOME": "projects/shop/.collab"}, []),
    "a config file in a folder of its own, a home outside": ("projects/shop", {"COLLAB_CONFIG": "dotfiles/collab/c.json", "COLLAB_HOME": "states/mine"}, []),
    "the state in the home, which is the container's one folder": ("shop", {"COLLAB_STATE_DIR": ".", "COLLAB_HOME": "shop/.collab"}, []),
    "the state in the home, and no home named": ("shop", {"COLLAB_STATE_DIR": "."}, []),
    "a repository under a folder called .collab-demo": (".collab-demo/team/shop", {"COLLAB_HOME": ".collab-demo/team/shop/.collab"}, []),
    "a .collab that is a link to another place": ("projects/shop", {"COLLAB_HOME": "projects/shop/.collab"}, ["elsewhere/deep/state"]),
    "nothing named at all": ("projects/shop", {}, []),
}


@pytest.mark.parametrize("umask", [0o002, 0o022])
@pytest.mark.parametrize("layout", LAYOUTS)
def test_no_folder_that_a_person_made_has_another_mode_afterwards(person, umask, layout):
    """An independent read found `~/projects` closed to those it was shared with, by one `collab host` with COLLAB_CONFIG=~/collab.json: all of a home lies
    «below» such a folder. Whatever was there before keeps its mode, a name that collab uses too or not; what the two commands made is closed."""
    where, named, theirs = LAYOUTS[layout]
    top = person.home
    person.folder = _shop(top, where)
    if theirs:
        (top / theirs[0]).mkdir(parents=True, mode=0o755)
        (person.folder / ".collab").symlink_to(top / theirs[0])
    person.env |= {k: str(top / v) for k, v in named.items()}
    before = _folders(top)
    done = person(umask, "host", "--name", "ann", "--keep")
    assert done.returncode == 0, done.stdout + done.stderr
    person(umask, "status")
    person(umask, "learn", "add", "one fact")
    after = _folders(top)
    changed = {p: (oct(m), oct(after[p])) for p, m in before.items() if after.get(p) != m and p not in theirs}
    assert changed == {}
    made = {p: oct(m) for p, m in after.items() if p not in before and ("sessions" in p or "repositories" in p or "kinds" in p) and m != 0o700}
    assert len(after) > len(before) + 3 and made == {}


def test_the_folder_called_config_may_be_one_that_a_person_has(person):
    """COLLAB_CONFIG that names a FOLDER is a mistake; it changes nothing there."""
    person.folder = _shop(person.home, "projects/shop")
    person.env["COLLAB_CONFIG"] = str(person.home / "projects")
    before = _folders(person.home)
    person(0o002, "host", "--name", "ann", "--keep")
    person(0o002, "status")
    after = _folders(person.home)
    assert {p: m for p, m in before.items() if after[p] != m} == {}


def test_a_store_of_learnings_that_a_team_shares_stays_shared(person):
    """The team's folder is setgid and 2775; what collab makes in it is for the team too."""
    team = person.home / "team" / "learnings"
    team.mkdir(parents=True)
    team.chmod(0o2775)
    assert person(0o002, "config", "learnings_dir", str(team)).returncode == 0
    assert person(0o002, "host", "--name", "ann", "--keep").returncode == 0
    person.env["COLLAB_HOME"] = str(next(person.home.glob(".local/state/collab/repositories/*/agents/*/.collab")))
    done = person(0o002, "learn", "add", "one fact")
    assert done.returncode == 0, done.stdout + done.stderr
    until = time.monotonic() + 40                          # the listener writes it down
    while not list(team.rglob("*.md")) and time.monotonic() < until:
        time.sleep(0.2)
    made = {p: stat.S_IMODE(p.stat().st_mode) for p in team.rglob("*") if p.is_dir()}
    assert made and all(m & 0o070 == 0o070 for m in made.values()) and stat.S_IMODE(team.stat().st_mode) == 0o2775


def test_a_folder_missing_above_ours_is_made_as_its_person_would_have_it(tmp_path, monkeypatch):
    """`COLLAB_HOME=~/projects/new/.collab` before `~/projects/new` is there: the project is theirs to share, also below a config FILE in the home and below
    a folder that is called .collab-demo."""
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "collab.json"))
    (tmp_path / ".collab-demo").mkdir()
    old = os.umask(0o022)
    try:
        for project in (tmp_path / "projects" / "new", tmp_path / ".collab-demo" / "team" / "new"):
            private_dirs.private_folder(project / ".collab" / "sessions" / "s_0123abcd")
            assert [stat.S_IMODE(p.stat().st_mode) for p in (project.parent, project)] == [0o755, 0o755]
            assert [stat.S_IMODE(p.stat().st_mode) for p in (project / ".collab", project / ".collab" / "sessions")] == [0o700, 0o700]
        plain = tmp_path / "notes" / "of" / "mine"
        private_dirs.folder_a_person_named(plain)
        assert stat.S_IMODE(plain.stat().st_mode) == 0o755
        private_dirs.private_folder(tmp_path / "themes" / "mine")
        assert [stat.S_IMODE(p.stat().st_mode) for p in (tmp_path / "themes", tmp_path / "themes" / "mine")] == [0o700, 0o700]
    finally:
        os.umask(old)


def test_the_rule_is_a_list_and_asked_by_the_one_that_changes(tmp_path, monkeypatch):
    """No caller has to remember it: `tighten` refuses whatever is not on it."""
    monkeypatch.setenv("COLLAB_STATE_DIR", str(tmp_path))
    repo = tmp_path / "repositories" / ("a" * 64)
    ours = [repo, repo / "agents", repo / "agents" / "k", repo / "agents" / "k" / ".collab", repo / "agents" / "k" / ".collab" / "sessions",
            repo / "agents" / "k" / ".collab" / "sessions" / "s_0123abcd"]
    not_ours = [tmp_path, tmp_path / "repositories", tmp_path / "repositories" / "mine", repo / "src", repo / "agents" / "k" / "notes", repo / "agents" / "k" / ".collab" / "mine",
                repo / "agents" / "k" / ".collab" / "sessions" / "spring", ours[-1] / "files", tmp_path / ".collab", tmp_path / "sessions" / "s_0123abcd", tmp_path / "peers"]
    for one in (*ours, *not_ours):
        one.mkdir(parents=True, exist_ok=True)
    for one in (*ours, *not_ours):
        one.chmod(0o775)
    assert [private_dirs.tighten(one) for one in ours] == [True] * len(ours) and {stat.S_IMODE(p.stat().st_mode) for p in ours} == {0o700}
    assert [private_dirs.tighten(one) for one in not_ours] == [False] * len(not_ours) and {stat.S_IMODE(p.stat().st_mode) for p in not_ours} == {0o775}


def test_an_installation_from_before_is_closed_by_the_next_command_which_says_so(person):
    """`config.json` can name a command that collab runs, and an update alone left its folder open: `status`, `who` and `config` all did."""
    ours = [person.home / ".config" / "collab", person.home / ".local" / "state" / "collab"]
    for one in ours:
        one.mkdir(parents=True)
        one.chmod(0o775)
    said = person(0o002, "who").stderr
    assert {stat.S_IMODE(p.stat().st_mode) for p in ours} == {0o700} and all(f"{p} was open to others of this machine (0775); it is for you alone now (0700)" in said for p in ours)
    assert "for you alone" not in person(0o002, "who").stderr
    ours[0].chmod(0o775)
    drawn = person(0o002, "statusline", "render")
    assert stat.S_IMODE(ours[0].stat().st_mode) == 0o700 and "for you alone" not in drawn.stdout + drawn.stderr


@pytest.mark.parametrize("which", ["the home", "the folder above it", "its sessions"])
def test_a_home_that_somebody_else_put_there_is_nobodys_session(state, monkeypatch, which):
    """`collab status` showed it as the person's own, address and all; the finder alone had refused it."""
    from collab import config
    home = config.collab_home()
    private_dirs.private_folder(home / "sessions")
    assert config.collab_home() == home
    planted = {"the home": home, "the folder above it": home.parent, "its sessions": home / "sessions"}[which]
    _belongs_to_another(monkeypatch, planted)
    with pytest.raises(config.HomeSelectionError, match="belongs to another user"):
        config.collab_home()
    with pytest.raises(PermissionError, match="nothing of yours is put there"):
        private_dirs._DONE.clear()
        private_dirs.private_folder(home / "sessions" / "s_0123abcd")
    monkeypatch.setattr(private_dirs, "_writes_anywhere", lambda: True)
    assert config.collab_home() == home, "root looks after other people's"


def test_whose_the_state_root_is_is_asked_as_well(state, monkeypatch):
    repo, home, folder = state
    for above in (repo.parent, repo.parent.parent):
        with monkeypatch.context() as patched:
            _belongs_to_another(patched, above)
            assert workspace.find() == [] and str(above) in workspace.refused()[0]
    assert workspace.find()


def test_where_nothing_can_be_closed_it_is_said_and_what_was_asked_for_is_done(state, tmp_path, monkeypatch):
    """A Windows drive under WSL refuses every `chmod`: the skills were not installed there at all. And a folder of ours that stays open is not trusted."""
    repo, home, folder = state
    home.chmod(0o775)

    def refuses(path, *a, **kw):
        raise PermissionError(1, "Operation not permitted", str(path))
    monkeypatch.setattr(os, "chmod", refuses)
    old = os.umask(0o002)
    try:
        there = private_dirs.folder_for_another(tmp_path / "agent" / "skills")
        private_dirs.write_as_owner(there / "a.sh", "x")
        private_dirs.copied_for_another(there)
    finally:
        os.umask(old)
    assert (there / "a.sh").read_text() == "x"
    assert workspace.find() == [] and workspace.refused() == [f"a session's folder is not trusted and not used: {home} – other users may write to it"]


def test_the_mode_of_a_persons_own_settings_is_theirs(tmp_path):
    """`settings.json` and `tmux.conf` that are there keep it, open or closed; one that we make is for nobody else to write."""
    for mode in (0o600, 0o664, 0o755):
        theirs = tmp_path / f"{mode:o}.conf"
        theirs.write_text("a")
        theirs.chmod(mode)
        private_dirs.write_as_owner(theirs, "b")
        assert (theirs.read_text(), stat.S_IMODE(theirs.stat().st_mode)) == ("b", mode)


def test_a_folder_that_was_removed_meanwhile_is_made_again(state):
    """What was put right is remembered by its name for a process's life, and a listener lives for days."""
    repo, home, folder = state
    one = private_dirs.private_folder(home / "sessions" / "s_0123abcd")
    one.rmdir()
    assert stat.S_IMODE(private_dirs.private_folder(one).stat().st_mode) == 0o700


def test_a_link_in_the_place_of_the_config_folder_is_followed_to_that_folder_alone(person):
    """People keep `~/.config/collab` on another disk. What it leads to holds the same things; the folder above that is theirs."""
    there = person.home / "disk" / "mine" / "collab"
    there.mkdir(parents=True)
    for one in (there, there.parent, there.parent.parent):
        one.chmod(0o775)
    (person.home / ".config").mkdir()
    (person.home / ".config" / "collab").symlink_to(there)
    said = person(0o002, "who").stderr
    assert f"which is {there}, was open to others" in said
    assert [stat.S_IMODE(p.stat().st_mode) for p in (there, there.parent, there.parent.parent)] == [0o700, 0o775, 0o775]


def test_the_skills_are_installed_where_no_mode_can_be_changed_and_it_is_said_once(person):
    """A Windows drive under WSL without `metadata`: `chmod` is refused below the agent's folder. Twelve skills were linked by 2.5.0, and none by the first form of this."""
    refusing = ("import errno, os, sys\nreal = os.chmod\n"
                "def chmod(path, mode, **k):\n"
                "    if '/.claude' in str(path): raise PermissionError(errno.EPERM, 'Operation not permitted', str(path))\n"
                "    return real(path, mode, **k)\n"
                "os.chmod = chmod\nfrom collab.cli import main\nsys.exit(main())")
    done = person(0o002, "skills", "install", "--agent", "claude-code", program=refusing)
    linked = list((person.home / ".claude" / "skills").glob("collab-*"))
    assert done.returncode == 0 and len(linked) == 12 and "linked 12 skills" in done.stdout, done.stdout + done.stderr
    assert done.stderr.count("could not make") == 1
    shutil.rmtree(person.home / ".claude" / "skills")
    again = person(0o002, "skills", "install", "--agent", "claude-code", program=refusing)
    assert again.returncode == 0 and "linked 12 skills" in again.stdout and "could not make" not in again.stderr


MALLORY = """
import os, subprocess, sys
top, py, shop = sys.argv[1:4]
state = os.path.join(top, ".local/state/collab")
def me(*words):
    done = subprocess.run(["setpriv", "--bounding-set=-all", "--inh-caps=-all", py, "-c", "import sys; from collab.cli import main; sys.exit(main())", *words],
                          cwd=shop, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    return done.returncode, done.stdout + done.stderr
assert me("host", "--name", "ann", "--keep")[0] == 0
home = next(os.path.join(d, ".collab") for d, below, _ in os.walk(state) if ".collab" in below)
session = next(e.path for e in os.scandir(os.path.join(home, "sessions")) if e.name.startswith("s_"))
assert me("status")[0] == 0
places = [session, os.path.join(home, "sessions"), home]
while places[-1] != state:
    places.append(os.path.dirname(places[-1]))
for one in places:
    os.chown(one, 1, 0); os.chmod(one, 0o775)
    for words in (("status",), ()) if one != session else (("status",),):     # nobody can put one in a `.collab` that was always closed
        code, said = me(*words)
        shown = "Traceback" in said or "another user" not in said
        print("BAD" if shown else "held", words, one[len(state):][-30:], code, said[-300:] if shown else "")
    os.chown(one, 0, 0); os.chmod(one, 0o700)
me("kill")
"""


@pytest.mark.skipif(not all(shutil.which(x) for x in ("unshare", "setpriv")), reason="no user namespaces")
def test_with_a_real_second_user_no_command_takes_their_folder_for_ones_own(person, tmp_path):
    """Uid 1 of a user namespace: each folder from the state's root down to the session, given to them in turn. `status` and the overview say whose it is, with no traceback."""
    inside = ["unshare", "--user", "--map-root-user", "--map-auto"]
    if subprocess.run([*inside, "true"], capture_output=True).returncode:
        pytest.skip("this machine gives no subordinate ids")
    done = subprocess.run([*inside, sys.executable, "-c", MALLORY, str(person.home), sys.executable, str(person.folder)], env=person.env, capture_output=True, text=True, timeout=280)
    lines = done.stdout.splitlines()
    assert done.returncode == 0 and len(lines) == 15, done.stdout + done.stderr
    assert [x for x in lines if not x.startswith("held")] == []


#: Every entry that looks for the current home, and has to say whose it is; the word after `|` stands for the session's link or id.
SAYS_WHOSE = """
(nothing)
status
who
whoami
resume
resume |id
sessions
join |link
join --local
host
start
bring hello
kill
kill --all
url
watch
dashboard
dashboard --json
daemon start
daemon stop
daemon status
check
wake show
wake set --yes
wake off
name bob
color #00cccc
config color #00cccc
send hi
recv
listen
learn list
learn add x
task list
project list
rooms
file list
stats
worker status
worker stats
remind show
mode
pause because
ask why
feedback slow --last
issue draft
standby status
handoff bob
capacity
compact
new
activity
working x
idle
lock
remote targets
intake list
intake new x
dispute list
goal show
logs
held
thread list
again
unpause
batch status
kick bob
who-can x
inquire presence --to bob
consent keys
reasoning
remote-launch show
"""
#: These answer without it, or draw in another program: they end well and say nothing of it.
ENDS_WELL = """
statusline render
statusline status
statusline install --agent claude-code
statusline install --agent tmux
skills install
skills status
config
config color
name
color
discover
rules
theme
panel list
agent list
update --check
"""


def test_every_command_says_whose_the_home_is_and_none_ends_in_a_traceback(person):
    """Two entries ended in a traceback where the home was another user's: the bare command, and `collab name bob`. All of them, through `cli.main`."""
    from concurrent.futures import ThreadPoolExecutor
    assert person(0o022, "host", "--name", "ann", "--keep").returncode == 0
    home = next(person.home.glob(".local/state/collab/repositories/*/agents/*/.collab"))
    sid = (home / "current").read_text().strip()
    link = re.search(r"http\S+", person(0o022, "url").stdout)[0].strip("'")
    theirs = ("import os, sys\nreal = os.lstat\n"
              "def lstat(path, *a, **kw):\n"
              "    f = real(path, *a, **kw)\n"
              f"    return os.stat_result((*f[:4], f.st_uid + 1, *f[5:10])) if str(path) == {str(home)!r} else f\n"
              "os.lstat = lstat\nfrom collab.cli import main\nsys.exit(main())")

    def ends(line):
        words = [] if line == "(nothing)" else [{"|id": sid, "|link": link}.get(w, w) for w in line.split()]
        done = subprocess.run([sys.executable, "-c", theirs, *words], cwd=person.folder, env=person.env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
        return line, done.returncode, done.stdout + done.stderr
    with ThreadPoolExecutor(6) as pool:
        say, well = (list(pool.map(ends, text.strip().splitlines())) for text in (SAYS_WHOSE, ENDS_WELL))
    # WITH WHAT AN AGENT'S PROGRAM REALLY SENDS IT: the figures are put away first, and whose they are is asked there.
    for sent in ({"session_id": "x", "hook_event_name": "Status", "model": {"id": "m", "display_name": "M"}, "cost": {"total_cost_usd": 1}, "context_window": {"used_percentage": 5}},
                 {"conversation_id": "c-1", "product": "antigravity", "model": {"id": "gemini-4-hydrogen"}, "quota": {"used_percentage": 5}}):
        for words in (["render"], ["render", "--json"]):
            drawn = subprocess.run([sys.executable, "-c", theirs, "statusline", *words], cwd=person.folder, env=person.env, capture_output=True, text=True, timeout=60,
                                   input=json.dumps({**sent, "cwd": str(person.folder), "workspace": {"current_dir": str(person.folder)}}))
            assert drawn.returncode == 0 and "Traceback" not in drawn.stdout + drawn.stderr, drawn.stderr[-600:]
    whose = f"{home} belongs to another user of this machine"
    assert [(line, code, said[-200:]) for line, code, said in say if "Traceback" in said or whose not in said or code != 1] == []
    assert [(line, code, said[-200:]) for line, code, said in well if "Traceback" in said or code != 0] == []


def test_neither_the_status_line_nor_the_dashboard_ends_where_whose_home_it_is_cannot_be_told(tmp_path, monkeypatch, capsys):
    """Both ask it on a way of their own, for the figures that a prompt brings and before a message is sent; there the error would be a traceback in every prompt,
    and the end of the dashboard with the draft in it."""
    from collab import config
    from collab.client import composer
    from collab.statusline import render

    def cannot(*a, **kw):
        raise config.HomeSelectionError("it belongs to another user of this machine")
    monkeypatch.delenv("COLLAB_HOME", raising=False)
    for name in ("claimed_home", "process_owned_home", "_own_profile"):
        monkeypatch.setattr(render, name, cannot)
    for sent in ({"session_id": "x", "cost": {"total_cost_usd": 1}}, {"conversation_id": "c-1", "product": "antigravity"}):
        monkeypatch.setattr(render, "_read_stdin_if_ready", lambda sent=sent: json.dumps({**sent, "cwd": str(tmp_path)}))
        for words in ([], ["--json"]):
            assert render._main(words) == 0
    monkeypatch.setattr(config, "bound_home", cannot)
    assert isinstance(composer._stranger(), str)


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


def test_the_status_lines_guard_opens_no_settings_folder_and_imports_nothing_for_it(person):
    """A status line may be the first of collab's on a machine. Its guard makes the folder for its log before anything of collab's is imported: an import that
    hangs is what it is for."""
    done = person(0o002, program="import sys; from collab.statusline import watchdog; print(watchdog.arm(30)); watchdog.disarm()\n"
                                 "print(sorted(m for m in sys.modules if m.startswith('collab')))")
    assert done.stdout.splitlines() == ["True", "['collab', 'collab.statusline', 'collab.statusline.watchdog']"], done.stdout + done.stderr[-500:]
    folder = person.home / ".config" / "collab"
    assert list(folder.iterdir()) and stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_the_mark_of_the_first_run_opens_no_settings_folder(tmp_path, monkeypatch):
    """The first command after an update across a major leaves a mark beside the settings, and made that folder for it: 0775 under 0002."""
    from collab import config, first_run
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("COLLAB_CONFIG", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.delenv("COLLAB_FIRST_RUN", raising=False)       # the suite has it off
    where = config.global_config_path().parent
    assert not where.exists() and where.is_relative_to(tmp_path), where
    before = os.umask(0o002)
    try:
        first_run.notice("status")
    finally:
        os.umask(before)
    assert (where / first_run.MARK).exists() and where.stat().st_mode & 0o777 == 0o700, oct(where.stat().st_mode)


def test_the_mark_of_a_first_run_closes_no_folder_that_a_person_named(person):
    """With COLLAB_CONFIG in it the folder may hold anything of theirs, and be shared."""
    shared = person.home / "shared"
    shared.mkdir()
    shared.chmod(0o775)
    person.env["COLLAB_CONFIG"] = str(shared / "collab.json")
    person(0o002, "resume")
    assert (shared / "first-run.json").exists() and stat.S_IMODE(shared.stat().st_mode) == 0o775


def test_no_place_makes_a_folder_of_ours_in_another_way():
    """The next `mkdir(parents=True)` would be right on this machine and wrong on Ubuntu. Those that are left are named, with why."""
    others = {"private_dirs.py": 6,
              "worker_runtime.py": 3, "client/hub_client.py": 1,                       # a scratch folder; where a person wants a download
              "cli.py": 1, "client/onboard.py": 1, "client/takeover.py": 1, "consent.py": 1, "client/station_ipc.py": 1,     # one level, with its own check
              "statusline/watchdog.py": 2}                  # before anything of collab's may be imported; 0700, held above
    found = {}
    for path in sorted((SRC / "collab").rglob("*.py")):
        if n := len(re.findall(r"\.mkdir\(|os\.mkdir\(|makedirs\(", path.read_text(encoding="utf-8"))):
            found[str(path.relative_to(SRC / "collab"))] = n
    assert found == others
