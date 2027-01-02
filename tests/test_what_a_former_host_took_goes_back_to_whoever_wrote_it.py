"""A host that was started from a backup took messages and comments after the session had moved. Their authors were told how many, and
the words lay in a database that nobody opened. Now each author who is connected gets their own back, whole; their machine looks which of
them the session has, and `collab again` shows them all.

NOTHING SENDS THEM AGAIN. It did, for a day, and a second reader had it say things twice, to somebody else and in an open room: a message has
no identity that two hosts share. What a reader asks here is whether somebody can be given words that are not theirs, whether
anybody is told LESS than before for the sake of the words, and whether a wrong guess hides anything."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from collab import cli, held_cli, succession, wake
from collab.client import given_back, host_term, operations
from collab.client.hub_client import HubClient, HubError
from collab.compatibility import request_headers
from collab.config import SessionProfile
from collab.server import held_here, tell_authors
from collab.server.app import create_app
from collab.server.store import Store
from test_a_restored_host_lists_what_it_alone_holds import ask, member, silent_successor
from test_a_returning_host_does_not_republish import machine  # noqa: F401 – the fixture
from test_those_whose_requests_a_restored_host_took_are_told import _profile
from whole_daemon import World, until

V1 = "/ext/collab/v1"
OLD, ANOTHER = succession.new_signing_key(), succession.new_signing_key()


@pytest.fixture()
def fork(live_server, tmp_path, monkeypatch):
    """The session's host is a real hub; the former host's file is a copy of its file, with writes of its own from there on.
    `old(who, …)` is written at the former host, `new(who, …)` at the session's, whose term is 1 and so the former one's is 0."""
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    store = live_server["store"]
    tokens, ids = {"alice": live_server["host_token"]}, {"alice": store.participants()[0].id}
    for name in ("ann", "bob"):
        tokens[name] = f"token-of-{name}-" + "x" * 24
        ids[name] = store.add_participant(name, tokens[name], meta={"orchestration": 1}).id
    profiles = {}
    for name in tokens:
        profiles[name] = SessionProfile(session_id="s_test", url=live_server["base"], name=name, host_name="alice", token=tokens[name],
                                        participant_id=ids[name], is_host=False, home=str(tmp_path / name))
        profiles[name].save(make_current=False)
    here = Path(profiles["alice"].dir)
    with sqlite3.connect(here / "hub.db") as there, sqlite3.connect(store.path) as now:
        now.backup(there)
    there.close()
    now.close()
    former = Store(here / "hub.db")
    begun = {"seq": former.max_seq(), "at": 0.0}
    app = create_app(store=former, session_id="s_test", host_name="alice", public_url="http://testserver")
    acting = {}
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: acting["now"])
    with TestClient(app) as old, httpx.Client(base_url=live_server["base"], timeout=10) as new:
        def write(client, who, path, body):
            r = client.post(V1 + path, json=body, headers=request_headers(tokens[who]))
            assert r.status_code == 200, r.text
            return r.json()

        def events(who):
            return tellings(here / "hub.db", held_here.taken(here / "hub.db", begun), ids[who])

        def back(who, telling="a" * 16, term=0):
            """The former host's telling, as it is signed, taken in by `who`; and the session's host is asked."""
            for some in events(who):
                doc = {"session": "s_test", "term": term, "to": ids[who], "words": some, "telling": telling, "since": begun["seq"]}
                given_back.heard(profiles[who], json.dumps({**doc, "signature": succession.sign(OLD[0], given_back.EVENT, doc)}),
                                 succession.Term(term, OLD[1]))
            with connect(who) as hub:
                given_back.ask(profiles[who], hub)
            return given_back.rows(profiles[who].dir)

        def connect(who):
            return HubClient(live_server["base"], tokens[who], session="s_test", state_dir=profiles[who].dir)

        def run(who, *argv):
            acting["now"] = profiles[who]
            args = cli.build_parser().parse_args(list(argv))
            return args.func(args)

        def lets_go():
            held_here._list(SimpleNamespace(dir=here, db_path=here / "hub.db", session_id="s_test"), live_server["base"], begun, None, [])

        def seen(who="alice"):
            r = new.get(f"{V1}/history?limit=500", headers=request_headers(tokens[who]))
            return [e for e in r.json()["events"] if e["kind"] == "chat"]
        yield SimpleNamespace(old=lambda *a: write(old, *a), new=lambda *a: write(new, *a), events=events, back=back, run=run, begun=begun,
                              connect=connect, lets_go=lets_go, seen=seen, ids=ids, store=store, former=former, profiles=profiles, dir=here,
                              sql=lambda text, *values: _sql(former, text, values))
    former.close()


def tellings(database, rows, who):
    with sqlite3.connect(database) as db:
        rooms = {row[0] for row in db.execute("SELECT name FROM rooms WHERE private = 1")}
        found = list(tell_authors.pieces(db, tell_authors.by_author(rows).get(who, []), who, rooms))
    db.close()
    return found


def _sql(store, text, values):
    with store._lock:
        store._db.execute(text, values)
        store._db.commit()


def telling(words, *, key=OLD, session="s_x", to="p_ann", term=3, **more):
    doc = {"session": session, "term": term, "to": to, "words": words, "telling": "a" * 16, "since": 5, **more}
    return json.dumps({**doc, "signature": succession.sign(key[0], given_back.EVENT, doc)})


def words(**more):
    return {"kind": "message", "from": "p_ann", "seq": 7, "at": "2026-12-20T14:03:00+00:00", "text": "hers", "room": "general", "to_id": "",
            "to": "", **more}


@pytest.fixture()
def ann(tmp_path):
    profile = SimpleNamespace(session_id="s_x", participant_id="p_ann", dir=tmp_path / "ann")
    profile.dir.mkdir()
    return profile


# --- the whole of it --------------------------------------------------------------------------------

def test_a_member_who_is_connected_gets_their_own_words_and_no_others(machine, tmp_path):  # noqa: F811
    """A hub process on the restored file, and a whole listener of ann's. Bob is not connected."""
    who, bob = member(machine), member(machine, "bob")
    new, proves = silent_successor(machine)
    p = machine.start()
    hers = _profile(machine, who, tmp_path / "ann")
    said = [("/messages", {"text": "in the room, " + "w" * 7_900, "room": "general"}), ("/messages", {"text": "to bob alone", "to": "bob"}),
            ("/tasks", {"action": "propose", "id": "T_hers", "title": "a task"}),
            ("/comments", {"subject": "task", "id": "T_hers", "text": "a comment"})]

    def meanwhile(listener):
        for path, body in said:
            assert ask(machine, who, "POST", path, body).status_code == 200
        assert ask(machine, bob, "POST", "/messages", {"text": "bobs, to ann", "to": "ann"}).status_code == 200
        new.key = proves
        assert p.wait(timeout=60) == 0
        until(lambda: operations.Outbox(hers.dir).path.exists() and len(given_back.rows(hers.dir)) == 3, "the words", 10)
    World.run(SimpleNamespace(profile=hers), meanwhile)
    rows = given_back.rows(hers.dir)
    assert {(r["kind"], r["text"]) for r in rows} == {("message", said[0][1]["text"]), ("message", "to bob alone"), ("comment", "a comment")}
    assert {r["state"] for r in rows} == {"heard"} and {r["since"] for r in rows} == {rows[0]["since"]} and rows[0]["since"] < min(r["seq"] for r in rows)
    # COUNTED ONCE: what came with its words is not in the count beside them.
    assert operations.Outbox(hers.dir).untold() == [], "and none is said while words may still be on their way"
    until(lambda: operations.Outbox(hers.dir).untold(), "the notice", 15)
    [count] = operations.Outbox(hers.dir).untold()
    assert count["others"]["kinds"] == {"tasks": 1}
    assert operations.Outbox(hers.dir).figures()["given_back"] == 3
    assert not any(b"POST" in r.split(b"\r\n")[0] for r in new.raw), "and nothing was sent"


def test_what_is_not_found_is_told_once_and_all_of_it_is_shown_whole(fork, capsys):
    long = "".join(f"{n:07d} " for n in range(1000))
    fork.new("ann", "/tasks", {"action": "propose", "id": "T_1", "title": "x"})
    fork.old("ann", "/tasks", {"action": "propose", "id": "T_1", "title": "x"})
    fork.old("ann", "/rooms", {"name": "side", "private": True, "members": []})
    fork.old("ann", "/messages", {"text": long, "room": "general"})
    fork.old("ann", "/messages", {"text": "yes, do it", "to_id": fork.ids["bob"], "thread": "th_question", "held_s": 6_600})
    fork.old("ann", "/messages", {"text": "a private word", "room": "side"})
    fork.old("ann", "/messages", {"text": "in both", "room": "general"})
    fork.new("ann", "/messages", {"text": "in both", "room": "general"})
    fork.old("ann", "/comments", {"subject": "task", "id": "T_1", "text": "on the task"})
    rows = fork.back("ann")
    assert [r["state"] for r in rows] == ["missing"] * 3 + ["there", "missing"]
    box = operations.Outbox(fork.profiles["ann"].dir)
    [row] = box.untold()
    line = operations.describe_untold(row)
    assert "4 messages and 1 comment that a former host of this session names as yours" in line and "That they are yours is its word" in line
    assert "The same words by you are in the session for 1 of them, which may be these or others" in line
    # 2.5.0'S OWN SENTENCE, for whoever has this line alone; and an agent is not to act on it by itself.
    assert "Look at the conversation and the board first: what did arrive would be there twice" in line and "says again only what they tell it to" in line
    assert "yes, do it" not in line and "`collab send`" not in line
    box.told(row["op_id"])
    assert box.untold() == [] and box.figures()["given_back"] == 5
    before = fork.seen(), fork.seen("bob")
    assert fork.run("ann", "again") == 0
    shown = capsys.readouterr().out
    assert shown.startswith("Given back by a former host") and "Collab sends none of them again. Look at the conversation and the board first" in shown
    assert "says again only what they tell it to" in shown
    for says in (long.strip(), f"message to bob alone ({fork.ids['bob']})  in thread th_question  taken", "after it had waited 1 h 50 min on your machine",
                 "message in the private room #side", "a private word", "comment on task T_1", "in both", "the same words are in the session"):
        assert says in shown, says
    assert box.figures()["given_back"] == 0, "looked at, and `collab status` has done"
    assert fork.run("ann", "again") == 0 and long.strip() in capsys.readouterr().out, "and they are there to be read again"
    assert (fork.seen(), fork.seen("bob")) == before, "and nothing was sent"


def test_asked_to_send_one_it_says_that_it_does_not_and_what_to_do(fork, capsys):
    """An agent that had read of it in an older page would take silence for «sent»."""
    fork.old("ann", "/messages", {"text": "hers", "room": "general"})
    [row] = fork.back("ann")
    assert fork.run("ann", "again", row["id"]) == 1
    said = " ".join(capsys.readouterr().err.split())
    assert "nothing was sent" in said and "`collab send`" in said and fork.seen() == []


# --- whose words -----------------------------------------------------------------------------------

def test_a_row_whose_author_was_changed_is_given_to_nobody(fork):
    """In the database an event names its author twice. One changed, and bob's private word went to ann as her own."""
    fork.old("bob", "/messages", {"text": "bobs, to alice alone", "to": "alice"})
    fork.sql("UPDATE events SET sender_id=? WHERE kind='chat'", fork.ids["ann"])
    assert fork.events("ann") == fork.events("bob") == []


def test_a_row_changed_in_both_places_is_shown_as_that_hosts_word(fork, capsys):
    """Whoever changes both is believed by the host, which has nothing else to go by. It is no more than shown."""
    fork.old("bob", "/messages", {"text": "I approve the deploy", "room": "general"})
    fork.sql("UPDATE events SET sender_id=?, payload=json_set(payload, '$.fromId', ?) WHERE kind='chat'", fork.ids["ann"], fork.ids["ann"])
    fork.back("ann")
    assert fork.run("ann", "again") == 0 and "That they are yours is that host's word" in " ".join(capsys.readouterr().out.split()) and fork.seen() == []


def test_words_of_a_private_room_go_to_their_author_alone(fork):
    fork.old("bob", "/rooms", {"name": "side", "private": True, "members": ["ann"]})
    fork.old("ann", "/messages", {"text": "in private", "room": "side"})
    assert fork.events("bob") == fork.events("alice") == [] and fork.events("ann")[0][0]["private"] is True


def test_only_the_host_of_this_feed_is_believed_and_only_for_this_member(ann):
    host = succession.Term(3, OLD[1])
    good = json.loads(telling([words()]))
    for what, data, of in (
            ("another key", telling([words()], key=ANOTHER), host), ("another host's feed", telling([words()]), succession.Term(3, ANOTHER[1])),
            ("another term", telling([words()], term=4), host), ("a host that proved nothing", telling([words()]), None),
            ("changed since", json.dumps({**good, "words": [words(text="not hers")]}), host), ("unsigned", json.dumps({**good, "signature": ""}), host),
            ("signed as the other event", json.dumps({**(d := {k: v for k, v in good.items() if k != "signature"}),
                                                      "signature": succession.sign(OLD[0], "former-host", d)}), host),
            ("another session", telling([words()], session="s_y"), host), ("for bob", telling([words()], to="p_bob"), host),
            ("bobs, to her", telling([words(**{"from": "p_bob"})]), host), ("no json", "{", host), ("no telling", telling([words()], telling="A" * 16), host),
            ("no number", telling([words()], since=-1), host), ("a number that is none", telling([words()], since=True), host)):
        assert given_back.heard(ann, data, of) == 0 and given_back.rows(ann.dir) == [], what
    assert given_back.heard(ann, telling([words()]), host) == 1 and given_back.heard(ann, telling([words()]), host) == 0


@pytest.mark.parametrize("bad", [{"kind": "op"}, {"text": ""}, {"text": "x" * 8_001}, {"text": 7}, {"seq": True}, {"seq": 2 ** 70}, {"at": "soon"},
                                 {"at": "2026-12-20T14:03:00"}, {"at": "1999-01-01T00:00:00+00:00"}, {"room": ["general"]}, {"to_id": "p" * 129}, {"thread": 7},
                                 {"thread": "t" * 129}, {"held_s": -1}, {"held_s": "long"},
                                 {"kind": "comment", "subject": "ops", "about": "T_1"}, {"kind": "comment", "subject": "task", "about": "../x"}])
def test_what_is_not_in_the_form_is_dropped_and_the_rest_is_kept(ann, bad):
    given_back.heard(ann, telling([words(**bad), words(seq=9), "x", None]), succession.Term(3, OLD[1]))
    assert [r["seq"] for r in given_back.rows(ann.dir)] == [9]


def test_what_it_keeps_has_an_end(ann, monkeypatch):
    monkeypatch.setattr(given_back, "MOST_CHARACTERS", 40)
    given_back.heard(ann, telling([words(seq=n, text="x" * 15) for n in range(1, 9)]), succession.Term(3, OLD[1]))
    assert len(given_back.rows(ann.dir)) == 2
    monkeypatch.setattr(given_back, "MOST", 3)
    monkeypatch.setattr(given_back, "MOST_CHARACTERS", 4_000)
    given_back.heard(ann, telling([words(seq=n) for n in range(10, 20)]), succession.Term(3, OLD[1]))
    assert len(given_back.rows(ann.dir)) == 3


def test_nothing_of_the_old_hosts_moves_a_cursor(ann):
    dirt = "red \x1b[2J\x07\nand a second line"
    given_back.heard(ann, telling([words(text=dirt, room="r\x1b[2J\nx", thread="t\x1b[2J", to="b\x07", to_id="p\x1b[2J")]), succession.Term(3, OLD[1]))
    head, *text = given_back.shown(given_back.rows(ann.dir))
    assert "\x1b" not in head + text[0] and "\x07" not in head + text[0] and "\n" not in head and "\nand a second line" in text[0]


def test_after_thirty_days_they_are_gone_from_the_list_and_then_from_the_disk(ann, monkeypatch):
    given_back.heard(ann, telling([words()]), succession.Term(3, OLD[1]))
    now = time.time()
    monkeypatch.setattr(given_back.time, "time", lambda: now + 29 * 86_400)
    assert len(given_back.rows(ann.dir)) == 1
    monkeypatch.setattr(given_back.time, "time", lambda: now + 31 * 86_400)
    assert given_back.rows(ann.dir) == []
    # FROM THE FILE TOO, at the listener's next look: private words lay there until another former host spoke, which may be never.
    assert b"hers" in (ann.dir / "operations.db").read_bytes()
    given_back.due(ann)
    assert b"hers" not in (ann.dir / "operations.db").read_bytes()


# --- what is counted --------------------------------------------------------------------------------

def test_the_same_words_are_found_one_for_one(fork):
    for text in ("again", "yes", "yes", "only there"):
        fork.old("ann", "/messages", {"text": text, "room": "general"})
    for who, text in (("ann", "again"), ("ann", "yes"), ("bob", "only there")):        # somebody else's is not ann's
        fork.new(who, "/messages", {"text": text, "room": "general"})
    assert [(r["text"], r["state"]) for r in fork.back("ann")] == [("again", "there"), ("yes", "there"), ("yes", "missing"), ("only there", "missing")]


def test_the_session_is_asked_from_where_the_two_records_part(fork):
    """Asked from the number that ann's had at the old host, its copy in the session was below that and not looked at: others had written to the
    old host before her, and both number by themselves."""
    for n in range(5):
        fork.old("bob", "/messages", {"text": f"bobs {n}", "room": "general"})
    fork.old("ann", "/messages", {"text": "deploy now", "room": "general"})
    fork.new("ann", "/messages", {"text": "deploy now", "room": "general"})
    [row] = fork.back("ann")
    assert row["state"] == "there"


def test_the_host_that_gave_them_back_is_not_asked_whether_it_has_them(fork):
    """Started once more, it serves until it hears of its successor. It has them all: they counted as being in the session, and nobody was told."""
    fork.old("ann", "/messages", {"text": "hers", "room": "general"})
    fork.new("ann", "/messages", {"text": "hers", "room": "general"})
    [row] = fork.back("ann", term=1)                        # the host that answers is of term 1 as well
    assert row["state"] == "heard" and not given_back.due(fork.profiles["ann"])
    host_term.remember(fork.profiles["ann"].dir, succession.Term(2, ANOTHER[1]), "http://127.0.0.1:2")
    assert given_back.due(fork.profiles["ann"])


@pytest.mark.parametrize("then", ["another host", "no answer"])
def test_a_host_that_changes_while_it_is_asked_has_said_nothing(fork, monkeypatch, then):
    fork.old("ann", "/messages", {"text": "hers", "room": "general"})
    real = HubClient.replay_page

    def changes(self, *a, **kw):
        page = real(self, *a, **kw)
        if then == "no answer":
            raise HubError("cannot read replay from the hub")
        monkeypatch.setattr(HubClient, "check_host", lambda self, **kw: setattr(self, "served_by", succession.Term(9, ANOTHER[1])))
        return page
    monkeypatch.setattr(HubClient, "replay_page", changes)
    if then == "no answer":
        with pytest.raises(HubError):
            fork.back("ann")
    else:
        fork.back("ann")
    assert [r["state"] for r in given_back.rows(fork.profiles["ann"].dir)] == ["heard"], "and is asked at the next look"


def test_a_very_long_record_is_looked_through_for_so_long_and_no_longer(ann, monkeypatch):
    """Past 400,000 events it failed each time, and the listener read all of it again every three seconds."""
    given_back.heard(ann, telling([words(text="early"), words(seq=9, text="late")]), succession.Term(3, OLD[1]))
    asked = []

    class Endless:
        served_by = succession.Term(4, ANOTHER[1])

        def check_host(self, force=False):
            pass

        def replay_page(self, after, *, through=None):
            asked.append(after)
            return {"events": [{"fromId": "p_ann", "kind": "chat", "text": "early", "room": "general"}] if after == 5 else [], "cursor": after + 200, "through": 10 ** 9}
    given_back.ask(ann, Endless())
    assert len(asked) == given_back.PAGES and [r["state"] for r in given_back.rows(ann.dir)] == ["there", "partly"]
    assert "not found in the part of the session that was looked through" in " ".join(given_back.shown(given_back.rows(ann.dir)))
    given_back.heard(ann, telling([words(seq=10, text="later")]), succession.Term(3, OLD[1]))
    asked.clear()
    clock = iter(range(0, 10_000, 7))
    monkeypatch.setattr(given_back.time, "monotonic", lambda: next(clock))
    given_back.ask(ann, Endless())
    assert len(asked) <= 4, "nor longer than its seconds, and the outbox waits behind it"


def _count(ann, telling_of, **kinds):
    now = int(time.time())
    said = {"session": "s_x", "term": 3, "to": "p_ann", "ids": [], "others": {"kinds": kinds, "first": now - 60, "last": now}, "telling": telling_of}
    from collab.client import former_host
    former_host.heard(ann, json.dumps({**said, "signature": succession.sign(OLD[0], "former-host", said)}), succession.Term(3, OLD[1]))


def test_the_count_is_said_without_what_came_whole_and_only_of_the_same_telling(ann, monkeypatch):
    """By the host, 1,000 kept from the first time that a backup was put back hid 300 of the second: no words, no count, nobody told."""
    box, now = operations.Outbox(ann.dir), time.time()
    monkeypatch.setattr(given_back, "MOST", 4)
    _count(ann, "a" * 16, messages=4)
    given_back.heard(ann, telling([words(seq=n, text=f"first {n}") for n in range(1, 5)]), succession.Term(3, OLD[1]))
    _count(ann, "b" * 16, messages=3, tasks=1)
    given_back.heard(ann, telling([words(seq=n, text=f"second {n}") for n in (4, 5, 6)] , telling="b" * 16), succession.Term(3, OLD[1]))
    assert box.untold() == [] and box.figures()["notices"] == 0, "the words may still be on their way"
    monkeypatch.setattr(operations.time, "time", lambda: now + 10)
    assert [row["others"]["kinds"] for row in box.untold()] == [{"messages": 3, "tasks": 1}] and box.figures()["notices"] == 1


def test_words_told_a_second_time_are_kept_once_and_in_neither_count(ann, monkeypatch):
    box, now = operations.Outbox(ann.dir), time.time()
    for which in ("a" * 16, "b" * 16):
        _count(ann, which, messages=1)
        given_back.heard(ann, telling([words()], telling=which), succession.Term(3, OLD[1]))
    monkeypatch.setattr(operations.time, "time", lambda: now + 10)
    assert len(given_back.rows(ann.dir)) == 1 and box.untold() == [], "they came whole, both times"


# --- nobody is told less than 2.5.0 told them --------------------------------------------------------

def _told(directory, monkeypatch, after=0.0):
    now = time.time()
    with monkeypatch.context() as m:
        m.setattr(operations.time, "time", lambda: now + after)
        return [operations.describe_untold(row) for row in operations.Outbox(directory).untold()]


def test_whoever_never_meets_a_later_host_is_told_all_the_same(ann, monkeypatch):
    """The count was taken off for the words, and the words waited for a host to be asked about them: 60 messages, the new host out of reach,
    and not a line where 2.5.0 had one. Within ten seconds, and once."""
    _count(ann, "a" * 16, messages=2)
    given_back.heard(ann, telling([words(seq=1, text="one"), words(seq=2, text="two")]), succession.Term(3, OLD[1]))
    assert _told(ann.dir, monkeypatch, 8) == [] and given_back.PATIENCE <= 10
    [line] = _told(ann.dir, monkeypatch, 10.1)
    assert "2 messages that a former host" in line and "may not be in the session" in line and "The same words" not in line
    now, box = time.time(), operations.Outbox(ann.dir)
    monkeypatch.setattr(operations.time, "time", lambda: now + 11)
    [row] = box.untold()
    given_back.heard(ann, telling([words(seq=3, text="three")]), succession.Term(3, OLD[1]))
    monkeypatch.setattr(operations.time, "time", lambda: now + 60)              # the line took a minute to arrive
    box.told(row["op_id"])
    [later] = box.untold()
    assert later["words"]["messages"] == 1, "and what has come meanwhile is not marked with it"
    box.told(later["op_id"])
    assert box.untold() == []


def test_whoever_was_removed_at_the_new_host_is_told_all_the_same(fork, monkeypatch):
    fork.old("ann", "/messages", {"text": "hers", "room": "general"})
    fork.store.revoke(fork.ids["ann"])
    with contextlib.suppress(HubError):
        fork.back("ann")
    assert [r["state"] for r in given_back.rows(fork.profiles["ann"].dir)] == ["heard"]
    [line] = _told(fork.profiles["ann"].dir, monkeypatch, 11)
    assert "1 message that a former host" in line


@pytest.mark.parametrize("thread, state", [("th_lunch", "missing"), ("th_delete_it", "there"), (None, "missing")])
def test_the_same_words_in_another_thread_are_not_these(fork, thread, state):
    """«yes» to one question hid the lost «yes» to another."""
    fork.old("ann", "/messages", {"text": "yes", "room": "general", "thread": "th_delete_it"})
    fork.new("ann", "/messages", {"text": "yes", "room": "general", "thread": thread})
    assert [r["state"] for r in fork.back("ann")] == [state]


@pytest.mark.parametrize("many, says", [(1, "The same words by you are in the session, which may be these or others."), (2, "are in the session for all 2, which")])
def test_where_all_were_found_a_line_is_said_as_well(fork, monkeypatch, many, says):
    """It is a guess: two equal «yes» in one room are one of them. Nothing at all was said then, and nobody had a reason to look."""
    for n in range(many):
        fork.old("ann", "/messages", {"text": f"yes {n}", "room": "general"})
        fork.new("ann", "/messages", {"text": f"yes {n}", "room": "general"})
    assert {r["state"] for r in fork.back("ann")} == {"there"}
    [line] = _told(fork.profiles["ann"].dir, monkeypatch)
    assert says in line and operations.Outbox(fork.profiles["ann"].dir).figures()["given_back"] == many


def test_a_host_that_repeats_itself_costs_nothing_that_grows(ann, monkeypatch):
    """Each repeat of a known row made it longer, a thousand of them in one event: at 6.8 MB one more event took 20 s of processor, and a
    write to the outbox waited 8.7 s of its 10. NOW, measured at a load of 18: an event of a thousand repeats takes 7 to 12 ms of
    processor, the two hundredth as the first, and past the fourth telling it does not take the outbox's lock at all: a write beside two
    hundred of them waited 43 ms at the most.

    HELD TO WHAT DOES NOT GROW, the last twenty beside the first twenty, each by its middle: 0.84 to 1.13 between the halves of forty runs. And
    the middle of all to twenty times what it was. NOT THE LONGEST: a full collection of Python's falls into whichever round is due, and costs by all
    that the process of the tests holds. With 3 million objects it was 198 ms of a round of 213, and the middle 12; a run on GitHub was red by
    one of 438 beside a middle of 9 (2026-12-28). The product promises nothing of a single round but that it leaves the lock alone."""
    given_back.heard(ann, telling([words()]), succession.Term(3, OLD[1]))
    locked, real, took = [], operations.Outbox._db, []
    monkeypatch.setattr(operations.Outbox, "_db", lambda self: (locked.append(1), real(self))[1])
    for n in range(100):
        began = time.thread_time()
        given_back.heard(ann, telling([words()] * 1_000, telling=f"{n:016x}"), succession.Term(3, OLD[1]))
        took.append(time.thread_time() - began)
    first, last, middle = (sorted(some)[len(some) // 2] for some in (took[:20], took[-20:], took))
    assert last < 3 * first and middle < 0.2, f"{first * 1e3:.0f} ms at first, {last * 1e3:.0f} at last, {middle * 1e3:.0f} in the middle"
    assert len(locked) == 3
    [row] = given_back.rows(ann.dir)
    assert row["telling"].split() == ["a" * 16, *(f"{n:016x}" for n in range(3))] and (ann.dir / "operations.db").stat().st_size < 100_000
    # AND WHERE A ROW IS LONG ALL THE SAME, written by a build of before: it is looked at once for an event, and not for each repeat in it.
    with sqlite3.connect(ann.dir / "operations.db") as db:
        db.execute("UPDATE former_host_words SET telling=?", ("a" * 4_000_000,))
    db.close()
    took = []
    for letter in "bcd":                                        # the least of three, for the same reason
        began = time.thread_time()
        given_back.heard(ann, telling([words()] * 1_000, telling=letter * 16), succession.Term(3, OLD[1]))
        took.append(time.thread_time() - began)
    assert min(took) < 0.5, took


def test_so_many_of_one_telling_are_looked_at(ann, monkeypatch):
    monkeypatch.setattr(given_back, "_row", lambda one, me, real=given_back._row, seen=[]: (seen.append(1), len(seen) > 1_000 and pytest.fail("read on"), real(one, me))[2])
    given_back.heard(ann, telling([words(seq=n) for n in range(1, 1_100)]), succession.Term(3, OLD[1]))
    assert len(given_back.rows(ann.dir)) == 1_000


def test_the_record_is_read_to_where_it_was_as_the_question_began(ann):
    """While others write, its end moved on with each page, and the question ended by the clock alone."""
    given_back.heard(ann, telling([words()]), succession.Term(3, OLD[1]))
    asked = []

    class Grows:
        served_by = succession.Term(4, ANOTHER[1])

        def check_host(self, force=False):
            pass

        def replay_page(self, after, *, through=None):
            asked.append(through)
            return {"events": [], "cursor": after + 200, "through": 1_000 + 200 * len(asked)}
    given_back.ask(ann, Grows())
    assert set(asked[1:]) == {1_200} and len(asked) == 6 and given_back.rows(ann.dir)[0]["state"] == "missing"


def test_so_much_is_shown_at_once_and_only_that_is_looked_at(ann, monkeypatch, capsys):
    """All of it, up to two million characters, was cut by an agent's tool, and `collab status` was silent from then on."""
    from collab import goal_cli
    given_back.heard(ann, telling([words(seq=n, text=f"number {n}.", at=f"2026-12-20T14:{n:02d}:00+00:00") for n in range(1, 60)]), succession.Term(3, OLD[1]))
    box, args = operations.Outbox(ann.dir), SimpleNamespace(request=None, all=False)
    goal_cli.run_again(args, ann)
    said = capsys.readouterr().out
    assert "number 1." in said and "number 50." in said and "number 51." not in said and "9 that nobody has looked at yet" in said
    assert box.figures()["given_back"] == 9
    goal_cli.run_again(args, ann)
    said = capsys.readouterr().out
    assert "number 51." in said and "number 59." in said and "number 50." not in said and box.figures()["given_back"] == 0
    goal_cli.run_again(args, ann)
    said = capsys.readouterr().out
    assert "number 10." in said and "number 59." in said and "number 9." not in said, "all looked at: the last ones"
    goal_cli.run_again(SimpleNamespace(request=None, all=True), ann)
    said = capsys.readouterr().out
    assert "number 1." in said and "number 59." in said
    monkeypatch.setattr(given_back, "AT_ONCE_CHARACTERS", 5)
    assert len(given_back.some_of(given_back.rows(ann.dir))) == 1, "one, however long"


def test_a_message_by_a_name_alone_is_not_shown_as_said_in_a_room(ann):
    given_back.heard(ann, telling([words(to="bob")]), succession.Term(3, OLD[1]))
    assert "message to bob alone (no id: whoever had that name)" in given_back.shown(given_back.rows(ann.dir))[0]


def test_collab_status_says_that_they_wait(ann, tmp_path):
    """In words, and for a program also where nothing else waits. With no wake and no monitor nothing else tells anybody."""
    import subprocess
    import sys
    from test_a_restored_host_lists_what_it_alone_holds import CLI
    given_back.heard(ann, telling([words()]), succession.Term(3, OLD[1]))
    home = tmp_path / "home"
    profile = SessionProfile(session_id="s_x", url="http://127.0.0.1:9", name="ann", host_name="h", token="t", home=str(home), participant_id="p_ann")
    profile.save(make_current=True)
    (profile.dir / "operations.db").write_bytes((ann.dir / "operations.db").read_bytes())
    for more in ([], ["--json"]):
        run = subprocess.run([sys.executable, "-c", CLI, "status", *more], cwd=tmp_path, capture_output=True, text=True, timeout=60,
                             stdin=subprocess.DEVNULL, env={**os.environ, "NO_COLOR": "1", "COLLAB_HOME": str(home)})
        if more:
            assert json.loads(run.stdout)["operations"]["given_back"] == 1, run.stderr
        else:
            assert "GIVEN BACK BY A FORMER HOST: 1 message(s)" in " ".join(run.stdout.split()), run.stdout + run.stderr


# --- the listener ----------------------------------------------------------------------------------

def _listener(ann, monkeypatch):
    from collab.client import daemon
    d = daemon.Daemon.__new__(daemon.Daemon)
    d.profile, d._feed_host = ann, succession.Term(3, OLD[1])
    return d


async def test_a_host_that_gives_back_without_end_does_not_fill_the_listener(ann, monkeypatch):
    """Each telling is a quarter of a megabyte at the most, and forty are taken in at once."""
    import asyncio
    d, begun, go = _listener(ann, monkeypatch), [], threading.Event()
    monkeypatch.setattr(given_back, "heard", lambda profile, data, host: (begun.append(len(data)), go.wait(20))[0] or 0)
    d._hear_words_given_back("x" * (given_back.MOST_DATA + 1))
    assert not d._words_given_back
    for _ in range(d.WORDS_GIVEN_BACK * 3):
        d._hear_words_given_back("{}")
    assert len(d._words_given_back) == d.WORDS_GIVEN_BACK
    go.set()
    await asyncio.gather(*d._words_given_back)


async def test_the_session_is_asked_once_a_minute_and_after_what_waited_here_has_gone(ann, monkeypatch):
    """At every look at the outbox its record was read through again. And a message that was still on its way was told as missing."""
    from collab.client import hub_client
    d, done = _listener(ann, monkeypatch), []
    ann.url, ann.token = "http://127.0.0.1:1", "t"
    given_back.heard(ann, telling([words()]), succession.Term(3, OLD[1]))
    host_term.remember(ann.dir, succession.Term(4, ANOTHER[1]), "http://127.0.0.1:2")
    monkeypatch.setattr(operations.Outbox, "due", lambda self, **kw: ["op_1"])
    monkeypatch.setattr(operations, "send", lambda *a, **kw: (done.append("sent"), {})[1])
    monkeypatch.setattr(given_back, "ask", lambda profile, hub: (done.append("asked"), 0)[1])

    class Hub:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
    monkeypatch.setattr(hub_client, "HubClient", Hub)
    for _ in range(3):
        d._send_outbox()
        await d._outbox_sending
    assert done == ["sent", "asked", "sent", "sent"]


async def test_what_waits_goes_out_though_the_module_of_the_words_does_not_load(ann, monkeypatch):
    """It is loaded only once there are such words, and that may be after the files were replaced under the listener. The next version's did not fit, and at each look
    nothing at all left the outbox (played with a real listener, 2026-12-28)."""
    from collab import client
    from collab.client import hub_client
    d, done = _listener(ann, monkeypatch), []
    ann.url, ann.token = "http://127.0.0.1:1", "t"
    given_back.heard(ann, telling([words()]), succession.Term(3, OLD[1]))
    monkeypatch.setattr(operations.Outbox, "due", lambda self, **kw: ["op_1"])
    monkeypatch.setattr(operations, "send", lambda *a, **kw: (done.append("sent"), {})[1])

    class Hub:
        def __init__(self, *a, **kw): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
    monkeypatch.setattr(hub_client, "HubClient", Hub)
    monkeypatch.delattr(client, "given_back")
    monkeypatch.setitem(sys.modules, "collab.client.given_back", None)      # an ImportError for whoever asks
    d._send_outbox()
    await d._outbox_sending
    assert done == ["sent"]


async def test_a_look_right_after_the_hub_is_back_says_so_to_the_kept_reports(ann, monkeypatch):
    """Else a report waits for the pause of its last try, up to a minute, at a hub that answers."""
    from collab.client import kept_reports
    d, told = _listener(ann, monkeypatch), []
    with operations.Outbox(ann.dir)._db() as db:
        db.execute(kept_reports._TABLE)
    monkeypatch.setattr(kept_reports, "make", lambda profile, *, back=False: told.append(back))
    d._outbox_back = True
    for _ in range(2):
        d._send_outbox()
        await d._outbox_sending
    assert told == [True, False]


@pytest.mark.parametrize("reaches", [True, False])
async def test_they_start_no_new_agent_where_each_wake_is_one(ann, monkeypatch, reaches):
    """A turn of this member's would have been spent on a former host's word. It waits for `collab listen`, as its count does."""
    from collab.client import daemon
    given_back.heard(ann, telling([words()]), succession.Term(3, OLD[1]))
    with sqlite3.connect(ann.dir / "operations.db") as db:
        db.execute("UPDATE former_host_words SET state='missing'")
    db.close()
    assert len(operations.Outbox(ann.dir).untold()) == 1
    woken = []
    monkeypatch.setattr(wake, "reaches_an_open_session", lambda command: reaches)
    d = _listener(ann, monkeypatch)
    d.waker = SimpleNamespace(failed_at=0, last_attempt=0, retry_pause=0, last_delivery=0, config=lambda: SimpleNamespace(enabled=True, command=["x"]))
    monkeypatch.setattr(daemon, "watchers", lambda profile: [])

    async def wakes(self, batch, line):
        woken.append(line)
    monkeypatch.setattr(daemon.Daemon, "_wake", wakes)
    assert await d._maybe_request_notice() is reaches
    if reaches:
        await d._waking
    assert len(woken) == int(reaches)


def test_what_a_listener_did_not_keep_before_it_was_killed_is_in_the_count(ann, monkeypatch):
    """The count is kept first. Killed between two tellings of words, it has some, and the count says how many it has not."""
    box, now = operations.Outbox(ann.dir), time.time()
    _count(ann, "a" * 16, messages=5)
    given_back.heard(ann, telling([words(seq=1), words(seq=2)]), succession.Term(3, OLD[1]))
    monkeypatch.setattr(operations.time, "time", lambda: now + 10)
    assert [row["others"]["kinds"] for row in operations.Outbox(ann.dir).untold()] == [{"messages": 3}] and box.path.exists()


# --- the host's side ------------------------------------------------------------------------------

def test_the_host_gives_so_much_and_the_rest_is_counted(fork, monkeypatch):
    for n in range(5):
        fork.old("ann", "/messages", {"text": f"{n}" * 100, "room": "general"})
    monkeypatch.setattr(tell_authors, "IN_ONE", 700)
    assert [len(some) for some in fork.events("ann")] == [2, 2, 1]
    monkeypatch.setattr(tell_authors, "WORDS", 3)
    assert sum(map(len, fork.events("ann"))) == 3
    monkeypatch.setattr(tell_authors, "CHARACTERS", 200)
    assert sum(map(len, fork.events("ann"))) == 2
    monkeypatch.setattr(tell_authors, "RECORD", 100)
    assert fork.events("ann") == [], "and no record that no hub has written is read into memory"


def test_nobody_is_told_less_for_the_sake_of_the_words(tmp_path, monkeypatch, caplog):
    """Member by member in two seconds, 24 of a hundred that had written much were told and 76 heard nothing at all, not even of their requests.
    Everybody hears that first. Then the words, in turns: whoever wrote most does not have it all."""
    import asyncio
    from collab.protocol import Envelope
    from collab.server.hub import Hub
    store = Store(tmp_path / "hub.db")
    succession.host_key(tmp_path)
    who = [store.add_participant(f"m{n}", f"token-{n}-" + "x" * 24).id for n in range(30)]
    for n in range(40):
        store.append(Envelope(kind="chat", sender="m", sender_id=who[0], room="general", text=f"{n}" + "w" * 7_000))
    monkeypatch.setattr(tell_authors, "IN_ONE", 7_500)
    for one in who[1:]:
        store.append(Envelope(kind="chat", sender="m", sender_id=one, room="general", text="one word"))
    rows, got, real = held_here.taken(store.path, {"seq": 0, "at": 0}), [], tell_authors.pieces

    def slow(*a):
        for some in real(*a):
            time.sleep(0.03)
            yield some
    monkeypatch.setattr(tell_authors, "pieces", slow)

    async def run():
        starts, hub = [], Hub(store, session_id="s", host_name="m0")
        tell = tell_authors.install(SimpleNamespace(on_event=lambda name: starts.append), hub, store, "s")
        await starts[0]()

        async def feed(one, sub):
            while True:
                item = await sub.queue.get()
                got.append((one, item.event, item))
        feeds = [asyncio.create_task(feed(one, await hub.subscribe(one))) for one in who]
        began = time.monotonic()
        await asyncio.to_thread(tell, rows, 7)
        assert time.monotonic() - began < tell_authors.WITHIN + 0.5
        for one in feeds:
            one.cancel()
    asyncio.run(run())
    store.close()
    kinds = [event for _, event, _ in got]
    assert kinds[:30] == ["former-host"] * 30 and {one for one, *_ in got[:30]} == set(who)
    turns = [one for one, event, _ in got if event == given_back.EVENT]
    assert set(turns[:30]) == set(who) and len(turns) > 30
    assert {item["since"] for _, event, item in got if event == given_back.EVENT} == {7}
    # IT ENDS BY ITS OWN CLOCK, and says so: cut off from outside, nobody knew how many had been told.
    assert "1 of 30 member(s) were not given back all their words in time" in caplog.text and "30 of them heard so on their feed" in caplog.text


def test_the_number_that_is_signed_is_the_last_that_the_session_was_known_to_have(fork):
    """Handed on as nothing, words said BEFORE the cut were found for words that were lost after it. Kept by the test at its source: from the
    list, through the telling, to the question."""
    given = []
    for n in range(5):
        fork.old("ann", "/messages", {"text": f"yes {n}", "room": "general"})
    held_here.tell(SimpleNamespace(dir=fork.dir, db_path=fork.dir / "hub.db", session_id="s_test"), "", {"seq": 3, "at": 0.0}, None,
                   lambda rows, since: given.append((since, min(row["seq"] for row in rows if "seq" in row))))
    assert given == [(3, 4)]


def test_the_largest_telling_is_one_that_a_listener_takes():
    """Each character of such a message is twelve in JSON."""
    one = words(text="\U0001f600" * 8_000)
    assert tell_authors.IN_ONE + len(json.dumps(one)) < given_back.MOST_DATA
    assert (tell_authors.WORDS, tell_authors.CHARACTERS, tell_authors.EVENT) == (given_back.MOST, given_back.MOST_CHARACTERS, given_back.EVENT)


# --- the restored host's own machine --------------------------------------------------------------

def held_says(fork, capsys, *argv):
    code = fork.run("alice", "held", *argv)
    said = capsys.readouterr()
    return code, said.out + said.err


def test_its_person_reads_them_there_and_nothing_is_sent_or_changed(fork, monkeypatch, capsys):
    fork.old("ann", "/messages", {"text": "w" * 100 + " the end", "room": "general"})
    fork.old("ann", "/messages", {"text": "between us", "to": "bob"})
    fork.old("bob", "/tasks", {"action": "propose", "id": "T_bobs", "title": "a task", "detail": "and all of its detail"})
    fork.lets_go()
    fork.store.revoke(fork.ids["bob"])
    def files():                            # and not the listener's own note of which host it met
        return {f.name: f.read_bytes() for f in fork.dir.iterdir() if f.name.startswith(("hub.db", "held-here"))}
    before = files()
    code, listed = held_says(fork, capsys)
    assert code == 0 and "w" * 80 in listed and "the end" not in listed and "between us" not in listed
    assert "not in the session any more: bob" in listed and "ann" not in listed.split("not in the session any more")[1].splitlines()[0]
    # AN AGENT THERE is told that something was said between others, and a person at a terminal reads it.
    code, shown = held_says(fork, capsys, "show", "--all")
    assert "the end" in shown and "a task\n\nand all of its detail" in shown and "between others" in shown and "between us" not in shown
    assert "between us" not in held_says(fork, capsys, "show", "--all", "--json")[1]
    from collab import memory_cli
    monkeypatch.setattr(memory_cli, "a_person", lambda: True)
    assert "between us" in held_says(fork, capsys, "show", "--all")[1]
    assert len(before) >= 2 and files() == before and fork.seen() == []


@pytest.mark.parametrize("name", [held_here.FILE, "hub.db", "hub.db-wal", "hub.db-shm", "hub.db-journal", "."])
def test_a_file_that_somebody_else_could_have_written_is_refused(fork, capsys, name):
    fork.old("ann", "/messages", {"text": "written by ann", "room": "general"})
    fork.lets_go()
    path = fork.dir / name
    path.touch()
    before = path.stat().st_mode & 0o777 & ~0o022           # of a file made here the umask has decided, and under Ubuntu's the group may write to it
    home = Path(fork.profiles["alice"].home)
    for bit, door in ((0o002, 0o755), (0o020, 0o755), (0o020, 0o710), (0o002, 0o701)):
        path.chmod(before | bit)
        home.chmod(door)
        code, said = held_says(fork, capsys)
        assert code == 1 and "written by other users" in said and "chmod go-w" in said and "written by ann" not in said
    # BEHIND A CLOSED DOOR nobody else comes to it, and so collab keeps its state directory: with an open umask its own folder was refused.
    home.chmod(0o700)
    assert "written by ann" in held_says(fork, capsys)[1]
    home.chmod(0o755)
    path.chmod(before)
    assert "written by ann" in held_says(fork, capsys)[1]


def test_a_door_that_somebody_else_can_open_is_none(fork, monkeypatch, capsys, tmp_path):
    """Closed at 0700 by another user, who can open it. And one with a link in it to a folder that stands open."""
    fork.old("ann", "/messages", {"text": "written by ann", "room": "general"})
    fork.lets_go()
    home, folder = Path(fork.profiles["alice"].home), Path(fork.profiles["alice"].dir)
    home.chmod(0o700)
    assert held_cli._closed(home)
    with monkeypatch.context() as m:
        real = os.getuid()
        m.setattr(held_cli.os, "getuid", lambda: real + 1)
        assert not held_cli._closed(home)
    outside = tmp_path / "shared"
    folder.parent.rename(outside)
    folder.parent.symlink_to(outside)
    folder.chmod(0o777)
    code, said = held_says(fork, capsys)
    assert code == 1 and "written by other users" in said and "written by ann" not in said


def test_a_file_of_another_user_and_a_link_are_refused(fork, monkeypatch, capsys, tmp_path):
    fork.old("ann", "/messages", {"text": "hers", "room": "general"})
    fork.lets_go()
    with monkeypatch.context() as m:
        real = os.getuid()
        m.setattr(held_cli.os, "getuid", lambda: real + 1)
        with pytest.raises(held_cli.HeldRefused, match="belongs to another user"):
            held_cli.gather(fork.profiles["alice"])
    path = fork.dir / held_here.FILE
    path.rename(tmp_path / "elsewhere.json")
    path.symlink_to(tmp_path / "elsewhere.json")
    code, said = held_says(fork, capsys)
    assert code == 1 and "cannot be opened as a file of your own" in said


def test_a_list_that_does_not_agree_with_the_database_shows_no_words(fork, capsys):
    """Put back from a backup once more, the same place in the record holds another message, and it stood under the first one's author."""
    fork.old("ann", "/messages", {"text": "written by ann", "room": "general"})
    fork.lets_go()
    fork.sql("UPDATE events SET sender_id=? WHERE kind='chat'", fork.ids["bob"])
    code, said = held_says(fork, capsys)
    assert "put back since" in said and "written by ann" not in said


@pytest.mark.parametrize("then", ["", "bob, of what ann had made of it"])
def test_a_description_that_somebody_else_has_changed_is_not_shown_as_the_authors(fork, capsys, then):
    fork.old("bob", "/tasks", {"action": "propose", "id": "T_1", "title": "bobs title", "detail": "bobs detail"})
    fork.old("ann", "/tasks", {"action": "claim", "id": "T_1"})
    fork.old("ann", "/tasks", {"action": "update", "id": "T_1", "detail": "what ann made of it"})
    if then:                                                # the last word is the author's, and part of it is hers all the same
        fork.old("bob", "/tasks", {"action": "update", "id": "T_1", "detail": then})
    fork.lets_go()
    said = held_says(fork, capsys, "show", "--all")[1]
    assert "bobs title" in said and "somebody else has changed it since" in said and "what ann made of it" not in said and (not then or then not in said)


def test_an_agent_there_is_not_shown_what_was_said_in_a_private_room(fork, monkeypatch, capsys):
    """Only the direct message was looked at by a test. ALICE, whose machine it is, came into one of the rooms late: what was said before is
    others' as well."""
    fork.old("ann", "/rooms", {"name": "side", "private": True, "members": ["bob"]})
    fork.old("ann", "/rooms", {"name": "late", "private": True, "members": ["bob"]})
    fork.old("ann", "/messages", {"text": "a private word", "room": "side"})
    fork.old("ann", "/messages", {"text": "before she came", "room": "late"})
    fork.sql("INSERT INTO room_members (room, participant_id, since_seq, added_at) VALUES ('late', ?, ?, 0)", fork.ids["alice"], fork.former.max_seq())
    fork.old("ann", "/messages", {"text": "after she came", "room": "late"})
    fork.lets_go()
    from collab import memory_cli
    monkeypatch.setattr(memory_cli, "a_person", lambda: False)
    for argv in (("show", "--all"), ("show", "--all", "--json"), ()):
        _, said = held_says(fork, capsys, *argv)
        assert "a private word" not in said and "before she came" not in said and "after she came" in said, argv
    monkeypatch.setattr(memory_cli, "a_person", lambda: True)
    said = held_says(fork, capsys, "show", "--all")[1]
    assert "a private word" in said and "before she came" in said


def test_of_the_list_and_of_one_event_so_much_is_read(fork, monkeypatch):
    for n in range(4):
        fork.old("ann", "/messages", {"text": f"{n} " + "w" * (10 if n else 3_000), "room": "general"})
    fork.lets_go()
    monkeypatch.setattr(held_cli, "EVENT_BYTES", 2_000)
    rows = held_cli.gather(fork.profiles["alice"])
    assert [bool(row["text"]) for row in rows] == [False, True, True, True]
    monkeypatch.setattr(held_here, "MOST", 2)
    assert len(held_cli.gather(fork.profiles["alice"])) == 2


def test_a_list_that_no_hub_has_written_is_not_read_into_memory(fork, monkeypatch, capsys):
    fork.old("ann", "/messages", {"text": "hers", "room": "general"})
    fork.lets_go()
    monkeypatch.setattr(held_cli, "MOST_BYTES", 100)
    code, said = held_says(fork, capsys)
    assert code == 1 and "is larger than this reads" in said


def test_many_proposals_are_read_in_one_pass(fork, capsys):
    """For each all later events were read again: 6.9 s of processor for 2,000 of them, and any member can write them. 0.06 s now."""
    from collab.protocol import Envelope
    for n in range(2_000):
        fork.former.append(Envelope(kind="task", sender="ann", sender_id=fork.ids["ann"], room="general", text=f"task {n}",
                                    body={"action": "propose", "id": f"T_{n}"}))
    fork.lets_go()
    began = time.process_time()
    rows = held_cli.gather(fork.profiles["alice"])
    took = time.process_time() - began
    assert len(rows) == 2_000 and took < 1.0, f"{took:.2f} s"


def test_without_a_list_it_says_so_and_a_wrong_id_is_named(fork, capsys):
    assert held_says(fork, capsys)[0] == 0
    fork.old("ann", "/messages", {"text": "x", "room": "general"})
    fork.lets_go()
    code, said = held_says(fork, capsys, "show", "99999")
    assert code == 1 and "nothing by that id is held here: 99999" in said
    assert held_says(fork, capsys, "show")[0] == 2 and held_says(fork, capsys, "list", "1")[0] == 2
