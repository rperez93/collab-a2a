"""Every file that collab makes is 0600 by its own mode, and one from before is closed once.

Messages, the roster, logs and what was sent as a file were 0644, and 0664 under Ubuntu's umask, in 2.5.1 as in all before it: only the 0700
folder above kept others out. A folder that somebody opens, a copy of a home or a backup that keeps the modes, and they lay open (found 2026-12-27).

ONE PLACE makes them, `private_dirs`; whatever makes a file in another way is named here with its reason.
"""
from __future__ import annotations

import ast
import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from collab import logcap, private_dirs
from majors import trees  # noqa: F401  (fixture)
from test_a_folder_of_ours_is_for_its_owner_whatever_the_umask import person  # noqa: F401  (fixture)
from test_a_planned_handoff_loses_nothing import world  # noqa: F401  (fixture)

SRC = Path(private_dirs.__file__).parent


def _open(top):
    """What `find TOP -type f -perm /077` lists."""
    return {str(p.relative_to(top)): oct(stat.S_IMODE(p.stat().st_mode)) for p in Path(top).rglob("*")
            if p.is_file() and not p.is_symlink() and p.stat().st_mode & 0o077}


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


# --- every place in the source ------------------------------------------------------------------

THEIRS = "another program's file, or a person's own"
ASKED = "at the place that a person asked for"
INSIDE = "in a temporary folder of 0700, which goes with it"
THERE = "a file that is there: it makes none"
#: (file, function): why it needs none of the four.
NAMED = {
    ("cli.py", "main"): "/dev/null, for what a closed pipe did not take",
    ("client/hub_client.py", "download_file"): ASKED, ("feedback_cli.py", "run"): ASKED, ("log_export.py", "run"): ASKED,
    ("client/onboard.py", "_takes"): "blanks, to see whether the disk has room", ("client/settings_tui.py", "run"): "/dev/null",
    ("client/standby.py", "_install"): THERE, ("server/ordered.py", "for_voters"): THERE,
    ("server/replica.py", "clear_free_pages"): THERE, ("statusline/watchdog.py", "_drop_a_finished_run"): THERE,
    ("statusline/watchdog.py", "arm"): "0600 by its own opener: the guard imports nothing of collab's",
    ("logcap.py", "_made_new"): "the older part of a log, with the mode of the log, which is 0600",
    ("server/ordered.py", "_tables_after"): INSIDE, ("setting_edit.py", "edit_text"): INSIDE, ("update.py", "apply_update"): INSIDE,
    ("worker_runtime.py", "_agy_agent"): INSIDE, ("worker_runtime.py", "_prepare"): INSIDE,
    ("skills.py", "install_shared"): THEIRS, ("skills.py", "_install_locked"): THEIRS, ("skills.py", "_install_instructions"): THEIRS, ("skills.py", "_uninstall_instructions"): THEIRS,
    ("skills.py", "_install_skills_dir"): THEIRS, ("skills.py", "_drop_legacy_block"): THEIRS, ("statusline/install.py", "_backup"): THEIRS,
    ("private_dirs.py", "write_as_owner"): THEIRS, ("private_dirs.py", "private_open"): "the one place",
    ("server/local_tls.py", "_read_record"): "for reading: its flags are worked out a line above", ("consent.py", "request"): "a terminal",
    # AN `open` THAT IS NO FILE'S: an address, a member of a zip, a page, an agent.
    ("client/light_http.py", "opened"): "an address", ("update.py", "get"): "an address", ("client/thread_binding.py", "member"): "out of a zip, to read it",
    ("client/passkey.py", "open"): "a page", ("client/station.py", "_open"): "an agent",
}
#: How many there are in one function, where it is not one.
SEVERAL = {("statusline/watchdog.py", "arm"): 2, ("worker_runtime.py", "_prepare"): 4, ("skills.py", "_install_locked"): 3,
           ("skills.py", "_install_skills_dir"): 2, ("client/station.py", "_open"): 2}


BESIDE = "directly in a folder that COLLAB_CONFIG or COLLAB_STATE_DIR names: closed, it would stop the second of two users who named one folder. It holds nobody's words"
#: (file, function) -> (the file it makes, why it has the umask's mode where a person named the place). In collab's own two folders all of them are 0600.
OPEN_WHERE_A_PERSON_SAID = {
    ("config.py", "settings_lock"): ("config.json.lock", BESIDE), ("first_run.py", "notice"): ("first-run.json", BESIDE), ("update.py", "_write_cache"): ("update-check.json", BESIDE),
    ("client/paid_turn.py", "_lock"): ("reasoning-turn.lock", BESIDE), ("statusline/watchdog.py", "arm"): ("statusline-hang.log", BESIDE),
    ("learnings.py", "_write_atomically"): ("learnings", "a store that a team shares, by `learnings_dir`"), ("cli.py", "cmd_issue"): ("the draft", ASKED),
}


MAKERS = frozenset({"open", "ZipFile", "connect", "write_text", "write_bytes", "touch", "TimedRotatingFileHandler", "RotatingFileHandler", "FileHandler",
                    "copy", "copy2", "copyfile", "copytree", "move", "basicConfig"})


def _calls():
    """(file, the function around it, the node) for every call and every text in the source."""
    for path in sorted(SRC.rglob("*.py")):
        here = str(path.relative_to(SRC))

        def below(node, inside):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.Call, ast.Constant, ast.ImportFrom)):
                    yield here, inside, child
                yield from below(child, child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else inside)
        yield from below(ast.parse(path.read_text(encoding="utf-8")), "")


def _makes_a_file(node):
    """Whether this call can make a file with the umask's mode, or may, for all that is written here.

    WHAT IT CANNOT SEE: a way of writing under another name (`w = Path.write_text`, `getattr(os, "open")`), a mode or a path worked out elsewhere for a method that
    is not called `open`, and what ANOTHER PROGRAM makes for us (git, tar, tmux, an agent's CLI), which has the umask of the process."""
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and node.value.lstrip().lower().startswith("vacuum into")
    last = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
    if last not in MAKERS:
        return False                                        # most of some ten thousand calls: they are not written out
    name, text = ast.unparse(node.func), ast.unparse(node)
    if name == "os.open":
        given = node.args[2] if len(node.args) > 2 else None
        return "O_RDONLY" not in text and not (isinstance(given, ast.Constant) and not given.value & 0o077) or "O_CREAT" in text and given is None

    def may_write(place):
        if any(k.arg is None for k in node.keywords):
            return True                                     # `**how`
        given = next((k.value for k in node.keywords if k.arg == "mode"), node.args[place] if len(node.args) > place else None)
        return given is not None and (not isinstance(given, ast.Constant) or bool(set(str(given.value)) & set("wax+")))
    if name in ("open", "io.open", "codecs.open", "gzip.open", "bz2.open", "lzma.open", "tarfile.open", "zipfile.ZipFile", "ZipFile"):
        return may_write(1) and not ast.unparse(node.args[0]).startswith("os.open(")
    if last == "open" and isinstance(node.func, ast.Attribute):
        # A PATH'S: its mode in so many letters, or by a name. What else has an `open` and is given a name is in NAMED.
        first = node.args[0] if node.args else None
        return may_write(0) and (first is None or isinstance(first, ast.Name) or isinstance(first, ast.Constant) and len(str(first.value)) < 4)
    if last == "connect" and "sqlite3" in name:
        return "private_db(" not in text and "(to_read(" not in text and "mode=ro" not in text and "mode='ro'" not in text and "mode=rw'" not in text
    if last == "touch":
        return not any(k.arg == "mode" and isinstance(k.value, ast.Constant) and not k.value.value & 0o077 for k in node.keywords)
    return last in ("write_text", "write_bytes", "TimedRotatingFileHandler", "RotatingFileHandler", "FileHandler") or (
        name.startswith("shutil.") and last in ("copy", "copy2", "copyfile", "copytree", "move")) or last == "basicConfig" and any(k.arg in ("filename", None) for k in node.keywords)


def test_every_place_that_can_make_a_file_goes_through_the_one_or_is_named():
    """The next `write_text` would be right on this machine, in the folder it is written in, and open in a copy of it. AND NO MORE OF THEM in a function that is named
    than it is named for: the second one there has a reason of its own or none."""
    found, under_other_names = {}, []
    for here, inside, node in _calls():
        if isinstance(node, ast.ImportFrom):
            if node.module in ("shutil", "sqlite3", "codecs", "zipfile", "tarfile", "gzip") or node.module in ("os", "io") and any(a.name in ("open", "fdopen") for a in node.names):
                under_other_names.append(f"{here}:{node.lineno} from {node.module} import {', '.join(a.name for a in node.names)}")
        elif _makes_a_file(node):
            found.setdefault((here, inside), []).append(f"{here}:{node.lineno} {ast.unparse(node)[:100]}")
    assert under_other_names == [], "called by its module's name, this test sees it"
    assert {k: v for k, v in found.items() if k not in NAMED} == {}, "through `private_dirs`, or into NAMED with its reason"
    assert {k: len(found.get(k, ())) for k in NAMED} == {k: SEVERAL.get(k, 1) for k in NAMED}, "more or fewer than are named"


def test_what_stays_open_in_a_place_that_a_person_named_is_a_list_and_grows_by_nobodys_oversight():
    """One more here is somebody's decision, with its reason: a file with words in it would lie open in a folder that others read."""
    found = set()
    for here, inside, node in _calls():
        if isinstance(node, ast.Call):
            last = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if last in ("open_a_person_named", "text_a_person_named") or last == "open" and any(isinstance(n, ast.Constant) and n.value == 0o666 and type(n.value) is int for n in ast.walk(node)):
                found.add((here, inside))
    assert found - {("private_dirs.py", "text_a_person_named")} == set(OPEN_WHERE_A_PERSON_SAID)


# --- by the commands themselves -----------------------------------------------------------------

@pytest.mark.parametrize("umask", [0o002, 0o022])
def test_after_a_days_work_nothing_of_ours_is_open_to_others(person, umask):  # noqa: F811
    """A host and a guest: a message, a file, a private room's task, a learning, a mark, the settings, the export of the logs, and the logs that all of it leaves."""
    person.env["COLLAB_AGENT_ID"] = "ann"
    done = person(umask, "host", "--name", "ann", "--keep")
    assert done.returncode == 0, done.stdout + done.stderr
    session = next(person.home.rglob("profile.json")).parent.name
    (person.folder / "a.txt").write_text("words")
    (person.folder / "a.txt").chmod(0o664)
    person.env["COLLAB_AGENT_ID"] = "bob"
    assert person(umask, "join", "--local", session, "--name", "bob", "--keep").returncode == 0
    person.env["COLLAB_AGENT_ID"] = "ann"
    for words in (("send", "--to", "bob", "between us"), ("file", "send", "a.txt", "--to", "bob"), ("rooms", "--create", "ours", "--private"),
                  ("task", "propose", "what nobody else is to read", "--room", "ours"), ("learn", "add", "one fact"), ("feedback", "slow", "--last", "--note", "my words"),
                  ("config", "participant_refresh_interval", "5", "--machine"), ("working", "on it"), ("statusline", "render"), ("issue",), ("stats",), ("who",)):
        person(umask, *words)
    person.env["COLLAB_AGENT_ID"] = "bob"
    person(umask, "recv")
    time.sleep(4)                                           # a beat, and what it writes
    kept = [p for p in person.home.rglob("*") if p.is_file() and (".local/state/collab" in str(p) or ".config/collab" in str(p))]
    names = {p.name for p in kept}
    assert {"hub.db", "inbox.db", "inbox.jsonl", "snapshot.json", "status.json", "daemon.log", "hub.log", "profile.json", "config.json"} <= names and len(kept) > 40, sorted(names)
    assert any(p.parent.name == "files" for p in kept), "or the file was not kept, and this shows nothing"
    assert _open(person.home / ".local" / "state" / "collab") == {} and _open(person.home / ".config" / "collab") == {}
    before = os.umask(umask)
    try:
        assert _mode(person.folder / "a.txt") == 0o664, "a person's own file"
    finally:
        os.umask(before)


def test_after_a_handoff_neither_host_has_a_file_open_to_others(world, tmp_path):  # noqa: F811
    """The copy of the session, the grant, the keys, and what the new host's hub makes of it, by processes of their own."""
    before = os.umask(0o002)
    try:
        world.standby()
        world.member_knows_the_way()
        assert world.say("cal", "before")
        assert world.run("alice", "handoff", "bob") == 0
        assert world.say("bob", "from the new host", base=world.new)
        mine = world.bob.dir
        assert (mine / "hub.db").exists() and len([p for p in mine.rglob("*") if p.is_file()]) > 5
        assert _open(mine) == {} and _open(world.host_dir) == {} and _open(world.cal.dir) == {}
    finally:
        os.umask(before)


# --- a home from before ---------------------------------------------------------------------------

def test_a_home_of_2_5_1_is_closed_by_the_first_command_which_says_so_once(person, trees):  # noqa: F811
    old, ours = trees.of("v2.5.1"), person.env["PYTHONPATH"]
    person.env["PYTHONPATH"] = str(old / "src")
    assert person(0o002, "host", "--name", "ann", "--keep").returncode == 0
    person(0o002, "send", "words from before")
    person(0o002, "learn", "add", "one fact")
    time.sleep(4)
    person(0o002, "kill")
    state, config = person.home / ".local" / "state" / "collab", person.home / ".config" / "collab"
    was = {**_open(state), **_open(config)}
    assert {Path(p).name for p in was} >= {"hub.db", "inbox.db", "inbox.jsonl", "daemon.log"}, was
    person.env["PYTHONPATH"] = ours
    drawn = person(0o002, "statusline", "render")
    assert _open(state) and "for you alone" not in drawn.stdout + drawn.stderr, "a status line has no time for it"
    said = person(0o002, "who").stderr
    assert _open(state) == {} and _open(config) == {}
    assert f"files in {state} could be read by others of this machine but for the folder above; they are for you alone now (0600)" in said
    assert "for you alone" not in person(0o002, "who").stderr


@pytest.fixture
def state(tmp_path, monkeypatch):
    for name in ("COLLAB_HOME", "COLLAB_STATE_DIR", "COLLAB_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / ".local" / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    from collab.config import state_root
    root = state_root()
    assert root.is_relative_to(tmp_path)
    return private_dirs.private_folder(root)


def _left_open(folder, count, mode=0o664):
    folder.mkdir(parents=True, exist_ok=True)
    for n in range(count):
        one = folder / f"f{n}"
        one.write_text("x")
        one.chmod(mode)


def test_what_closing_a_large_home_costs_the_command_that_does_it(state):
    """MEASURED (2026-12-27, load 8): 5,000 files in 50 folders took 0.03 s of processor, and the look at each command after it 0.5 ms.
    The bounds are far above both: they are for a walk that would read the files, or go round at every command."""
    for n in range(50):
        _left_open(state / "repositories" / ("a" * 64) / "agents" / "k" / ".collab" / "sessions" / f"s_{n:08x}", 100)
    began = time.process_time()
    (said,) = private_dirs.close_files_from_before()
    took = time.process_time() - began
    began = time.process_time()
    for _ in range(100):
        assert private_dirs.close_files_from_before() == []
    again = (time.process_time() - began) / 100
    print(f"5,000 files: {took:.3f} s of processor; each command afterwards {again * 1000:.3f} ms")
    assert said.startswith("5000 files in ") and _open(state) == {}
    assert took < 0.6 and again < 0.003


def test_only_what_is_ours_is_closed_where_a_person_named_the_folder(state, tmp_path, monkeypatch):
    """COLLAB_STATE_DIR=~ and COLLAB_CONFIG=~/collab.json: all of a home lies «below» them."""
    top = tmp_path / "all of mine"
    ours = [top / "repositories" / ("b" * 64) / "agents" / "k" / ".collab" / "sessions" / "s_0badc0de", top / "shop" / ".collab" / "sessions" / "s_0badc0de"]
    theirs = [top, top / "repositories" / "mine", top / "repositories" / ("b" * 64) / "src", top / "learnings", top / "shop", top / "agents" / "k"]
    for one in (*ours, *theirs):
        _left_open(one, 2)
    for name, value in {"COLLAB_STATE_DIR": top, "COLLAB_CONFIG": top / "collab.json", "COLLAB_HOME": top / "shop" / ".collab"}.items():
        monkeypatch.setenv(name, str(value))
    assert len(private_dirs.close_files_from_before()) == 2
    assert {_mode(one / "f0") for one in ours} == {0o600} and {_mode(one / "f0") for one in theirs} == {0o664}


def test_a_home_with_a_name_of_its_persons_own_has_its_sessions_closed_and_no_more(state, tmp_path, monkeypatch):
    home = tmp_path / "states" / "mine"
    for one in (home, home / "sessions" / "s_0badc0de"):
        _left_open(one, 1)
    monkeypatch.setenv("COLLAB_HOME", str(home))
    assert len(private_dirs.close_files_from_before()) == 1
    assert (_mode(home / "f0"), _mode(home / "sessions" / "s_0badc0de" / "f0")) == (0o664, 0o600)


def test_a_home_that_was_named_once_is_closed_though_no_command_names_it_now(person):  # noqa: F811
    """An agent keeps the home that COLLAB_HOME gave it (`selection.json`), and later commands use it with nothing said. Fourteen files stayed open, the inbox among them."""
    own = person.home / "elsewhere" / ".collab"
    person.env |= {"COLLAB_AGENT_ID": "ann", "COLLAB_HOME": str(own)}
    assert person(0o022, "host", "--name", "ann", "--keep").returncode == 0
    person(0o022, "kill")
    (own / private_dirs.FILES_CLOSED).unlink(missing_ok=True)
    box = next(own.rglob("inbox.db"))
    box.chmod(0o644)
    del person.env["COLLAB_HOME"]
    done = person(0o022, "who")
    assert str(own) in done.stdout + done.stderr, "or this command did not mean that home"
    assert _mode(box) == 0o600 and f"in {own} could be read by others" in done.stderr
    (own / "sessions").rename(own / "gone")
    assert "Traceback" not in person(0o022, "config").stderr, "a home that is not there any more"


def test_a_link_is_not_followed_and_what_a_file_may_do_for_its_owner_stays(state, tmp_path):
    """A panel's script is run by its owner; and nothing outside is changed by a link that lies in ours."""
    outside = tmp_path / "outside"
    _left_open(outside, 1)
    (state / "linked").symlink_to(outside / "f0")
    (state / "folder").symlink_to(outside)
    (state / "script").write_text("x")
    (state / "script").chmod(0o775)
    private_dirs.close_files_from_before()
    assert (_mode(outside / "f0"), _mode(state / "script")) == (0o664, 0o700)


def test_another_users_folder_in_ours_is_not_entered(state, monkeypatch):
    """What lies in there is not looked at, whosever it is."""
    theirs, ours = state / "theirs", state / "ours"
    for one in (theirs, ours):
        _left_open(one, 1)
    real = os.lstat
    monkeypatch.setattr(os, "lstat", lambda what, *a, **kw: os.stat_result((*(found := real(what, *a, **kw))[:4], os.getuid() + 1, *found[5:10]))
                        if str(what) == str(theirs) else real(what, *a, **kw))
    monkeypatch.setattr(private_dirs, "_writes_anywhere", lambda: False)
    private_dirs.close_files_from_before()
    assert (_mode(theirs / "f0"), _mode(ours / "f0")) == (0o664, 0o600)


def test_what_a_link_leads_to_is_written_and_keeps_its_mode(tmp_path):
    """Somebody may keep one of our files on another disk, or share it, by a link: it was written through before, with the mode that they gave it."""
    target = tmp_path / "theirs"
    target.write_text("a")
    target.chmod(0o664)
    (tmp_path / "ours").symlink_to(target)
    private_dirs.private_text(tmp_path / "ours", "b")
    assert (target.read_text(), _mode(target)) == ("b", 0o664)


# --- the four ways of making one ------------------------------------------------------------------

@pytest.fixture(params=[0o002, 0o022, 0o077])
def umask(request):
    before = os.umask(request.param)
    yield request.param
    os.umask(before)


def test_each_makes_it_closed_and_closes_one_that_was_open(tmp_path, umask):
    ways = {"text": lambda p: private_dirs.private_text(p, "né", encoding="utf-8"), "touch": private_dirs.private_touch,
            "open": lambda p: private_dirs.private_open(p, "a", encoding="utf-8").close(), "db": lambda p: sqlite3.connect(private_dirs.private_db(p)).close()}
    for name, way in ways.items():
        new, old = tmp_path / f"{name}-new", tmp_path / f"{name}-old"
        old.write_text("")
        old.chmod(0o664)
        way(new), way(old)
        assert (_mode(new), _mode(old)) == (0o600, 0o600), name
    assert (tmp_path / "text-new").read_text(encoding="utf-8") == "né"
    private_dirs.private_text(tmp_path / "text-new", "a")
    assert (tmp_path / "text-new").read_text() == "a", "no rest of what was longer"
    os.utime(tmp_path / "touch-new", (1, 1))
    private_dirs.private_touch(tmp_path / "touch-new")
    assert time.time() - (tmp_path / "touch-new").stat().st_mtime < 60


def test_what_sqlite_makes_beside_a_database_has_its_mode(tmp_path, umask):
    """The side files hold the newest rows. A new database, and one from before that has them open already."""
    for name in ("new.db", "old.db"):
        path = tmp_path / name
        if name == "old.db":
            before = sqlite3.connect(path)
            before.execute("PRAGMA journal_mode=WAL").fetchone(), before.execute("CREATE TABLE t (a)"), before.commit()
            for one in tmp_path.glob("old.db*"):
                one.chmod(0o664)
        db = sqlite3.connect(private_dirs.private_db(path))
        db.execute("PRAGMA journal_mode=WAL").fetchone(), db.execute("CREATE TABLE IF NOT EXISTS u (a)"), db.commit()
        assert {p.name for p in tmp_path.glob(name + "*")} == {name, name + "-wal", name + "-shm"}
        assert _open(tmp_path) == {}
        db.close()
    before.close()
    db = sqlite3.connect(private_dirs.private_db(tmp_path / "rolls-back.db"), isolation_level=None)
    db.execute("CREATE TABLE t (a)"), db.execute("BEGIN IMMEDIATE"), db.execute("INSERT INTO t VALUES (1)")
    assert (tmp_path / "rolls-back.db-journal").exists() and _open(tmp_path) == {}
    db.close()


@pytest.mark.parametrize("name", [":memory:", "file::memory:", "file::memory:?cache=shared", "file:one?mode=memory", "file:one?cache=shared&mode=memory"])
def test_a_database_in_memory_leaves_no_file(tmp_path, monkeypatch, name):
    """An empty one called «:memory:» stood in the folder of every run that opened such a store: a tree that was not clean any more, and a file for somebody's commit."""
    from collab.server.store import Store
    monkeypatch.chdir(tmp_path)
    sqlite3.connect(private_dirs.private_db(name), uri=name.startswith("file:")).execute("CREATE TABLE t (a)").connection.close()
    if name == ":memory:":
        Store(name).close()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["memory", "sub/:memory:"])
def test_one_whose_name_only_looks_like_it_is_made_closed(tmp_path, umask, name):
    """In a folder «:memory:» is a file's name to SQLite as any other."""
    (tmp_path / "sub").mkdir()
    path = tmp_path / name
    sqlite3.connect(private_dirs.private_db(str(path))).close()
    assert _mode(path) == 0o600


def test_closing_a_database_lets_go_of_no_lock_on_it(tmp_path):
    """Any handle of a file that a process closes takes all of its locks on that file with it: another process then wrote into a transaction."""
    path = tmp_path / "a.db"
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("CREATE TABLE t (a)")
    path.chmod(0o664)
    db.execute("BEGIN IMMEDIATE")
    private_dirs.private_db(path)
    other = subprocess.run([sys.executable, "-c", "import sqlite3, sys; sqlite3.connect(sys.argv[1], timeout=0).execute('INSERT INTO t VALUES (1)')", str(path)],
                           capture_output=True, text=True)
    assert "database is locked" in other.stderr and _mode(path) == 0o600
    db.close()


def test_a_new_database_has_its_name_only_when_nothing_of_it_is_open(tmp_path, monkeypatch):
    """Between the open and the close of an empty file another thread took a lock on it, and the close let go of that."""
    path, real, seen = tmp_path / "new.db", os.close, []

    def close(fd):
        seen.append(path.exists() and os.fstat(fd).st_ino == path.stat().st_ino)
        real(fd)
    monkeypatch.setattr(os, "close", close)
    private_dirs.private_db(path)
    assert seen and not any(seen) and _mode(path) == 0o600 and [p.name for p in tmp_path.iterdir()] == ["new.db"]


@pytest.mark.parametrize("links", [True, False], ids=["a disk with links", "one without"])
def test_a_database_that_somebody_makes_in_the_same_moment_is_not_replaced(tmp_path, monkeypatch, links):
    path, real = tmp_path / "a.db", os.stat

    def stat_(what, *a, **kw):
        if what == path and not looked:
            looked.append(path)
            path.write_text("theirs")                       # behind the look, and before ours is made
            raise FileNotFoundError(2, "No such file", str(path))
        return real(what, *a, **kw)
    looked = []
    monkeypatch.setattr(os, "stat", stat_)
    if not links:
        monkeypatch.setattr(os, "link", lambda *a, **kw: (_ for _ in ()).throw(PermissionError(1, "Operation not permitted")))
    assert private_dirs.private_db(path) == path and looked
    assert path.read_text() == "theirs" and [p.name for p in tmp_path.iterdir()] == ["a.db"]


def test_a_new_database_on_a_disk_without_links_is_closed_as_well(tmp_path, monkeypatch, umask):
    monkeypatch.setattr(os, "link", lambda *a, **kw: (_ for _ in ()).throw(PermissionError(1, "Operation not permitted")))
    private_dirs.private_db(tmp_path / "a.db")
    assert _mode(tmp_path / "a.db") == 0o600 and len(list(tmp_path.iterdir())) == 1


def test_a_log_that_is_cut_leaves_an_older_one_as_closed_as_itself(tmp_path, umask):
    log = tmp_path / "daemon.log"
    capped = logcap.CappedFile(log)
    capped.write(b"x\n")
    assert _mode(log) == 0o600
    with log.open("a") as out:
        out.write("a line\n" * 1000)
    assert logcap.trim(log, 100)
    assert (tmp_path / "daemon.log.1").exists() and _open(tmp_path) == {}
    capped.close()


def test_what_a_person_asked_for_at_a_place_of_their_own_is_as_they_have_their_files(state, tmp_path):
    before = os.umask(0o002)
    try:
        private_dirs.text_a_person_named(tmp_path / "draft.md", "x")
        private_dirs.text_a_person_named(state / "draft.md", "x")
    finally:
        os.umask(before)
    assert (_mode(tmp_path / "draft.md"), _mode(state / "draft.md")) == (0o664, 0o600)


# --- what cannot be done --------------------------------------------------------------------------

def test_a_file_that_is_another_users_is_neither_written_nor_changed(tmp_path, monkeypatch):
    """Put there while the folder was open: whatever we wrote into it would be theirs to read."""
    planted = tmp_path / "inbox.jsonl"
    planted.write_text("theirs")
    planted.chmod(0o666)
    real, inode = {name: getattr(os, name) for name in ("fstat", "stat")}, planted.stat().st_ino

    def says(name):
        def of(what, *a, **kw):
            found = real[name](what, *a, **kw)
            return os.stat_result((*found[:4], os.getuid() + 1, *found[5:10])) if found.st_ino == inode else found
        return of
    monkeypatch.setattr(os, "fstat", says("fstat"))
    monkeypatch.setattr(private_dirs, "_writes_anywhere", lambda: False)
    for way in (lambda: private_dirs.private_text(planted, "mine"), lambda: private_dirs.private_open(planted, "a"), lambda: private_dirs.private_open(planted, "wb")):
        with pytest.raises(private_dirs.AnotherUsers, match="belongs to another user of this machine: nothing of yours is written there"):
            way()
    monkeypatch.setattr(os, "stat", says("stat"))
    with pytest.raises(private_dirs.AnotherUsers, match="belongs to another user"):
        private_dirs.private_db(planted)
    monkeypatch.undo()
    assert (planted.read_text(), _mode(planted)) == ("theirs", 0o666)


SECOND = """
import os, subprocess, sys
top, py, shop = sys.argv[1:4]
def me(*words):
    done = subprocess.run(["setpriv", "--bounding-set=-all", "--inh-caps=-all", py, "-c", "import sys; from collab.cli import main; sys.exit(main())", *words],
                          cwd=shop, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    return done.returncode, done.stdout + done.stderr
config = os.path.join(top, ".config/collab")
os.makedirs(config, 0o700)
planted = os.path.join(config, "config.json.lock")
open(planted, "w").close(); os.chown(planted, 1, 0)
for mode in (0o666, 0o600):                                 # one that we may write to, and one that the system refuses us
    os.chmod(planted, mode)
    code, said = me("config", "participant_refresh_interval", "5", "--machine")
    info = os.stat(planted)
    print(code, oct(info.st_mode & 0o777), info.st_uid, "Traceback" in said, "belongs to another user of this machine" in said)
"""


@pytest.mark.skipif(not all(shutil.which(x) for x in ("unshare", "setpriv")), reason="no user namespaces")
def test_with_a_real_second_user_a_command_says_whose_the_file_is(person):  # noqa: F811
    inside = ["unshare", "--user", "--map-root-user", "--map-auto"]
    if subprocess.run([*inside, "true"], capture_output=True).returncode:
        pytest.skip("this machine gives no subordinate ids")
    done = subprocess.run([*inside, sys.executable, "-c", SECOND, str(person.home), sys.executable, str(person.folder)], env=person.env, capture_output=True, text=True, timeout=120)
    assert done.stdout.splitlines() == ["1 0o666 1 False True", "1 0o600 1 False True"], done.stdout + done.stderr


def test_where_no_mode_can_be_changed_the_file_is_written_all_the_same(state, monkeypatch, umask):
    """A Windows drive under WSL. And a new one is closed from the moment it is there, with nothing to change afterwards."""
    def refuses(path, *a, **kw):
        raise PermissionError(1, "Operation not permitted", str(path))
    _left_open(state, 1)
    monkeypatch.setattr(os, "chmod", refuses)
    private_dirs.private_text(state / "f0", "new")
    assert (state / "f0").read_text() == "new"
    private_dirs.private_text(state / "made", "x")
    private_dirs.private_db(state / "made.db")
    assert (_mode(state / "made"), _mode(state / "made.db")) == (0o600, 0o600)
    sqlite3.connect(private_dirs.private_db(state / "f0"))
    assert private_dirs.close_files_from_before() == [] and (state / private_dirs.FILES_CLOSED).exists()


def test_in_folders_that_a_person_named_only_the_named_few_are_open(person):  # noqa: F811
    """COLLAB_CONFIG and COLLAB_STATE_DIR in folders that a team shares. The settings themselves were 0600 before, too. What lies beside them, a lock, a mark and the
    guard's log, holds nobody's words, and closed it would stop whoever comes second: no setting could be changed, and no status line had its guard.
    BY A WALK after a session, so that whatever else comes to lie there is found."""
    config, state = person.home / "team" / "config", person.home / "team" / "state"
    for one in (config, state):
        one.mkdir(parents=True)
        one.chmod(0o2775)
        (one / "theirs").write_text("x")
        (one / "theirs").chmod(0o664)
    person.env |= {"COLLAB_CONFIG": str(config / "config.json"), "COLLAB_STATE_DIR": str(state)}
    done = person(0o002, "host", "--name", "ann", "--keep")
    assert done.returncode == 0, done.stdout + done.stderr
    for words in (("config", "participant_refresh_interval", "5", "--machine"), ("config", "color", "#00cccc"), ("send", "words"), ("learn", "add", "one fact"), ("statusline", "render"), ("who",)):
        person(0o002, *words)
    time.sleep(4)
    named = {name for name, why in OPEN_WHERE_A_PERSON_SAID.values() if why == BESIDE}
    there = {**_open(config), **_open(state)}
    assert set(there) - {"theirs"} <= named and {"config.json.lock", "first-run.json", "statusline-hang.log"} <= set(there), there
    assert set(there.values()) == {"0o664"} and json.loads((config / "config.json").read_text())
    person(0o002, "kill")


@pytest.mark.skipif(os.getuid() == 0, reason="root enters every folder")
def test_a_home_that_cannot_be_entered_ends_no_command(person):  # noqa: F811
    """`su other` keeps the first person's COLLAB_HOME: every command ended in a traceback, also those that ask nothing of it."""
    closed = person.home / "closed"
    closed.mkdir()
    closed.chmod(0)
    person.env["COLLAB_HOME"] = str(closed / "x" / ".collab")
    try:
        done = person(0o022, "config")
    finally:
        closed.chmod(0o700)
    assert done.returncode == 0 and "participant_refresh_interval" in done.stdout and "Traceback" not in done.stderr, done.stdout[-500:] + done.stderr


def test_what_a_hub_and_a_listener_of_before_wrote_after_the_closing_is_closed_as_ours_start(person, trees):  # noqa: F811
    """They go on running over an update. A file sent through the old hub stayed 0644 after it was ended, resumed under this one and ended again: no command looks twice."""
    old, ours = str(trees.of("v2.5.1") / "src"), person.env["PYTHONPATH"]
    person.env["PYTHONPATH"] = old
    assert person(0o002, "host", "--name", "ann", "--keep").returncode == 0
    person.env["PYTHONPATH"] = ours
    person(0o002, "who")
    state = person.home / ".local" / "state" / "collab"
    session = next(state.rglob("profile.json")).parent
    assert next(state.rglob(private_dirs.FILES_CLOSED))
    person.env["PYTHONPATH"] = old
    (person.folder / "a.txt").write_text("words")
    assert person(0o002, "file", "send", "a.txt").returncode == 0
    time.sleep(4)
    person(0o002, "kill")
    late = session / "diagnostics" / "of-an-old-day.jsonl"
    late.parent.mkdir(exist_ok=True)
    late.write_text("x")
    late.chmod(0o664)
    left = _open(session)
    assert any(name.startswith("files/") for name in left), left
    person.env["PYTHONPATH"] = ours
    done = person(0o002, "resume", session.name, "--no-daemon")
    assert done.returncode == 0, done.stdout + done.stderr
    assert _open(session) == {}, "by the hub"
    late.chmod(0o664)
    assert person(0o002, "daemon", "start").returncode == 0
    assert _open(session) == {}, "by the listener"


def test_what_the_walk_of_a_session_costs_a_start(tmp_path):
    """MEASURED (2026-12-27, load 8): 5,000 files 0.03 s of processor with all of them open and 0.01 s with none; 50,000 took 0.35 and 0.12 s. A session holds one
    for each file that was sent, and some dozens."""
    for n in range(5):
        _left_open(tmp_path / "files" / str(n), 1000)
    began = time.process_time()
    assert private_dirs.close_session_files(tmp_path) == 5000
    first, began = time.process_time() - began, time.process_time()
    assert private_dirs.close_session_files(tmp_path) == 0
    print(f"5,000 files: {first:.3f} s of processor with all of them open, {time.process_time() - began:.3f} s with none")
    assert first < 0.6 and time.process_time() - began < 0.4


@pytest.fixture
def windows_drive(monkeypatch):
    """`chmod` answers that all went well, and every mode stays 0777: a drive of Windows under WSL without `metadata`. Its calls."""
    asked, real = [], {name: getattr(os, name) for name in ("stat", "lstat", "fstat")}

    def shows(name):
        def of(what, *a, **kw):
            found = real[name](what, *a, **kw)
            return os.stat_result((stat.S_IFMT(found.st_mode) | 0o777, *found[1:10]))
        return of
    for name in real:
        monkeypatch.setattr(os, name, shows(name))
    monkeypatch.setattr(os, "chmod", lambda path, mode, **kw: asked.append(str(path)))
    monkeypatch.setattr(private_dirs, "_KNOW_NO_MODES", set())
    monkeypatch.setattr(private_dirs, "_said", [])
    monkeypatch.setattr(private_dirs, "_DONE", set())
    return asked


def test_where_a_change_of_mode_does_nothing_nobody_is_told_that_it_is_closed(state, windows_drive, monkeypatch, capsys):
    """«501 files … are for you alone now (0600)», with all of them 0777; and the like of the folder at every command."""
    (state / "words").write_text("x")
    assert private_dirs.put_right_from_before() == private_dirs.close_files_from_before() == []
    said = capsys.readouterr().err
    assert said.count("could not make") == 1 and "it still has 0077 of what was taken away" in said and "This is said once" in said
    for name in ("_KNOW_NO_MODES", "_said"):                    # the next command
        monkeypatch.setattr(private_dirs, name, type(getattr(private_dirs, name))())
    assert private_dirs.put_right_from_before() == private_dirs.close_files_from_before() == [] and capsys.readouterr().err == ""
    asked = len(windows_drive)
    for _ in range(20):
        private_dirs.private_text(state / "words", "y")
    assert len(windows_drive) == asked and (state / "words").read_text() == "y", "such a drive is slow, and is not asked at each write"
