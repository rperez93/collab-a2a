"""What clients of the released versions can do at this hub, and what a handoff is to them.

The versions themselves, exported from this repository's own tags (`git archive`, nothing is installed or
fetched), each in its own process with a home of its own and no agent on its path: the released `HubClient`,
the released daemon whole, and the released commands. `docs/compatibility.md` has the table these hold.
"""

from __future__ import annotations

import asyncio
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from collab.server import handoff
from collab.server.session import HubConfig, join_line
from older import Older, Refused
from test_a_planned_handoff_loses_nothing import _freeze, _port, _until, no_real_prompt, world  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = ("v2.0.0", "v2.1.2", "v2.2.0", "v2.3.0", "v2.3.3", "v2.4.0", "v2.4.1", "v2.4.2", "v2.4.3", "v2.4.4")
#: Those that cannot come back as who they were at an address they never had: the first two have no proof to send, and
#: 2.4.2 to 2.4.4 send it to no such address, whatever session the link names. From 2.2.0 to 2.4.1 that word was enough.
NEWCOMERS = ("v2.0.0", "v2.1.2", "v2.4.2", "v2.4.3", "v2.4.4")
#: Their `cli.py` holds an f-string over two lines, which Python reads from 3.12 on. They said they ran on 3.10, and from
#: v1.26.0 to v2.1.2 no command of theirs did. That is past; `test_the_oldest_python_can_read_it` holds it for today's.
UNREADABLE_BEFORE_312 = ("v2.0.0", "v2.1.2")


@pytest.fixture(scope="session")
def released(tmp_path_factory):
    where = tmp_path_factory.mktemp("released")

    def source(tag):
        made = where / tag
        if not made.exists():
            packed = subprocess.run(["git", "-C", str(ROOT), "archive", tag, "src"], capture_output=True)
            if packed.returncode:
                pytest.skip(f"this checkout has no tag {tag}")
            made.mkdir()
            subprocess.run(["tar", "-x", "-C", str(made)], input=packed.stdout, check=True)
        return made / "src"
    return source


class Door:
    """One public address, served by whichever host has it: a reserved domain. Bytes, both ways."""

    def __init__(self, to):
        self.to, self.port, self.loop = to, _port(), asyncio.new_event_loop()
        self.url, self.open = f"http://127.0.0.1:{self.port}", set()
        ready = threading.Event()

        async def serve():
            await asyncio.start_server(self._one, "127.0.0.1", self.port)
            ready.set()
        self.loop.create_task(serve())
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        assert ready.wait(10)

    async def _one(self, reader, writer):
        try:
            there = await asyncio.open_connection("127.0.0.1", int(self.to.rsplit(":", 1)[1]))
        except OSError:
            return writer.close()
        self.open |= {writer, there[1]}

        async def pass_on(r, w):
            try:
                while data := await r.read(65536):
                    w.write(data)
                    await w.drain()
            except OSError:
                pass
            finally:
                w.close()
        await asyncio.gather(pass_on(reader, there[1]), pass_on(there[0], writer))

    def moves(self, to):
        """The tunnel is up at the other host now, and what was open through the first one is over."""
        self.to = to

        def end():
            [w.close() for w in self.open]
            self.open.clear()
        self.loop.call_soon_threadsafe(end)

    def close(self):
        self.moves(self.to)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(10)


@pytest.fixture()
def member(live_server, world, released, tmp_path, request):  # noqa: F811
    """A member of that release: joined through one public address, and listening."""
    old, door = Older(released(request.param), tmp_path / "older"), Door(world.old)
    try:
        old(f"c = HubClient({door.url!r})")
        old(f"joined = c.join({live_server['invite']!r}, 'older', {{}})")
        old("c.token = joined['token']")
        old(f"SessionProfile(session_id='s_test', url={door.url!r}, name='older', host_name='alice', token=c.token, "
            "participant_id=joined['id'], home=str(Path('state').resolve())).save()")
        assert "v" + old("collab.__version__") == request.param
        old.door, old.id = door, old("joined['id']")
        yield old
    finally:
        old.close()
        door.close()


every = pytest.mark.parametrize("member", VERSIONS, indirect=True)


def _listens(old):
    old("L = Listener(SessionProfile.load('s_test'))")
    assert old("until(lambda: L.daemon.state == 'live')")


def _hears(old, text):
    return old(f"until(lambda: {text!r} in L.heard())")


@every
def test_it_does_its_work_here_and_comes_back_to_what_it_missed(world, member, monkeypatch):  # noqa: F811
    old = member
    _listens(old)
    assert world.say("cal", "hello, older one") and _hears(old, "hello, older one")
    old("c.send(Envelope(kind='chat', text='from the older one', room='general'))")
    old("c.send(Envelope(kind='chat', text='and to you alone', to='cal'))")
    heard = [e.get("text") for e in world.ask("cal", "GET", "/history", limit=50).json()["events"]]
    assert "from the older one" in heard and "and to you alone" in heard
    assert "from the older one" in old("[e.text for e in c.history()]")
    with pytest.raises(Refused, match="the limit is 8,000"):
        old("c.send(Envelope(kind='chat', text='x' * 9000, room='general'))")
    assert "design" in old("c.create_room('design')") and "design" in old("c.rooms()")

    old("task = c.task_action('propose', title='a task')")
    assert old("c.task_action('claim', task_id=task['id'])['owner']") == "older"
    old("c.add_comment('task', task['id'], 'a word')")
    assert old("[x['text'] for x in c.comments('task', task['id'])]") == ["a word"]
    old("c.task_pr_action('add', task_id=task['id'], url='https://github.com/a/b/pull/1')")
    # COMPLETED IS REPORTED, in a session with modes: somebody else verifies it. The client is not told in words it knows.
    assert old("c.task_action('complete', task_id=task['id'])['state']") == "TASK_STATE_WORKING"
    board = world.ask("cal", "GET", "/tasks").json()["tasks"]
    assert [x["review"]["reported_by"] for x in board if x["title"] == "a task"] == [old.id]
    old("project = c.project_action('propose', title='a project')")
    assert old("c.projects()[0]['title']") == "a project"
    old("c.batch_action('start', name='a batch')")
    assert old("c.batch()['name']") == "a batch"
    old("c.report_activity({'state': 'working', 'summary': 'x'}), c.report_stats({'context_tokens': 5})")

    old("Path('f.bin').write_bytes(b'z' * 300_000)")
    old("sent = c.upload_file(Path('f.bin'), room='general')")
    assert old("sent['id'] in [f['id'] for f in c.list_files()]")
    assert old("c.download_file(sent['id'], Path('got'))[1] == sent['sha256']")
    assert old("c.shared_skills()['skills']") == []

    assert world.ask("cal", "GET", "/goals").status_code == 200
    from collab.compatibility import request_headers
    goals = httpx.get(f"{world.old}/ext/collab/v1/goals", headers=request_headers(old("c.token")))
    assert goals.json()["goals"] == []

    # A RESUMED SESSION: the saved profile, and what was said meanwhile, once.
    assert old("L.stop()")
    assert world.say("cal", "while you were away")
    _listens(old)
    assert _hears(old, "while you were away") and old("L.heard().count('hello, older one')") == 1

    # A HANDOFF BEGUN AND GIVEN UP: refused in words, reads go on, the feed stays, and then it is as before.
    world.standby(serve=False)
    monkeypatch.setattr(handoff, "WAIT", 1.5)
    _freeze(world, monkeypatch)
    with pytest.raises(Refused, match="503.*handing the session over"):
        old("c.send(Envelope(kind='chat', text='too early', room='general'))")
    assert old("len(c.history())") and old("L.daemon.state") == "live"
    _until(lambda: world.store.authority()["state"] == "active")
    old("c.send(Envelope(kind='chat', text='as before', room='general'))")
    assert _hears(old, "as before") and "too early" not in old("L.heard()")
    assert "unauthorized" not in old("L.states"), "it was never told that it had been removed"


@every
def test_a_handoff_loses_it_nothing_and_it_follows_only_an_address_that_moves(world, member, capsys, request):  # noqa: F811
    old = member
    _listens(old)
    old("c.send(Envelope(kind='chat', text='before', room='general'))")
    world.standby()
    assert world.run("alice", "handoff", "bob") == 0
    assert "older" in capsys.readouterr().out.split("except: ", 1)[1].splitlines()[0], "the host's human was told"
    _until(lambda: world.ask("cal", "GET", "/health", base=world.new).json().get("authority") == "active")

    # AT THE FORMER HOST: no write, and it says what to do; every read; and nothing here that it could follow.
    with pytest.raises(Refused, match="no longer holds the session.*ask for a fresh link"):
        old("c.send(Envelope(kind='chat', text='to the former host', room='general'))")
    assert "before" in old("[e.text for e in c.history()]")
    assert world.say("bob", "at the new host", base=world.new)
    time.sleep(2)
    assert old("'at the new host' in L.heard()") is False

    # As it is before it hears from the new host. Its listener goes on writing: a `status.tmp` that was there when the
    # folder was listed is renamed before it is copied, and the copy failed for a file that is nobody's state yet.
    old("__import__('shutil').copytree('state', 'unseen', ignore=__import__('shutil').ignore_patterns('*.tmp')) and None")

    # THE SAME ADDRESS AT THE NEW HOST – a reserved domain – and it is there by itself, with its token and its log.
    old.door.moves(world.new)
    assert old("until(lambda: 'at the new host' in L.heard(), 60)")
    old("c.send(Envelope(kind='chat', text='I am here too', room='general'))")
    assert _hears(old, "I am here too") and old("L.heard().count('before')") == 1
    assert "to the former host" not in old("L.heard()") and "unauthorized" not in old("L.states")
    assert old("L.stop()")

    # From here a member that was away all that time. One that followed was told the new host's own address by it, and
    # would be who it was there for that reason.
    old("__import__('shutil').rmtree('state')")
    old("Path('unseen').rename('state') and None")

    # BY THE NEW HOST'S LINK otherwise. It names the session, by which 2.2.0 to 2.4.1 come back as who they were, at
    # an address they never saw. The others are not given their name there, and come under another (`NEWCOMERS`).
    if (version := request.node.callspec.params["member"]) in UNREADABLE_BEFORE_312 and sys.version_info < (3, 12):
        pytest.skip(f"everything above held; but the `collab` command of {version} is a SyntaxError on this Python, as it was "
                    "for whoever had it: nobody can join with it here")
    link = shlex.split(join_line(HubConfig.load("s_test", world.bob.home)))[-1]
    assert link.startswith(world.new) and "collab_session=s_test" in link
    name, own = "older", old.command("join", link, "--no-daemon", "--no-update-check", "--name", "older")
    if version in NEWCOMERS:
        assert own.returncode == 1 and "Join with a different name" in own.stderr, own.stdout + own.stderr
        assert ("collab kick older" in own.stderr) is (version in ("v2.4.2", "v2.4.3", "v2.4.4")), "and the last of them is told the other way"
        name, own = "older-2", old.command("join", link, "--no-daemon", "--no-update-check", "--name", "older-2")
    assert own.returncode == 0, own.stdout + own.stderr
    assert ("was kept in" in own.stdout + own.stderr) is (version in ("v2.4.2", "v2.4.3", "v2.4.4")), "and keeps what it was"
    said = old.command("send", "by the command")
    assert said.returncode == 0, said.stdout + said.stderr
    last = world.ask("bob", "GET", "/history", base=world.new, limit=5).json()["events"][-1]
    assert (last["text"], last["from"]) == ("by the command", name)
    assert (last["fromId"] == old.id) is (name == "older")
