"""A message whose line is seen half written is shown once, by each that follows the record, and ends none of them.

`inbox.jsonl` grows page by page, so a reader can see the first part of a line before the rest. `collab listen --delivery full` and the plain `collab watch` took the half
for a line: the message was shown to nobody, and the wake stayed silent, since somebody was reading. Torn inside a letter of several bytes it ended them, the full
screen too. Counted on 2.5.0, 2.5.1 and 3.0 (2027-01-01). THE WRITE IS SPLIT HERE ON PURPOSE, and each follower is the real command."""
from __future__ import annotations

import gc
import json
import os
import resource
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from collab import wake
from collab.client import bounded_answer
from collab.client import daemon as d
from collab.client import inbox as inboxes
from collab.client import tui, watch
from collab.client import whole_records as W
from collab.client.hub_client import HubClient
from collab.client.inbox import Inbox
from collab.protocol import KIND_CHAT, Envelope
from test_a_dashboard_without_keys_costs_no_core import DASHBOARD, Screen, own
from test_a_dashboard_without_keys_costs_no_core import until as true_within
from test_a_dashboard_without_keys_costs_no_core import world as home_of
from whole_daemon import World
from whole_lines import written

TEN = range(10)
VIEWER = "import sys\nfrom collab.cli import main\nsys.exit(main(['watch', '--session', 's_test']))\n"
LISTEN = ["listen", "--follow", "--session", "s_test"]


def word(n: int) -> str:
    """Ten words that have no letter in common at any place, or a terminal is sent only what differs."""
    return "".join(chr(97 + (n + 3 * at) % 26) for at in range(8))


def message(seq: int, text: str, **more) -> Envelope:
    return Envelope(seq=seq, ts="2027-01-01T10:00:00Z", kind=KIND_CHAT, sender="other", sender_id="p_o", room="general", text=text, **more)


def line(seq: int, text: str, **more) -> bytes:
    return (json.dumps(message(seq, text, **more).to_dict(), ensure_ascii=False) + "\n").encode()


class Torn:
    """What the inbox opens its record with: a line that has TORN in it is there half, and after a while, or at a word, whole."""

    def __init__(self, monkeypatch, where: str) -> None:
        self.where, self.half, self.rest, self.holds = where, threading.Event(), threading.Event(), False
        real = inboxes.private_open

        def opened(path, mode, **how):
            return self.around(real(path, mode, **how)) if str(path).endswith("inbox.jsonl") else real(path, mode, **how)
        monkeypatch.setattr(inboxes, "private_open", opened)

    def around(self, file):
        write = file.write

        def torn(text):
            if "TORN" not in text:
                return write(text)
            whole = text.encode()
            at = whole.index("é".encode()) + 1 if self.where == "in a letter" else whole.index(b"TORN") + 2
            file.flush()
            os.write(file.fileno(), whole[:at])
            self.half.set()
            self.rest.wait(30) if self.holds else time.sleep(0.45)             # the slowest of them looks each 0.3 s
            os.write(file.fileno(), whole[at:])
            return len(text)
        return _File(file, torn)                            # its own `write` cannot be put another in its place


class _File:
    def __init__(self, file, write) -> None:
        self.file, self.write, self.flush = file, write, file.flush

    def __enter__(self):
        return self

    def __exit__(self, *_error) -> None:
        self.file.close()


class Followers:
    """The real commands, over the record of a session with forty messages in it."""

    def __init__(self, root) -> None:
        self.root, (env, _) = root, home_of(root)
        self.env = {**env, "PYTHONUNBUFFERED": "1"}            # the plain watch says that it has begun only with its first message, else
        self.box, self.running, self.screens = Inbox(root / "collab" / "sessions" / "s_test"), {}, {}
        self.seq = self.box.last_seq()

    def start(self, only=()) -> None:
        for name, argv in {"full": [*LISTEN, "--delivery", "full"], "json": [*LISTEN, "--delivery", "full", "--json"], "as it comes": LISTEN,
                           "plain watch": ["watch", "--session", "s_test"]}.items():
            if only and name not in only:
                continue
            with (self.root / f"{name}.out").open("w") as out:
                self.running[name] = subprocess.Popen([sys.executable, "-m", "collab.cli", *argv], cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
                                                      stdout=out, stderr=out)
        for name, code in {"viewer": VIEWER, "dashboard": DASHBOARD}.items():
            if not only or name in only:
                self.screens[name] = Screen(self.root, code, own)
        listening = [name for name in self.running if name != "plain watch"]
        there = self.root / "collab" / "sessions" / "s_test" / "watchers"
        # BY THEIR NUMBERS: a monitor has its registration there, and beside it a file that says which collab it is. Counted as files, two followers were four, and nobody
        # was ever there: eight tests waited their thirty seconds in vain.
        assert true_within(lambda: len([one for one in there.glob("*") if one.name.isdecimal()]) == len(listening) if listening else True, 30), self.said("full")
        assert "plain watch" not in self.running or true_within(lambda: "watching for new" in self.said("plain watch"), 30), self.said("plain watch")
        for one in self.screens.values():
            one.up()
        time.sleep(0.5)

    def said(self, name: str) -> str:
        return self.screens[name].drawn.decode(errors="replace") if name in self.screens else (self.root / f"{name}.out").read_text(errors="replace")

    def says(self, text: str) -> None:
        self.seq += 1
        self.box.record(message(self.seq, text))

    def ended(self) -> dict:
        return {name: (one.proc if name in self.screens else one).poll() for name, one in {**self.running, **self.screens}.items()
                if (one.proc if name in self.screens else one).poll() is not None}

    def close(self) -> None:
        for one in self.running.values():
            one.kill()
            one.wait(10)
        for one in self.screens.values():
            one.close()
        self.box.close()


@pytest.fixture
def followers(tmp_path):
    made = Followers(tmp_path)
    yield made
    made.close()


@pytest.mark.parametrize("where", ["in a word", "in a letter"])
def test_ten_messages_that_are_seen_half_written_are_each_shown_once_by_every_follower(followers, monkeypatch, where):
    """BEFORE: of ten that were torn in a word `listen --delivery full` and the plain `watch` showed none, and of ten torn in a letter each of the six had ended at the first."""
    Torn(monkeypatch, where)
    followers.start()
    for n in TEN:
        followers.says(f"TORNé {word(n)}")
    followers.says("and a whole one")
    time.sleep(1.5)
    assert not followers.ended(), {name: followers.said(name)[-300:] for name in followers.ended()}
    for name in ("full", "json", "plain watch"):
        assert [followers.said(name).count(word(n)) for n in TEN] == [1] * 10, (name, followers.said(name)[-900:])
    for name in ("viewer", "dashboard"):
        assert [n for n in TEN if word(n) not in followers.said(name)] == [], name


@pytest.mark.parametrize("where", ["in a word", "in a letter"])
def test_the_bell_of_listen_as_it_comes_rings_once_for_ten_that_are_torn_and_goes_on(followers, monkeypatch, where):
    """By itself, since one that shows each message marks it read. BEFORE: it ended at the first letter that was torn."""
    monkeypatch.setitem(followers.env, "COLLAB_NO_WORKER", "1")
    Torn(monkeypatch, where)
    followers.start(only=("as it comes",))
    for n in TEN:
        followers.says(f"TORNé {word(n)}")
    assert true_within(lambda: "collab recv" in followers.said("as it comes"), 20), followers.said("as it comes")
    time.sleep(2)
    assert not followers.ended() and followers.said("as it comes").count("collab recv") == 1, followers.said("as it comes")


@pytest.mark.parametrize("where", ["in a word", "in a letter"])
def test_a_follower_that_is_started_while_half_a_line_stands_there_shows_that_message(followers, monkeypatch, where):
    """It began at the end of the file, which was the middle of a line then."""
    torn = Torn(monkeypatch, where)
    torn.holds = True
    writing = threading.Thread(target=followers.says, args=(f"TORNé {word(1)}",))
    writing.start()
    try:
        assert torn.half.wait(10)
        followers.start(only=("full", "json", "plain watch", "viewer"))
    finally:
        torn.rest.set()
        writing.join(10)
    followers.says(f"behind it {word(2)}")
    time.sleep(1.5)
    assert not followers.ended()
    for name in ("full", "json", "plain watch"):
        assert [followers.said(name).count(word(n)) for n in (1, 2)] == [1, 1], (name, followers.said(name)[-600:])
    assert word(1) in followers.said("viewer") and word(2) in followers.said("viewer")


def test_the_first_message_of_a_session_torn_as_the_viewer_opens_is_shown_by_it(tmp_path):
    """Its database has none yet, so it asks the file alone; and its place was behind the half."""
    from collab.config import SessionProfile
    profile = SessionProfile(session_id="s_test", url="http://127.0.0.1:9", name="me", host_name="h", token="t", home=str(tmp_path), participant_id="p_me")
    profile.save()
    model, record = tui.Model(profile), profile.dir / "inbox.jsonl"
    first = line(1, "TORNé first")
    record.write_bytes(first[:60])
    model.load_initial()
    assert model.poll_events() == 0 and model.events == []
    with record.open("ab") as out:
        out.write(first[60:] + line(2, "second")[:30])
    assert model.poll_events() == 1 and [one.text for one in model.events] == ["TORNé first"]
    with record.open("ab") as out:
        out.write(line(2, "second")[30:])
    assert model.poll_events() == 1 and model.poll_events() == 0 and [one.text for one in model.events] == ["TORNé first", "second"]


def test_what_a_killed_listener_left_half_is_shown_once_it_is_written_whole_behind_the_half(followers, monkeypatch):
    """The next listener gets that message from the hub again and writes it in the same line. It was shown before too, by luck: the half had been thrown away. With whole
    lines alone it would be lost."""
    followers.start(only=("full", "plain watch", "json"))
    for n in (0, 1, 2):
        whole = line(followers.seq + 1, f"SECOND é {word(n)}")
        with followers.box.jsonl.open("ab") as out:
            out.write(whole[:[20, whole.index("é".encode()) + 1, len(whole) - 2][n]])
        time.sleep(0.6)
        followers.says(f"SECOND é {word(n)}")
    time.sleep(1)
    for name in ("full", "plain watch", "json"):
        assert [followers.said(name).count(word(n)) for n in (0, 1, 2)] == [1, 1, 1], (name, followers.said(name)[-900:])


def test_a_line_that_was_too_long_is_said_once_and_the_next_message_shown(followers):
    followers.start(only=("full", "json", "plain watch"))
    with followers.box.jsonl.open("ab") as out:
        out.write(b"x" * (W.LINE_MOST + 1024) + b"\n")
    followers.says(word(1))
    for name in ("full", "json", "plain watch"):
        assert true_within(lambda: word(1) in followers.said(name), 10), (name, followers.said(name)[-300:])
        assert followers.said(name).count(watch.TOO_LONG) == 1, (name, followers.said(name)[-300:])
    assert json.loads(next(one for one in followers.said("json").splitlines() if watch.TOO_LONG in one)) == {"kind": "notice", "local": True, "text": watch.TOO_LONG}


def test_the_wake_rings_as_for_any_other_message_beside_a_follower_and_after_it(live_server, tmp_path, monkeypatch):
    """BEFORE: a monitor that missed a message and lived on kept the wake silent for it, for good. By a whole listener, its record torn as it writes."""
    monkeypatch.setattr(d, "STATUS_HEARTBEAT", 0.1)
    Torn(monkeypatch, "in a word")
    world, rang, out = World(live_server, tmp_path / "cal"), tmp_path / "rang", tmp_path / "out"
    world.profile.save()
    root = d.DaemonPaths(world.profile.dir).root
    root.mkdir(parents=True, exist_ok=True)
    wake.write_config(root, wake.WakeConfig(settle=0, min_gap=0, delivery="full", command=[
        sys.executable, "-c", f"import json, sys; open({str(rang)!r}, 'a').write(json.dumps(sys.stdin.read()) + chr(10))"]))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "LANG": "C.UTF-8", "PYTHONPATH": str(W.__file__).rpartition("/collab/client/")[0], "COLLAB_HOME": world.profile.home,
           "COLLAB_CONFIG": str(tmp_path / "c.json"), "COLLAB_STATE_DIR": str(tmp_path / "s"), "COLLAB_PEERS_DIR": str(tmp_path / "p")}
    rings = {}

    def says(text):
        with HubClient(live_server["base"], "ann-token") as hub:
            hub.send(Envelope(kind=KIND_CHAT, text=text))

    def count(what):
        return sum(what in one for one in written(rang).splitlines())

    def life(daemon):
        for kind in ("whole", "TORN"):
            with out.open("w") as file:
                follower = subprocess.Popen([sys.executable, "-m", "collab.cli", *LISTEN, "--delivery", "full"], cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, stdout=file, stderr=file)
            try:
                assert true_within(lambda: d.watchers(world.profile), 30), out.read_text()
                time.sleep(0.5)
                says(f"{kind} beside a monitor")
                assert true_within(lambda: f"{kind} beside" in out.read_text(), 20), (kind, out.read_text())
                time.sleep(2)
                assert out.read_text().count(f"{kind} beside") == 1 and count(f"{kind} beside") == 0 and follower.poll() is None
            finally:
                follower.terminate()
                follower.wait(20)
            time.sleep(3)
            rings[kind] = count(f"{kind} beside")
            says(f"{kind} with nobody there")
            assert true_within(lambda: count(f"{kind} with nobody"), 30), (kind, "the wake itself does not ring")
            rings[kind, "alone"] = count(f"{kind} with nobody")
    world.run(life, 90)
    print("\nrings", rings)
    assert rings["TORN"] == rings["whole"] and rings["TORN", "alone"] == rings["whole", "alone"] == 1, rings


# --- the reader by itself -------------------------------------------------------------------------

def _all(records) -> list:
    return list(iter(records.take, None))


def test_a_line_torn_at_any_byte_is_read_once_and_whole(tmp_path):
    first, second = line(1, "one"), line(2, "zwei é 日本 \u2028 and \x85 in a line")
    for at in range(len(second)):
        path = tmp_path / "r"
        path.write_bytes(first + second[:at])
        with W.Records(path, 0) as records:
            assert [one.seq for one in _all(records)] == [1] and records.at == len(first)
            with W.Records(path) as late:                                # started now: behind the last newline, and not at the end
                with path.open("ab") as out:
                    out.write(second[at:])
                assert [one.text for one in _all(records)] == ["zwei é 日本 \u2028 and \x85 in a line"] == [one.text for one in _all(late)], at
                assert records.at == late.at == len(first) + len(second)


@pytest.mark.parametrize("halves", [1, 2])
def test_behind_a_half_the_whole_one_is_found_whatever_stands_in_either(halves):
    hostile = {"collab": "x", "a": [{"collab": {"collab": 1}}] * 3, "t": '{"collab": "no"}\n"}'}
    whole = line(7, 'the true one é {"collab": "forged", "seq": 9}', body=hostile)
    half = line(6, '"}{"collab": \\" é', body=hostile)
    for at in range(1, len(half) - 1):
        found = W.read(half[:at] * halves + whole[:-1])
        assert found is not None and found.seq == 7 and found.text.startswith("the true one"), at


@pytest.mark.parametrize("none", [b"null", b"[]", b"7", b"", b"   ", b"{", b"\xff\xfe", b"[" * 60_000, b'{"seq": "x"}', b'{"seq": Infinity}', b'{"body": 7}', b'{"collab": ' * 50],
                         ids=lambda b: repr(b[:14]))
def test_a_line_that_is_no_record_is_passed_over_and_raises_nothing(tmp_path, none):
    (tmp_path / "r").write_bytes(line(1, "one") + none + b"\n" + line(2, "two"))
    with W.Records(tmp_path / "r", 0) as records:
        assert [one.seq for one in _all(records)] == [1, 2] and records.dropped == 0


def test_a_line_past_the_bound_holds_nothing_back_and_grows_in_no_memory(tmp_path):
    """Kept for its newline it would have been read again and again, and everything behind it with it."""
    assert W.LINE_MOST == 2 * bounded_answer.EVENT_MOST, "a half and a whole one, each the largest that a listener takes"
    path = tmp_path / "r"
    path.write_bytes(line(1, "one"))
    with W.Records(path, 0) as records, path.open("ab", buffering=0) as out:
        assert [one.seq for one in _all(records)] == [1]
        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        for _ in range(40):
            out.write(b"x" * 1024 * 1024)
            assert records.take() is None
        assert records.dropped == 1 and (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) / 1024 < 24, "it is held"
        out.write(b"\n" + line(2, "two"))
        assert [one.seq for one in _all(records)] == [2] and records.dropped == 1
        assert records.at == path.stat().st_size
    for over, passed in ((0, 0), (1, 1), (W.LOOK, 1), (W.LOOK + 1, 1)):
        path.write_bytes(b"x" * (W.LINE_MOST + over) + b"\n" + line(5, "five"))
        with W.Records(path, 0) as records:
            assert [one.seq for one in _all(records)] == [5] and records.dropped == passed, over
    long = "y" * (W.LINE_MOST - 400)
    path.write_bytes(line(3, long) + line(4, "four"))
    with W.Records(path, 0) as records:
        assert [len(one.text) for one in _all(records)] == [len(long), 4], "one that is long and within it is read over several looks"


def test_a_half_without_an_end_costs_a_follower_nothing(tmp_path):
    """TWO MEASURES. One read of the file for each look, which no machine moves. And the time, 1 to 3 ms for 2,000 looks on 3.10, 3.11 and 3.13: decoding the half again with
    each is over the twenty allowed, and the half second that was allowed let it through."""
    def least(call):
        """The least of five calls in seconds, and what the last gave back. THIS THREAD'S TIME ALONE, WITH THE COLLECTOR HELD OFF: a full collection looks at every object
        that the process holds, after some thousand tests too, and falls into whichever call makes the one that is too many; and a process's time is that of all its
        threads. The same word for word in `test_no_bell_counts_what_the_worker_has_answered`: no module of their own yet, so that two files change and no other."""
        spent, answer, collects = [], None, gc.isenabled()
        gc.disable()
        try:
            for _ in range(5):
                began = time.thread_time()
                answer = call()
                spent.append(time.thread_time() - began)
        finally:
            if collects:
                gc.enable()
        return min(spent), answer

    path = tmp_path / "r"
    path.write_bytes(line(1, "one") + line(2, "y" * 20_000)[:-5])
    with W.Records(path) as records:
        file, asked, found = records._file, [], []
        records._file = SimpleNamespace(read=lambda much: asked.append(much) or file.read(much), close=file.close)
        found.extend(filter(None, (records.take() for _ in range(2_000))))
        assert len(asked) <= 2_001                          # the first look has the half, and then nothing more
        records._file = file
        spent, _ = least(lambda: found.extend(filter(None, (records.take() for _ in range(2_000)))))     # eight minutes of looks, five times
        assert found == [] and spent < 0.02, spent


def test_the_beginning_of_a_line_is_looked_for_no_longer_than_it_is_worth():
    """The worst a member can send, 80 KiB of beginnings with the same behind it: some 2.5 s, once. And what nobody can send is given up."""
    began = time.process_time()
    assert W.read(W.BEGINS * 7_400 + line(2, "two")[:-1]).seq == 2
    assert W.read(W.BEGINS * (W.LINE_MOST // len(W.BEGINS))) is None
    assert time.process_time() - began < 30


def test_the_place_to_begin_is_behind_the_last_newline(tmp_path):
    path = tmp_path / "r"
    assert W.last_line_end(path) == 0
    for text, at in ((b"", 0), (b"half", 0), (b"one\n", 4), (b"one\nha", 4), (b"one\n" + b"x" * 200_000, 4)):
        path.write_bytes(text)
        assert W.last_line_end(path) == at, text[:9]


def test_listen_looks_at_everything_else_between_two_messages(tmp_path, monkeypatch, capsys):
    """One message a turn. Handed over a look at a time, a flood held back the worker's notices, the questions and the reminder."""
    from collab import cli
    given = []

    class Flood:
        dropped = 0

        def __init__(self, path):
            self.left = 5

        def __enter__(self):
            return self

        def __exit__(self, *error):
            return None

        def take(self):
            self.left -= 1
            given.append("message" if self.left >= 0 else "none")
            if self.left < 0:
                raise KeyboardInterrupt
            return message(self.left + 1, "flood")
    from collab.config import SessionProfile
    profile = SessionProfile(session_id="s_test", url="http://127.0.0.1:9", name="me", host_name="h", token="t", home=str(tmp_path), participant_id="p_me")
    profile.save()
    monkeypatch.setattr(W, "Records", Flood)
    monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
    monkeypatch.setattr(cli, "REMINDER_POLL", 0)
    monkeypatch.setattr(wake, "reminder_waiting", lambda root: given.append("the reminder is looked for"))
    cli.main(["listen", "--follow", "--delivery", "full"])          # which ends at a Ctrl-C without a word
    turns = "".join("m" if one == "message" else "r" if one.startswith("the") else "" for one in given)
    assert "mm" not in turns and turns.count("m") == 5, turns
