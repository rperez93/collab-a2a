"""On the day 3.0 is out, 2.5.0 and older update THEMSELVES in the middle of `collab host` and `collab join`, and go on in the
same process: half 2.x, from memory, and half 3.x, from the disk. Nothing in those releases can be changed any more, so
it is 3.x's own files that stop such a command (`half_updated`), with one sentence and before anything goes out. That
3.x stops after an update of its own is in `test_a_new_major_is_never_taken_unasked.py`.

Each release from its tag, in a folder of its own that is swapped for 3.x at the moment the update would have replaced it.
"""

from __future__ import annotations

from this_version import OUR_JOIN

import os
import shutil
import subprocess
import sys

import pytest

from collab import half_updated
from collab.compatibility import MINIMUM_VERSION
from majors import RELEASED, THREE, Person, Recorder, port, trees  # noqa: F401

#: 2.5.1 never takes another major there: `test_the_last_of_2x_stays_what_it_is_and_says_so`.
TAKES_IT = tuple(tag for tag in RELEASED if tag != "v2.5.1")

#: The released command as its `collab` script starts it. The question and the installer are stand-ins, and nothing else.
COMMAND = """
import os, sys
from types import SimpleNamespace
import collab.cli as cli
from collab import update
site = os.environ["SITE"]
def install(*_a, **_k):
    os.rename(site + "/src/collab", site + "/was"); os.rename(site + "/next", site + "/src/collab")
    print("UPDATED", flush=True)
    return True
update.check = lambda *_a, **_k: SimpleNamespace(available=True, latest="3.0.0", current=cli.__version__, error="")
update.prompt_and_maybe_update = install
sys.argv = ["collab", *sys.argv[1:]]
sys.exit(cli.main())
"""


def _updates_itself(person, old, new, *argv):
    site = person.home / "site"
    shutil.rmtree(site, ignore_errors=True)
    shutil.copytree(old / "src", site / "src")
    shutil.copytree(new / "src" / "collab", site / "next", ignore=shutil.ignore_patterns("__pycache__"))
    with (person.home / "said").open("w+") as out:                  # a file: a hub it started would hold a pipe open
        done = subprocess.run([sys.executable, "-c", COMMAND, *argv], cwd=person.home / "work", stdin=subprocess.DEVNULL, stdout=out,
                              stderr=subprocess.STDOUT, timeout=90, env={**person.env, "PYTHONPATH": str(site / "src"), "SITE": str(site)})
        out.seek(0)
        return done.returncode, out.read(), site


@pytest.fixture(scope="module")
def hosts(trees, tmp_path_factory):  # noqa: F811
    """A session of each major: {"3.x": link, "2.x": link}."""
    where, two, three = tmp_path_factory.mktemp("hosts"), trees.of("v2.5.0"), trees.three()
    carol, alice = Person(where / "carol"), Person(where / "alice")
    try:
        yield {"3.x": carol.hosts(three, port(), "--name", "carol"), "2.x": alice.hosts(two, port(), "--name", "alice")}
    finally:
        carol.over(three), alice.over(two)


def _stopped(code, said, tag):
    assert "UPDATED" in said, said
    assert code == half_updated.RUN_IT_AGAIN == 75 and "Traceback" not in said, said
    assert f"collab was updated from {tag[1:]} to {THREE}: nothing was started, and nothing was sent – run the same command again" in said, said
    assert "upgrade the host and guest" not in said


@pytest.mark.parametrize("tag", TAKES_IT)
def test_a_join_and_a_host_that_updated_themselves_say_so_and_do_nothing(trees, hosts, tmp_path, tag):  # noqa: F811
    """The join to a 2.x host was a traceback, the one to a 3.x host posted the invite; a host before 2.5.0 left its hub
    running behind a traceback, and typed again it was refused by that hub."""
    old, new = trees.of(tag), trees.three()
    for major, link in hosts.items():
        recorder, bob = Recorder(link), Person(tmp_path / f"bob-{major}")
        here = link.replace(link.split("#")[0].rstrip("/"), recorder.url)
        try:
            code, said, site = _updates_itself(bob, old, new, "join", here, "--name", "bob", "--no-daemon")
            _stopped(code, said, tag)
            assert recorder.heard == b"", "nobody was asked and nothing was sent"
        finally:
            recorder.close()
    eve = Person(tmp_path / "eve")
    argv = ("host", "--no-tunnel", "--port", str(port()), "--keep", "--name", "eve")
    try:
        code, said, site = _updates_itself(eve, old, new, *argv)
        _stopped(code, said, tag)
        assert not list((eve.home / "state").rglob("hub.json")), "no session was begun"
        if tag == TAKES_IT[-1]:
            eve.ok(site, *argv)                                     # …and typed again, it is 3.x and hosts
    finally:
        eve.over(site)


def test_typed_again_the_join_goes_in_with_the_same_invite(trees, tmp_path):  # noqa: F811
    three, carol, bob = trees.three(), Person(tmp_path / "carol"), Person(tmp_path / "bob")
    link = carol.hosts(three, port(), "--name", "carol")
    argv = ("join", link, "--name", "bob", "--no-daemon")
    try:
        code, said, site = _updates_itself(bob, trees.of("v2.5.0"), three, *argv)
        _stopped(code, said, "v2.5.0")
        assert "joined" in bob.ok(site, *argv)
    finally:
        carol.over(three)


def _under(program, *argv):
    """A 2.5.0 in memory that loads `collab.identity` of this tree, as whatever `program` is the main module of."""
    code = ("import sys, importlib.util as u, collab; collab.__version__ = '2.5.0'; sys.argv = ['x', *sys.argv[2:]]; name = PROGRAM\n"
            "sys.modules['__main__'].__spec__ = u.spec_from_loader(name, None) if name else None\n"
            "import collab.identity; print('went on')").replace("PROGRAM", repr(program))
    return subprocess.run([sys.executable, "-c", code, "-", *argv], env={**os.environ}, capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("program", ["collab.hub_main", "collab.client.daemon", "collab.standby_main"])
def test_a_hub_and_a_listener_of_2x_go_on_when_their_files_are_replaced(program):
    """They load ours late too. Ended by this, an update would have taken the session down with it, whatever is in their arguments."""
    done = _under(program, "host", "join")
    assert done.returncode == 0 and "went on" in done.stdout, done.stderr


def test_only_the_two_commands_that_update_themselves_are_stopped():
    assert _under("", "host").returncode == 75 and _under("collab.cli", "join", "x").returncode == 75
    assert "went on" in _under("", "whoami").stdout


def test_a_client_that_is_half_2x_asks_no_host_whichever_way_it_came(monkeypatch):
    """The second line: another way to a host than those two commands."""
    import collab
    from collab.compatibility import advertisement, incompatibility
    three = {"protocol_major": 3, "version": "3.0.0"}
    monkeypatch.setattr(collab, "__version__", "2.5.0")
    for peer in (three, {**OUR_JOIN}, None):
        assert "run the same command again" in incompatibility(peer, role="host")
    assert incompatibility(three, role="guest") == "", "and a hub judges its guests as ever"
    monkeypatch.setattr(collab, "__version__", "3.0.0")
    assert half_updated.began_as() == "" and incompatibility(advertisement(), role="host") == ""


def test_the_first_version_of_this_side_is_the_one_the_handshake_asks_for():
    assert ".".join(map(str, half_updated.FIRST)) == MINIMUM_VERSION
