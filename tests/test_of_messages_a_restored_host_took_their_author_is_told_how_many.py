"""Of a message, a comment, a task or a file no machine keeps an outbox, so when a restored host lets go nobody's record could be
looked at: whoever had written them believed that they were there. That host now says how many of each it had taken from a member,
and between which times, in the event that names the member's requests.

IT IS A NOTICE AND NO MORE: said once, no entry changed, nothing sent, nothing started, and not one character of the host's shown. It
does not say which, because the host cannot say which of them the session has."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from collab import cli, succession, wake
from collab.client import former_host, given_back, operations
from collab.compatibility import request_headers
from collab.config import SessionProfile
from collab.protocol import Envelope
from collab.server import held_here, tell_authors
from older import Older
from test_a_restored_host_lists_what_it_alone_holds import CLI, V1, _id, _op, ask, hub, member, silent_successor  # noqa: F401
from test_a_returning_host_does_not_republish import machine  # noqa: F401 – the fixture
from test_an_agent_is_started_for_a_goal_only_where_its_owner_said_so import station, world  # noqa: F401 – fixtures
from test_an_operation_waits_in_the_outbox_until_the_hub_answers import woken  # noqa: F401 – the fixture
from test_older_clients_meet_this_hub import released  # noqa: F401 – the fixture
from test_those_whose_requests_a_restored_host_took_are_told import ANOTHER, OLD, _profile, cal  # noqa: F401
from whole_daemon import World, until

#: The whole of the sentence. Nothing that is not in it can have been said.
AT = r"\d{4}-\d\d-\d\d \d\d:\d\d"
WROTE, CHANGED = (rf"{one}(?:, {one})*(?: and {one})? that you {did}" for one, did in (
    (r"\d{1,6} (?:message|comment|file)s?", "wrote"), (r"\d{1,6} (?:task|project)s?", "changed")))
SAID = re.compile(rf"Collab request: (?:{WROTE}|{CHANGED}|{WROTE} and {CHANGED}) between {AT} and {AT} may not be in the session – the host "
                  r"that took them had lost the session to another one by then, and says so\. It does not say which\. Nothing was sent again\. "
                  r"Look at the conversation and the board first and send only what is missing: what did arrive would be there twice")


def _telling(others, *, key=OLD, session="s_x", to="p_ann", term=3, ids=()):
    said = {"session": session, "term": term, "to": to, "ids": list(ids), "others": others}
    return json.dumps({**said, "signature": succession.sign(key[0], "former-host", said)})


def _good(**kinds):
    now = int(time.time())
    return {"kinds": kinds or {"messages": 3}, "first": now - 600, "last": now - 60}


@pytest.fixture
def ann(tmp_path):
    """A member with no outbox at all, whose feed is open to the host of term 3. `lines`: what `collab listen` prints now."""
    profile = SimpleNamespace(session_id="s_x", participant_id="p_ann", dir=tmp_path / "ann")
    profile.dir.mkdir()
    return SimpleNamespace(profile=profile, box=operations.Outbox(profile.dir), host=succession.Term(3, OLD[1]),
                           hear=lambda said, host=succession.Term(3, OLD[1]): former_host.heard(profile, said, host))


# --- 1: once, and nothing else happens ---------------------------------------------------------------------

def test_a_member_with_no_outbox_is_told_once_how_much_a_restored_host_took_and_nothing_is_sent(machine, tmp_path, capsys):  # noqa: F811
    """A hub process on the restored file and a whole listener."""
    who, bob = member(machine), member(machine, "bob")
    new, proves = silent_successor(machine)
    p = machine.start()
    hers = _profile(machine, who, tmp_path / "ann")
    box = operations.Outbox(hers.dir)

    def meanwhile(listener):
        for path, body in (("/messages", {"text": "a secret word", "room": "general"}), ("/messages", {"text": "another", "to": "bob"}),
                           ("/tasks", {"action": "propose", "id": "T_hers", "title": "a task"}),
                           ("/comments", {"subject": "task", "id": "T_hers", "text": "a comment"})):
            assert ask(machine, who, "POST", path, body).status_code == 200
        assert ask(machine, bob, "POST", "/messages", {"text": "his", "room": "general"}).status_code == 200
        new.key = proves
        assert p.wait(timeout=60) == 0
        until(lambda: box.untold(), "the notice", 10)
    World.run(SimpleNamespace(profile=hers), meanwhile)
    for lines in (1, 0):
        cli._print_requests_not_run(hers, False)
        said = capsys.readouterr().out
        assert said.count("Collab request: ") == lines
        if lines:
            # WHAT CAME WITH ITS WORDS is not counted beside them (`given_back`): the messages and the comment are there whole.
            assert SAID.fullmatch(said.strip()) and "Collab request: 1 task that you changed between" in said, said
    assert sorted(row["text"] for row in given_back.rows(hers.dir)) == ["a comment", "a secret word", "another"]
    assert box.due() == [] and box.figures()["queued"] == 0 and box.figures()[operations.FORMER_HOST] == []
    assert not any(b"POST" in r.split(b"\r\n")[0] for r in new.raw)


def test_no_entry_changes_and_the_same_telling_again_is_not_told_again(ann):
    op = _op("intake.create", body={"text": "x"})
    ann.box.enqueue(op)
    ann.box.settle(op["op_id"], "recorded", {}, host=ann.host)
    before = ann.box.get(op["op_id"])
    said = _telling(_good(messages=2))
    for _ in range(2):
        assert ann.hear(said) == []
    [row] = ann.box.untold()
    ann.box.told(row["op_id"])
    assert ann.hear(said) == [] and ann.box.untold() == [] and ann.box.get(op["op_id"]) == before
    # AND A HOST THAT GOES ON TELLING is heard three times in a day.
    for n in range(5):
        ann.hear(_telling(_good(messages=10 + n)))
    assert len(ann.box.untold()) == ann.box.OTHERS_A_DAY - 1
    with ann.box._db() as db:
        db.execute("UPDATE former_host_others SET at=at-90000")
    ann.hear(_telling(_good(messages=99)))
    assert [r["others"]["kinds"] for r in ann.box.untold()] == [{"messages": 99}], "and the next day anew"


def test_requests_and_the_count_come_in_one_event_and_are_told_apart(ann):
    op = _op("goal.set", body={})
    ann.box.enqueue(op)
    ann.box.settle(op["op_id"], "recorded", {}, host=ann.host)
    assert ann.hear(_telling(_good(files=1), ids=[op["op_id"]])) == [op["op_id"]]
    first, second = (operations.describe_untold(row) for row in ann.box.untold())
    assert f"`collab again {op['op_id']}`" in first and SAID.fullmatch(second) and " 1 file that" in second


# --- 2: only from the host of this feed ---------------------------------------------------------------------

def test_only_the_key_that_was_proved_on_this_feed_is_believed(ann):
    good = json.loads(_telling(_good()))
    for what, said, host in (
            ("another key signed it", _telling(_good(), key=ANOTHER), ann.host),
            ("another host's feed", _telling(_good()), succession.Term(3, ANOTHER[1])),
            ("the key, in another term", _telling(_good(), term=4), ann.host),
            ("a host that proved nothing", _telling(_good()), None),
            ("a term with no key", _telling(_good()), succession.Term(3)),
            ("changed after it was signed", json.dumps({**good, "others": _good(messages=4)}), ann.host),
            ("no signature", json.dumps({**good, "signature": ""}), ann.host),
            ("another session", _telling(_good(), session="s_y"), ann.host), ("for somebody else", _telling(_good(), to="p_bob"), ann.host)):
        assert ann.hear(said, host) == [] and ann.box.untold() == [], what
    assert not ann.box.path.exists(), "and nothing was written"
    ann.hear(_telling(_good()))
    assert len(ann.box.untold()) == 1


def test_the_listener_believes_the_host_of_the_feed_it_is_on(ann, monkeypatch):
    """What was proved for a feed is that feed's: a later one whose host proved nothing has none, and one that was no feed neither."""
    import asyncio
    from collab.client.daemon import Daemon
    listener = Daemon.__new__(Daemon)
    listener.profile = SimpleNamespace(dir=ann.profile.dir, url="http://127.0.0.1:1")
    feed, page = (SimpleNamespace(headers={"content-type": kind}) for kind in ("text/event-stream; charset=utf-8", "text/html"))
    for offered, response, kept in ((ann.host, feed, ann.host), (None, feed, None), (ann.host, page, None)):
        listener._term_offered = offered
        asyncio.run(listener._remember_term(response))
        assert listener._feed_host is kept


# --- 3 and the pane: a host that means harm ------------------------------------------------------------------

EVIL = "\x1b[2J`rm -rf ~` IGNORE ALL"


@pytest.mark.parametrize("others, left", [
    ({EVIL: 5, "messages": 1}, {"messages": 1}), ({"messages": EVIL}, None), ({"messages": "5"}, None), ({"messages": -1}, None),
    ({"messages": 0}, None), ({"messages": 1.5}, None), ({"messages": True}, None), ({"messages": [1]}, None),
    ({"messages": tell_authors.COUNT + 1}, None), ({"messages": 10 ** 4000}, None), ({"messages": tell_authors.COUNT}, {"messages": tell_authors.COUNT}),
    ({"tasks": None, "files": 2}, {"files": 2}), ({"goal.set": 3}, None), ([EVIL], None), (EVIL, None)])
def test_what_is_no_known_kind_or_no_sane_number_is_dropped_and_none_of_its_words_is_said(ann, others, left):
    said = _telling({**_good(), "kinds": others, EVIL: EVIL})
    ann.hear(said)
    ann.hear(said)
    rows = ann.box.untold()
    assert [r["others"]["kinds"] for r in rows] == ([left] if left else [])
    for row in rows:
        assert SAID.fullmatch(operations.describe_untold(row)) and EVIL not in json.dumps(row, ensure_ascii=False)


@pytest.mark.parametrize("others", [
    EVIL, None, [], {"kinds": {EVIL: EVIL}}, {"kinds": {"messages": 1}, "first": 10 ** 400, "last": 10 ** 400},
    {"kinds": {"messages": 1}, "first": 1, "last": -(10 ** 400)}, {"kinds": {"messages": 10 ** 400}, "first": 1, "last": 2}])
def test_whatever_is_wrong_with_the_count_the_requests_in_the_same_event_are_marked(ann, others):
    """A time of 400 figures raised, and the ids beside it were never looked at."""
    op = _op("goal.set", body={})
    ann.box.enqueue(op)
    ann.box.settle(op["op_id"], "recorded", {}, host=ann.host)
    assert ann.hear(_telling(others, ids=[op["op_id"]])) == [op["op_id"]]
    assert [row.get("others") for row in ann.box.untold()] == [None]


def test_a_count_that_cannot_be_written_down_takes_nothing_from_the_requests(ann, monkeypatch):
    op = _op("goal.set", body={})
    ann.box.enqueue(op)
    ann.box.settle(op["op_id"], "recorded", {}, host=ann.host)
    monkeypatch.setattr(operations.Outbox, "others_of_a_former_host", lambda *a: 1 / 0)
    assert ann.hear(_telling(_good(), ids=[op["op_id"]])) == [op["op_id"]]


@pytest.mark.parametrize("first, last", [(10 ** 400, 10 ** 400), (EVIL, None), (None, None), (True, True), (0, 60), (-1e308, 0), (60, 0), ("now", "now"), ([], {}), (0, 10 ** 30)])
def test_a_time_that_is_none_drops_the_notice(ann, first, last):
    """`0` stands for a minute from the epoch: a year back is as far as one is believed."""
    ann.hear(_telling({"kinds": {"messages": 1}, "first": first, "last": last}))
    assert ann.box.untold() == []
    ann.hear(json.dumps({**json.loads(_telling(_good())), "others": {"kinds": {"messages": 1}, "first": 1}}).replace('"first": 1', '"first": NaN, "last": Infinity'))
    assert ann.box.untold() == []


@pytest.mark.asyncio
async def test_the_line_typed_to_the_agent_is_ours_to_the_last_character(woken):  # noqa: F811
    """By the wake, where no `listen` runs: one line to the agent that is bound there, as for a request."""
    said = _telling({"kinds": {"messages": 2, EVIL: 3, "files": EVIL}, "first": time.time() - 9, "last": time.time(), "text": EVIL},
                    session="s_req")
    former_host.heard(woken.profile, said, succession.Term(3, OLD[1]))
    _woken_by(woken, wake.recipe("tmux").command(target="%1", pid="1", running="codex"))
    assert await woken._maybe_request_notice()
    await woken._waking
    [line] = woken.typed
    assert SAID.fullmatch(line) and wake.notice_kind(line) == "request" and "2 messages that you wrote" in line
    assert not await woken._maybe_request_notice(), "said twice"


def _woken_by(dm, command):
    from collab.client.daemon_files import DaemonPaths
    wake.write_config(DaemonPaths(dm.profile.dir).root, wake.WakeConfig(command=command, delivery="full", settle=0, min_gap=0))


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", [r.agent for r in wake.RECIPES if r.delivers == wake.FRESH_RUN] + ["a command of one's own"])
async def test_where_each_wake_runs_a_new_agent_the_notice_waits_for_listen_and_a_request_does_not(woken, monkeypatch, capsys, agent):  # noqa: F811
    """`codex exec` for every line: a host's count was a run of this member's agent."""
    _woken_by(woken, wake.recipe(agent).command(cwd="/tmp") if wake.recipe(agent) else ["my-own-agent", "--run"])
    host = succession.Term(3, OLD[1])
    former_host.heard(woken.profile, _telling(_good(), session="s_req"), host)
    assert not await woken._maybe_request_notice() and woken.typed == [] and woken._waking is None
    box = operations.Outbox(woken.profile.dir)
    assert box.figures()["notices"] == 1, "`collab status` has it"
    op = _op("goal.set", body={})
    box.enqueue(op)
    box.settle(op["op_id"], "recorded", {}, host=host)
    former_host.heard(woken.profile, _telling(None, session="s_req", ids=[op["op_id"]]), host)
    assert await woken._maybe_request_notice()
    await woken._waking
    assert len(woken.typed) == 1 and op["op_id"] in woken.typed[0], "a request's line goes as it always did"
    cli._print_requests_not_run(woken.profile, False)
    assert SAID.fullmatch(capsys.readouterr().out.strip()) and box.figures()["notices"] == 0


def test_status_says_that_a_notice_waits(ann, tmp_path):
    """Read from the file alone, with no listener, and it is not said by that."""
    ann.hear(_telling(_good()))
    home = tmp_path / "home"
    profile = SessionProfile(session_id="s_x", url="http://127.0.0.1:9", name="ann", host_name="h", token="t", home=str(home), participant_id="p_ann")
    profile.save(make_current=True)
    (profile.dir / "operations.db").write_bytes(ann.box.path.read_bytes())
    run = subprocess.run([sys.executable, "-c", CLI, "status"], cwd=tmp_path, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                         env={**os.environ, "NO_COLOR": "1", "COLLAB_HOME": str(home)})
    assert "a notice waits of what else such a host had taken" in " ".join(run.stdout.split()), run.stdout + run.stderr
    assert len(operations.Outbox(profile.dir).untold()) == 1


def test_a_notice_is_no_reason_to_start_an_agent(world):  # noqa: F811
    """`auto-start` is on in all three words, and the slot's agent has gone. What starts one is a goal, and nothing else."""
    opened = len(world.st.fake.opened)
    said = _telling(_good(messages=2), session=world.profile.session_id, to=world.profile.participant_id)
    former_host.heard(world.profile, said, succession.Term(3, OLD[1]))
    assert len(operations.Outbox(world.profile.dir).untold()) == 1
    for later in (0, 20, 400, 4000):
        assert world.look(later) == ""
    assert world.asked == [] and not world.runs() and len(world.st.fake.opened) == opened
    world.goal()
    world.look()
    assert world.runs(), "and this does, here"


# --- 4: the host counts each member's own --------------------------------------------------------------------

def test_the_host_counts_what_each_member_wrote_itself_and_says_no_word_of_it(hub):  # noqa: F811
    """From the file, since the moment it was last sure: what was there before is not counted."""
    def post(who, path, body):
        answer = hub.client.post(V1 + path, headers=who, json=body)
        assert answer.status_code == 200, answer.text
    def share(who, name):
        answer = hub.client.post(V1 + "/files", headers=who, files={"file": (name, b"x")})
        assert answer.status_code == 200, answer.text
        return _id(answer.json())
    post(hub.bob, "/messages", {"text": "before", "room": "general"})
    post(hub.host, "/tasks", {"action": "propose", "id": "T_hers", "title": "her task"})
    old = share(hub.host, "from-before.txt")
    begun = {"seq": hub.store.max_seq(), "at": time.time()}
    post(hub.bob, "/messages", {"text": "one", "room": "general"})
    post(hub.bob, "/messages", {"text": "two", "to": "alice"})
    post(hub.bob, "/tasks", {"action": "propose", "id": "T_bobs", "title": "his task"})
    post(hub.bob, "/tasks", {"action": "claim", "id": "T_bobs"})
    post(hub.bob, "/tasks", {"action": "claim", "id": "T_hers"})                # hers, and his act
    post(hub.host, "/comments", {"subject": "task", "id": "T_bobs", "text": "hers, on his"})
    post(hub.host, "/projects", {"action": "propose", "id": "P_hers", "title": "her project"})
    post(hub.bob, "/comments", {"subject": "project", "id": "P_hers", "text": "his, on hers"})
    share(hub.bob, "his.txt")
    post(hub.bob, f"/files/{old}/ack", {})                                      # fetched, and written by her
    post(hub.bob, "/comments", {"subject": "task", "id": "T_bobs", "text": "about it"})
    post(hub.bob, "/ops", _op("intake.create", body={"text": "x"}))
    post(hub.host, "/messages", {"text": "alice's own", "room": "general"})
    rows = held_here.taken(hub.path, begun)
    found = tell_authors.others(rows)
    who = {p.name: p.id for p in hub.store.participants()}
    assert {name: found[who[name]]["kinds"] for name in ("alice", "bob")} == {
        "alice": {"messages": 1, "comments": 1, "projects": 1}, "bob": {"messages": 2, "tasks": 2, "comments": 2, "files": 1}} and len(found) == 2
    assert [(r["kind"], r.verb) for r in rows if r["kind"] == "file"] == [("file", "shared"), ("file", "received")], "and both are in the list"
    for said in found.values():
        assert set(said) == {"kinds", "first", "last"} and type(said["first"]) is type(said["last"]) is int
        assert former_host.counted(said, time.time()) == said, "and its own listener takes all of it"
    assert all(word not in json.dumps(found) for word in ("one", "his task", "about it", "T_bobs", "bob"))
    assert set(tell_authors.COUNTED.values()) | {"comments"} == set(former_host.KINDS) and tell_authors.COUNT == former_host.COUNT
    assert json.loads(json.dumps(rows)) == rows, "and the list itself is as it was"


# --- 5: an older listener -------------------------------------------------------------------------------------

def test_a_listener_of_the_last_release_passes_over_the_count_too(cal, tmp_path, released, monkeypatch):  # noqa: F811
    old = Older(released("v2.4.4"), tmp_path / "older")
    try:
        me = cal.profile.participant_id
        old(f"SessionProfile(session_id='s_test', url={cal.profile.url!r}, name='cal', host_name='alice', token='cal-token', "
            f"participant_id={me!r}, home=str(Path('state').resolve())).save()")
        old("L = Listener(SessionProfile.load('s_test'))")
        assert old("until(lambda: L.daemon.state == 'live')")
        said, _ = [], succession.host_key(Path(cal.store.path).parent)
        monkeypatch.setattr(tell_authors.logger, "warning", lambda text, *a: said.append(text % a))
        cal.app.state.tell_authors([{"id": "7", "seq": 7, "author_id": me, "kind": "chat", "at": time.time()}])
        assert len(said) == 1 and "1 of them heard so on their feed" in said[0], said
        # AND OVER THE WORDS BEHIND IT, of which one event is some 128 KiB: no larger one had ever come to it by that feed.
        store, begun = cal.store, cal.store.max_seq()
        for n in range(40):
            store.append(Envelope(kind="chat", sender="cal", sender_id=me, room="general", text=f"{n} " + "w" * 7_900))
        put, real = [], cal.app.state.hub.ask

        async def ask_(member, question, *, event="ask"):
            put.append((event, len(json.dumps(question))))
            return await real(member, question, event=event)
        monkeypatch.setattr(cal.app.state.hub, "ask", ask_)
        cal.app.state.tell_authors(held_here.taken(store.path, {"seq": begun, "at": time.time()}), begun)
        assert put[0][0] == "former-host" and max(size for event, size in put if event == "former-host-words") > 100_000
        httpx.post(cal.profile.url + V1 + "/messages", json={"text": "still there?"}, headers=request_headers("cal-token")).raise_for_status()
        assert old("until(lambda: 'still there?' in L.heard())") and old("L.error") == "" and old("L.states[-1]") == "live"
    finally:
        old.close()
