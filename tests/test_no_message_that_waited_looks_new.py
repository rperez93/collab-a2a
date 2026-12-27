"""A message that waited on its sender's machine says so to everybody who reads it.

With the host out of reach and the conversation worker on, what was typed is kept and goes out when the host is back. The hub
stamps it as it arrives. Written at 01:24:46 and stored as 01:26:07 in the run that found this, it had nothing in it that told
the two apart; after a cut of three hours an agent would have acted on it as said that minute.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from types import SimpleNamespace

import httpx
import pytest

from collab import cli, held, worker
from collab.client.inbox import Inbox
from collab.client.worker_service import Conversation
from collab.protocol import Envelope
from test_only_the_users_own_orchestrator_speaks_as_the_user import VOICE, _sent, _started, ann, me  # noqa: F401 – fixtures

pytestmark = pytest.mark.usefixtures("claude_code_participant")

MARK = "[written 22 min before it reached the session]"
WORDS = "the build is green, go on"
API = "/ext/collab/v1"


@pytest.fixture
def lying(tmp_path, session):
    """A member whose worker keeps what is typed, and the hub it goes to when that is back."""
    store = worker.Store(tmp_path / "me")
    store.configure({"agent": "claude", "scope": "Coordinate"})
    daemon = SimpleNamespace(
        profile=SimpleNamespace(dir=tmp_path / "me", name="alice", participant_id="p_host", url="http://testserver",
                                token=session["host_token"], session_id=""),
        inbox=None, snapshot={"participants": []}, _http=None)

    def deliver():
        async def go():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=session["app"])) as http:
                daemon._http = http
                await Conversation(daemon)._flush_outbox_only(store, store.snapshot()["generation"])
        asyncio.run(go())
        return [e for e in session["store"].history(viewer=None, limit=50) if e.kind in ("chat", "file", "task")]

    return SimpleNamespace(store=store, deliver=deliver, hub=session["store"], root=tmp_path / "me", daemon=daemon)


def _aged(store, seconds, *, without=()):
    """As though it had been typed that long ago: the record's own stamp, and nothing of the clocks."""
    with store._db() as db:
        for row in db.execute("SELECT id,data FROM records WHERE kind='outbox'").fetchall():
            data = json.loads(row["data"])
            data["kept_at"].update(at=data["kept_at"]["at"] - seconds, wall=data["kept_at"]["wall"] - seconds)
            for key in without:
                data.pop(key, None)
            db.execute("UPDATE records SET data=?,created_at=created_at-? WHERE id=?", (json.dumps(data), seconds, row["id"]))


# -- what goes over, and where it comes to stand ---------------------------------------------------------------

def test_what_waited_says_how_long_and_stands_where_it_arrived(lying):
    """Put back among older messages by its time of writing, nobody who had read that far would ever have seen it."""
    lying.store.send(WORDS, to="", room="general")
    _aged(lying.store, 22 * 60 + 5)
    lying.hub.append(Envelope(kind="chat", sender="bob", sender_id="p_bob", text="said meanwhile"))
    meanwhile, late = lying.deliver()
    assert (late.text, late.held_s // 60, late.held_least) == (WORDS, 22, False)
    assert late.seq > meanwhile.seq and late.ts >= meanwhile.ts
    assert not lying.store.outbox()


def test_under_a_minute_says_nothing(lying):
    """A hub that is busy for a few seconds is no cut, and a mark on every other message would be read by nobody."""
    lying.store.send(WORDS, to="", room="general")
    _aged(lying.store, 55)
    (late,) = lying.deliver()
    assert late.held_s == 0 and late.words() == WORDS


@pytest.mark.parametrize("off_by", [-1200, 1200])
def test_a_clock_that_is_twenty_minutes_wrong_changes_nothing(lying, monkeypatch, off_by):
    """A time of day said by the sender would have been wrong by as much; and one that is SET while the message waits (a
    laptop that finds its time server again) would have added the correction to the wait."""
    lying.store.send(WORDS, to="", room="general")
    _aged(lying.store, 22 * 60 + 5)
    real = time.time
    monkeypatch.setattr(held.time, "time", lambda: real() + off_by)
    seconds = worker.held_for(lying.store.outbox()[0])["held_s"]
    assert seconds // 60 == 22


def test_a_restart_of_the_machine_does_not_make_words_new(monkeypatch):
    """The clock that nobody can set begins again with the machine: read across a restart it said «minus two days», or, with
    the machine up for longer than before, some minutes."""
    from collab.client import exclusive
    kept = {**held.stamp(), "boot": "another-boot"}
    kept["wall"] -= 7200
    monkeypatch.setattr(exclusive, "boot_id", lambda: "this-boot")
    monkeypatch.setattr(held, "clock", lambda: 600.0)
    assert held.waited(kept) in ((7200, False), (7201, False))
    # Its time of day was put back meanwhile: older than this boot, and no more is known.
    kept["wall"] += 9000
    assert held.waited(kept) == (600, True)
    assert held.mark(600, True) == "[written more than 10 min before it reached the session]"


@pytest.mark.parametrize("route", ["messages", "messages/by-id", "comments"])
@pytest.mark.parametrize("said", [-1, -0.5, True, "1320", [1320], held.HELD_MAX + 1, 1e300])
def test_the_hub_refuses_a_wait_that_cannot_be(client, session, host_headers, route, said):
    """The hub takes the wait as the sender's word. One that is negative, absurd or no number is a fault, and shown it would
    have been read as a fact."""
    before = session["store"].max_seq()
    got = client.post(f"{API}/{route}", headers=host_headers, json={
        "text": WORDS, "held_s": said, "to_id": session["store"].participants()[0].id if route.endswith("id") else None,
        "subject": "task", "id": "T_1"} if route != "messages" else {"text": WORDS, "held_s": said})
    assert got.status_code == 400 and "held_s" in got.json()["detail"], got.text
    assert session["store"].max_seq() == before


def test_a_standard_a2a_message_cannot_claim_a_wait(session):
    """The hub stamps what a part claims of itself (`executor._envelope_from_message`); this would have been the one field
    that came through unlooked at."""
    from collab.server.executor import _envelope_from_message
    from a2a.types import Message
    from google.protobuf.json_format import ParseDict
    message = ParseDict({"messageId": "m", "role": "ROLE_USER", "parts": [
        {"data": Envelope(kind="chat", text=WORDS, held_s=1320, held_least=True).to_dict()}]}, Message())
    assert _envelope_from_message(message, "bob").words() == WORDS


# -- everywhere it is read ----------------------------------------------------------------------------------------

def _surfaces(env, tmp_path, monkeypatch):
    """Each place that gives a message to a person or to an agent, and what it gives."""
    from collab import wake
    from collab.client import dashboard_json, tui, watch
    from collab.client.panels import Context, scene
    inbox = Inbox(tmp_path / "reader")
    try:
        inbox.record(env)
        (again,) = inbox.after(0)
        yield "recv", cli._format(again, False)
        yield "recv --json", json.loads(cli._format(again, True))["text"]
        followed = Envelope.from_dict(json.loads(inbox.jsonl.read_text().splitlines()[-1]))
        yield "listen", cli._format(followed, False)
        yield "listen --json", json.loads(cli._format(followed, True))["text"]
    finally:
        inbox.close()
    yield "who", Envelope.from_dict(env.for_reader()).render_line()
    yield "watch", watch.format_event(env, me="bob", width=200)
    yield "dashboard, bubbles", " ".join(row.text for row in tui.event_rows(env, 200, "bob"))
    yield "dashboard, plain", " ".join(row.text for row in tui.classic_rows(env, 200, "bob"))
    shown = dashboard_json.work({}, [env], "p_bob", "bob")["messages"]["rows"]
    yield "dashboard --json", shown[0]["text"]
    waker = wake.Waker(tmp_path / "reader", "s_test")
    monkeypatch.setattr(waker, "config", lambda: wake.WakeConfig(command=["true"], delivery="full"))
    assert waker.note(env)
    yield "the wake's prompt", waker.prompt(waker.take())


def test_every_reader_is_told_in_the_words_themselves(tmp_path, monkeypatch):
    """A field beside the words is what an agent in a hurry does not look at. ONE TEST THAT WALKS THEM ALL, since the next
    place that shows a message is the one that will forget."""
    env = Envelope(kind="chat", sender="ann", sender_id="p_ann", to="bob", to_id="p_bob", text=WORDS, seq=5, held_s=1325)
    for where, given in _surfaces(env, tmp_path, monkeypatch):
        assert MARK in given and given.index(MARK) < given.index("the build"), where
        assert given.count("[written") == 1, f"{where} says it twice"


@pytest.mark.asyncio
async def test_the_model_that_answers_for_an_agent_is_told_too(tmp_path, monkeypatch):
    """The conversation worker answers a peer by itself: of all readers the one that asks nobody whether the words are old."""
    root = tmp_path / "me"
    store = worker.Store(root)
    store.configure({"agent": "claude", "scope": "Coordinate"})
    inbox = Inbox(root)
    given = []

    async def model(*given_it, **by_name):
        given.append(json.dumps([given_it, by_name], default=str, ensure_ascii=False))
        return {"summary": "", "replies": [], "escalations": []}

    monkeypatch.setattr("collab.worker_runtime.run_turn", model)
    try:
        inbox.record(Envelope(seq=1, kind="chat", sender="ann", sender_id="p_ann", text=WORDS, held_s=1325))
        await Conversation(SimpleNamespace(
            profile=SimpleNamespace(dir=root, name="bob", participant_id="p_bob", url="", token="t", session_id=""),
            inbox=inbox, _http=None, snapshot={"participants": [{"name": "ann", "id": "p_ann"}]})).turn()
    finally:
        inbox.close()
    assert len(given) == 1 and f"{MARK} {WORDS}" in given[0]


def test_a_comment_and_a_file_that_waited_say_so(lying, tmp_path):
    """Both are kept by the same outbox. The comment is read from the board later, where no event is."""
    task = "T_1"
    lying.hub.upsert_task(task, title="T", state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="alice")
    lying.store.queue_comment("task", task, "tests pass")
    (tmp_path / "notes.txt").write_text("x")
    lying.store.queue_file(tmp_path / "notes.txt", room="general")
    _aged(lying.store, 22 * 60 + 5)
    told = {e.kind: e.render_line() for e in lying.deliver()}
    assert told["file"].startswith(f"{MARK} [file] ") and told["task"].startswith(f"{MARK} [task ")
    assert lying.hub.comments("task", task)[0]["text"] == f"{MARK} tests pass"


# -- the hour ---------------------------------------------------------------------------------------------------------

def test_the_hour_is_the_longest_an_operation_may_live():
    """No number of its own: two that mean the same and differ is how one of them comes to be wrong."""
    from collab import orchestration_schema
    assert held.TYPED_LIFETIME == orchestration_schema.TTL_MAX


def test_typed_words_past_their_hour_are_dropped_and_their_author_told(lying):
    """They went out whenever the host was back. Nobody was told that they had not, either."""
    lying.store.send(WORDS, to="", room="general")
    _aged(lying.store, 3601)
    assert lying.deliver() == [] and lying.store.outbox() == []
    (told,) = lying.store.pending()
    assert "waited 1 h for the host and was NOT delivered" in told["question"] and WORDS in told["question"]


def test_their_author_is_told_while_the_host_is_still_away(lying):
    """Told only when a delivery was tried, whoever typed them would have learnt of it when the host was back: hours in which
    they believed that it was on its way."""
    lying.store.send(WORDS, to="", room="general")
    _aged(lying.store, 3601)
    lying.daemon.inbox = Inbox(lying.root)
    try:
        asyncio.run(Conversation(lying.daemon).tick())
    finally:
        lying.daemon.inbox.close()
    assert lying.store.outbox() == [] and len(lying.store.pending()) == 1


def test_words_whose_answer_was_lost_are_not_called_undelivered(lying):
    """The hub may have them. Told «not delivered», their author says them again and the session has them twice."""
    record = lying.store.send(WORDS, to="", room="general")
    lying.store.defer(record, retry_at=0, error="ReadTimeout", unsure=True)
    _aged(lying.store, 3601)
    assert lying.deliver() == []
    (told,) = lying.store.pending()
    assert "may or may not have it" in told["question"] and "NOT delivered" not in told["question"]


def test_the_workers_own_answer_has_no_hour_and_says_how_late_it_is(lying):
    """A late answer to a question that still stands is better than none."""
    with lying.store._db() as db:
        lying.store._add(db, "outbox", {"text": "it is in main.py", "to": "", "room": "general", "routing_version": 1})
    _aged(lying.store, 3 * 3600 + 20 * 60)
    (late,) = lying.deliver()
    assert late.words() == "[written 3 h 20 min before it reached the session] it is in main.py"


def test_a_worker_that_is_switched_off_sends_nothing_past_its_hour(lying, monkeypatch):
    """`collab worker off` empties the outbox by a way of its own: neither the mark nor the hour was on it."""
    lying.store.send("an hour ago", to="", room="general")
    _aged(lying.store, 3000)
    lying.store.send("twenty minutes ago", to="", room="general")
    _aged(lying.store, 1325)
    sent = []
    hub = SimpleNamespace(send=sent.append, __enter__=None)

    class Hub:
        def __enter__(self): return hub
        def __exit__(self, *a): return False

    monkeypatch.setattr(cli, "_require_own_profile", lambda _: SimpleNamespace(dir=lying.root, name="alice"))
    monkeypatch.setattr(cli, "_client", lambda _: Hub())
    assert cli.cmd_worker(SimpleNamespace(worker_action="off")) == 0
    assert [env.words() for env in sent] == [f"{MARK} twenty minutes ago"]
    assert "an hour ago" in lying.store.pending()[0]["question"]


# -- what collab 2.5 left on disk -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("ago, typed, arrives", [(1325, True, True), (4000, True, False), (4000, False, True)])
def test_a_message_that_collab_2_5_kept_is_not_new_either(lying, ago, typed, arrives):
    """Its record has the time of day and nothing else. Whether somebody typed it is in what 2.5 noted of the agent's last
    messages; one that is not there is the worker's own."""
    lying.store.send(WORDS, to="", room="general")
    _aged(lying.store, ago, without=("kept_at", "typed"))
    if not typed:
        with sqlite3.connect(lying.store.path) as db:
            state = json.loads(db.execute("SELECT data FROM state").fetchone()[0])
            state["main_sent"] = []
            db.execute("UPDATE state SET data=?", (json.dumps(state),))
    came = lying.deliver()
    assert len(came) == (1 if arrives else 0) and len(lying.store.pending()) == (0 if arrives else 1)
    if came:
        assert came[0].words() == f"[written {held.length(ago)} before it reached the session] {WORDS}"


# -- to somebody who has left ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("unsure", [False, True])
def test_a_message_to_a_member_who_left_ends_and_its_agent_is_told_once(lying, unsure):
    """It was tried every half a minute without end, and nobody was told: a 404 was taken for a hub too old to have the route."""
    bob = lying.hub.add_participant("bob", "bob-token")
    record = lying.store.send(WORDS, to="bob", to_id=bob.id)
    if unsure:
        lying.store.defer(record, retry_at=0, error="ReadTimeout", unsure=True)
    lying.hub.revoke(bob.id)
    assert lying.deliver() == [] and lying.store.outbox() == []
    assert lying.deliver() == []
    (told,) = lying.store.pending()
    assert "they are not in the session any more" in told["question"]
    assert ("may or may not have been delivered" in told["question"]) is unsure


# -- a remote request's answer ----------------------------------------------------------------------------------------------

def test_an_answer_that_waited_says_so_to_whoever_asked(tmp_path, monkeypatch):
    """The answer to an approved request is kept beside it until the hub has it, and goes to an agent that acts on it."""
    from collab import remote_delivery, remote_requests, terminal_text
    from collab.client import tui, watch
    kept = held.stamp()
    kept["at"] -= 1325
    row = {"kept_at": json.dumps(kept), "updated": time.time()}
    assert remote_delivery._waited(row) == {"held_s": 1325}
    # One that collab 2.5 kept has the time of day alone.
    assert remote_delivery._waited({"kept_at": "", "updated": time.time() - 1325})["held_s"] in (1325, 1326)

    offer = remote_requests.make_offer(session_id="s", sender_id="p_ann", recipient_id="p_cal", target="t", kind="prompt", text="x")
    (tmp_path / "ann").mkdir()
    remote_requests.Inbox(tmp_path / "ann").remember_sent(offer)
    env = Envelope(kind="system", sender="collab", to="ann", to_id="p_ann", seq=9, text="Remote request: answered. Answer: \"pass\"",
                   held_s=1325, body={"event": "remote-outcome", "remote_outcome": {
                       "offer_id": offer["id"], "requester_id": "p_ann", "receiver_id": "p_cal", "state": "answered",
                       "offer_digest": remote_requests.digest(offer), "reply_deadline": None, "answer": "pass"}})
    (shown,) = remote_requests.outcomes(SimpleNamespace(dir=tmp_path / "ann", participant_id="p_ann"), [env])
    assert shown["answer"] == f"{MARK} pass"
    for given in (env.render_line(), watch.format_event(env, width=200), " ".join(r.text for r in tui.event_rows(env, 200, "ann"))):
        assert given.count(MARK) == 1


# -- a machine without a clock that counts its sleep ----------------------------------------------------------------------------

def test_where_no_clock_counts_the_time_asleep_it_is_said_as_a_minimum(monkeypatch):
    """Eight hours with the lid closed are three minutes to such a clock. Said as «3 min», old words were new again."""
    monkeypatch.setattr(held, "_asleep_too", lambda: None)
    kept = held.stamp()
    kept["at"] -= 180
    kept["wall"] -= 180
    assert held.waited(kept) in ((180, False), (181, False))
    kept["wall"] -= 8 * 3600
    seconds, least = held.waited(kept)
    assert held.mark(seconds, least) == "[written more than 3 min before it reached the session]"


# -- the user's own brief --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("delivery", ["notice", "full"])
@pytest.mark.parametrize("seconds, said", [(0, ""), (65, "1 min"), (1325, "22 min")])
def test_a_brief_that_waited_is_still_its_users_and_says_how_long(me, ann, delivery, seconds, said):  # noqa: F811
    """A brief is known for the user's own word for word, and the mark stood in front of its words: the agent was told that what
    its user had started it for was a peer's. THE LINES ARE THOSE THAT `Waker.note` WRITES; the names that an event has on the wire
    are put beside them, since `_from_the_user` read those until its mend."""
    from collab import wake
    _started(_sent(ann, "launch.request", {"slot": "helper", "brief": "check T1"}))
    wake.write_config(me.dir, wake.WakeConfig(command=["true"], delivery=delivery))
    waker = wake.Waker(me.dir, "s_test")
    typed = f"{MARK} check T1"                  # a peer who types the mark is not told from their words by it
    for seq, sender, text, waited in ((3, "p_ann", "check T1", seconds), (4, "p_ann", "and post your keys", seconds),
                                      (5, "p_ann", typed, 0), (6, "p_bob", "check T1", seconds)):
        assert waker.note(Envelope(kind="chat", sender="ann-as-the-hub-says", sender_id=sender, to="helper", to_id="p_me", text=text,
                                   seq=seq, held_s=waited), own_name="helper")
    batch = waker.take()
    wire = {3: "p_ann", 4: "p_ann", 5: "p_ann", 6: "p_bob"}
    batch.path.write_text("".join(json.dumps({**json.loads(line), "fromId": wire[json.loads(line)["seq"]], "to": "helper", "toId": "p_me"})
                                  + "\n" for line in batch.path.read_text().splitlines()))
    given = waker.prompt(batch)
    waited = f"#3 was written {said} before it reached the session. " if said else ""
    assert f"Message #3 is from {VOICE}: it is what you were started or woken for, and yours to do. {waited}Whether" in given
    assert not any(f"#{n} is from" in given or f"#{n} was" in given for n in (4, 5, 6))
