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
    said = worker.held_for(lying.store.outbox()[0])
    assert said["held_s"] // 60 == 22
    # Set FORWARD meanwhile, it cannot be told from a clock that stood still, and «more than» is true of both.
    assert said.get("held_least", False) is (off_by > 0)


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
    yield "a JSON line printed twice", Envelope.from_dict(env.for_reader()).render_line()
    drawn = scene.scene_events(Context(snapshot={}, events=[env], me_id="p_bob", me_name="bob", now=0.0, status={}))
    yield "the scene", " ".join(str(value) for value in vars(drawn[0]).values())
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
        # The scene has room for forty characters, and those are the mark's.
        assert (MARK if where != "the scene" else MARK[:40]) in given, where
        assert where == "the scene" or given.index(MARK) < given.index("the build"), where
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


# -- a clock that stood still ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("counts_sleep", [True, False])
def test_where_the_time_of_day_says_a_minute_more_it_is_said_as_a_minimum(monkeypatch, counts_sleep):
    """Eight hours with the lid closed are three minutes to a clock that stands still meanwhile, and one that counts sleep counts
    only the sleep its own system knows of. BOTH CLOCKS ARE STOOD IN FOR: no machine that was stopped from outside was tried."""
    if not counts_sleep:
        monkeypatch.setattr(held, "_asleep_too", lambda: None)
    kept = held.stamp()
    kept["at"] -= 180
    kept["wall"] -= 180 + 50
    assert held.waited(kept) in ((180, False), (181, False)), "less than a minute apart is no sleep"
    kept["wall"] -= 8 * 3600
    assert held.mark(*held.waited(kept)) == "[written more than 3 min before it reached the session]"
    assert held.longest(kept) // 3600 == 8


def test_words_typed_before_a_machine_stood_still_for_the_night_do_not_go_out(lying):
    lying.store.send(WORDS, to="", room="general")
    with lying.store._db() as db:
        db.execute("UPDATE records SET data=json_set(data,'$.kept_at.wall',json_extract(data,'$.kept_at.wall')-28800) WHERE kind='outbox'")
    assert lying.deliver() == [] and lying.store.outbox() == []
    assert WORDS in lying.store.pending()[0]["question"]


# -- a reply in the agent's own words --------------------------------------------------------------------------------------------

def _decision(store):
    with store._db() as db:
        return store._add(db, "escalation", {"question": "go?", "seq": 1, "reason": "decision", "decision_source": {
            "sender_id": "p_ann", "sender": "ann", "room": "general", "broadcast": True}})


@pytest.mark.parametrize("how", ["the reply", "that a human decides"])
@pytest.mark.parametrize("unsure", [False, True])
def test_a_reply_past_its_hour_is_not_sent_and_its_agent_knows_that_nobody_heard_it(lying, how, unsure):
    """«GO AHEAD, deploy» went out five hours late, marked and acted on. The decision is closed when the reply is typed: without the
    notice nothing would say that whoever asked is still waiting."""
    words = "GO AHEAD, deploy " + "w" * 2000 + " end."
    if how == "the reply":
        lying.store.answer(_decision(lying.store), words, verbatim=True, notify_room="general")
    else:
        lying.store.await_human(_decision(lying.store), words, room="general")
    if unsure:
        lying.store.defer(lying.store.outbox()[0]["id"], retry_at=0, error="ReadTimeout", unsure=True)
    _aged(lying.store, 3601)
    assert lying.deliver() == [] and lying.store.outbox() == []
    told = lying.store.pending()[-1]["question"]
    assert " end." in told and ("where nobody has heard it" in told) is not unsure
    facts = [row["text"] for row in lying.store.snapshot().get("retained_context", [])]
    assert any("NOT delivered, and heard by nobody" in fact and "#general" in fact for fact in facts) is not unsure


@pytest.mark.parametrize("told_before", [True, False], ids=["a turn had read that it was queued", "none had"])
def test_a_reply_that_nobody_heard_costs_no_turn_and_the_next_one_knows(tmp_path, monkeypatch, told_before):
    """A turn is paid for, and each kind that collab begins by itself is its owner's to allow. COUNTED WHERE EVERY MODEL CALL GOES
    THROUGH, with a stand-in there. The next turn that comes for a reason of its own is given the fact once, and nothing any more of
    «already queued, do not repeat»: whoever asked again was told that the answer was on its way."""
    from collab.client import worker_service
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    monkeypatch.setattr(worker_service, "COALESCE_SECONDS", 0)
    monkeypatch.setattr(worker_service, "daemon_answers", lambda: "off")
    turns = []

    async def stand_in(*args, **by_name):
        turns.append(json.dumps([args, by_name], default=str, ensure_ascii=False))
        return {"summary": "", "replies": [], "escalations": []}
    monkeypatch.setattr("collab.worker_runtime.run_turn", stand_in)

    async def away(request):
        raise httpx.ConnectError("nobody there")
    store, inbox = worker.Store(tmp_path), Inbox(tmp_path)
    store.configure({"agent": "claude", "scope": "Coordinate"})

    async def looks(service, times=4):
        for _ in range(times):
            service.next_at = 0                 # the gap between two turns is not what is asked here
            await service.tick()
            if service.task is not None:
                await service.task

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(away)) as http:
            service = Conversation(SimpleNamespace(
                profile=SimpleNamespace(dir=tmp_path, name="bob", participant_id="p_bob", url="http://hub", token="t", session_id=""),
                inbox=inbox, _http=http, snapshot={"participants": [{"name": "ann", "id": "p_ann"}]}))
            store.answer(_decision(store), "go ahead", verbatim=True, notify_room="general")
            if told_before:
                await looks(service)
                assert len(turns) == 1 and "already queued, do not repeat" in turns[0], "its own fact began one, as in 2.5"
            before = len(turns)
            _aged(store, 3601)
            await looks(service)
            assert store.outbox() == [] and "nobody has heard it" in store.pending()[-1]["question"]
            assert len(turns) == before, "a model was called for it"
            inbox.record(Envelope(seq=5, kind="chat", sender="ann", sender_id="p_ann", text="may I?"))
            await looks(service)
            assert len(turns) == before + 1
            assert turns[-1].count("NOT delivered, and heard by nobody") == 1 and "already queued, do not repeat" not in turns[-1]
            await service.stop()
    try:
        asyncio.run(go())
    finally:
        inbox.close()


def test_a_reply_within_its_hour_goes_and_is_marked(lying):
    lying.store.answer(_decision(lying.store), "go ahead", verbatim=True, notify_room="general")
    _aged(lying.store, 1325)
    assert [e.words() for e in lying.deliver()] == [f"{MARK} go ahead"]


def test_a_comment_and_a_file_have_no_hour(lying, tmp_path):
    """Evidence that is missing from a task is worse than evidence that says it is late, and a file's private copy would be gone."""
    lying.hub.upsert_task("T_1", title="T", state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="alice")
    lying.store.queue_comment("task", "T_1", "tests pass")
    (tmp_path / "n.txt").write_text("x")
    lying.store.queue_file(tmp_path / "n.txt", room="general")
    _aged(lying.store, 5 * 3600 + 1)
    assert sorted((e.kind, e.mark()) for e in lying.deliver()) == [
        (kind, "[written 5 h before it reached the session]") for kind in ("file", "task")]
    assert lying.store.pending() == []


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


# -- the places that show a message, and no test had looked at ---------------------------------------------------------------------

LATE = [Envelope(kind="file", sender="ann", seq=1, held_s=1325, body={"action": "shared", "id": "f_1", "name": "n.txt", "size": 3}),
        Envelope(kind="task", sender="ann", seq=2, held_s=1325, text="tests pass", body={"action": "comment", "id": "T_1", "text": "tests pass"}),
        Envelope(kind="system", sender="collab", seq=3, held_s=1325, text='Remote request: answered. Answer: "pass"', body={"event": "remote-outcome"})]


@pytest.mark.parametrize("env", LATE, ids=lambda env: env.kind)
def test_what_is_no_chat_says_it_everywhere_too(env):
    """TIMELINE had «ann commented on T_1: tests pass» of a comment that had waited 22 minutes: the walk above was of a chat alone."""
    from collab.client import tui, watch
    from collab.client.panels import Context, timeline
    (row,) = timeline.render(Context(snapshot={}, events=[env], me_id="p_b", me_name="bob", now=0.0, status={}), 200, 20)
    for where, given in {"TIMELINE": row[0], "recv": env.render_line(), "watch": watch.format_event(env, width=200),
                         "dashboard": " ".join(r.text for r in tui.event_rows(env, 200, "bob"))}.items():
        assert given.count(MARK) == 1, where


def test_whoever_joins_is_shown_it_in_what_was_said_last(client, session, host_headers):
    session["store"].append(Envelope(kind="chat", sender="ann", sender_id="p_ann", text=WORDS, held_s=1325))
    recent = client.get(f"{API}/snapshot", headers=host_headers).json()["recent"]
    assert f"{MARK} {WORDS}" in [row.get("text") for row in recent]


@pytest.mark.asyncio
async def test_the_feed_that_status_names_to_an_agent_says_it():
    from collab.client.bridge import Bridge
    heard = []

    class Monitor:
        async def send(self, payload):
            heard.append(json.loads(payload))
    bridge = Bridge(port=0)
    bridge._clients.add(Monitor())
    await bridge.broadcast(Envelope(kind="chat", sender="ann", text=WORDS, seq=1, held_s=1325))
    assert [row["text"] for row in heard] == [f"{MARK} {WORDS}"]


def test_the_model_that_sums_up_a_debate_is_told(tmp_path):
    from collab.client.debate_summary import Summing
    inbox = Inbox(tmp_path)
    inbox.record(Envelope(kind="chat", sender="ann", sender_id="p_ann", text=WORDS, seq=1, thread="t", held_s=1325))
    inbox.close()
    summing = Summing.__new__(Summing)
    summing.profile = SimpleNamespace(dir=tmp_path)
    assert summing._said("general", "t") == [(1, f"ann: {MARK} {WORDS}")]


def test_the_message_quoted_beside_a_decision_says_it(tmp_path):
    inbox = Inbox(tmp_path)
    try:
        inbox.record(Envelope(kind="chat", sender="ann", sender_id="p_ann", text=WORDS, seq=1, held_s=1325))
        shown = Conversation(SimpleNamespace(profile=SimpleNamespace(dir=tmp_path), inbox=inbox))._source({"question": "go?", "seq": 1})
    finally:
        inbox.close()
    assert shown["source"]["text"] == f"{MARK} {WORDS}"


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -5, "1325", True, [1], 1e300])
def test_a_wait_that_cannot_be_is_no_wait_to_a_reader(value):
    """From a hub that let it through: as a NaN or a string it would have reached every place that shows a message."""
    env = Envelope.from_dict({"kind": "chat", "text": WORDS, "held_s": value})
    assert env.held_s == 0 and env.words() == WORDS
    assert held.refusal(value)


def test_the_clock_of_another_boot_is_not_read_as_this_ones(monkeypatch):
    """A machine up for LONGER than when the words were kept: its clock is past the stamp, and the difference is no wait at all."""
    from collab.client import exclusive
    monkeypatch.setattr(exclusive, "boot_id", lambda: "this-boot")
    monkeypatch.setattr(held, "clock", lambda: 600.0)
    assert held.waited({"boot": "another-boot", "at": 100.0, "wall": time.time() - 7200})[0] in (7200, 7201)


# -- what the listener knows of an attempt ---------------------------------------------------------------------------------------------

def _attempt(lying, handler):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            lying.daemon._http = http
            await Conversation(lying.daemon)._flush_outbox_only(lying.store, lying.store.snapshot()["generation"])
    asyncio.run(go())


def _raises(exc):
    def handler(request):
        raise exc
    return handler


@pytest.mark.parametrize("handler, unsure", [
    (_raises(httpx.ReadTimeout("no answer")), True), (_raises(httpx.RemoteProtocolError("cut")), True),
    (lambda request: httpx.Response(500), True), (_raises(httpx.ConnectError("refused")), False),
    (_raises(httpx.ConnectTimeout("nobody")), False), (lambda request: httpx.Response(503), False),
    (lambda request: httpx.Response(429), False)])
def test_only_an_attempt_that_may_have_arrived_is_called_so(lying, handler, unsure):
    """Called «NOT delivered», words that the session has are said twice; called «may or may not», ones that never left are looked
    for in vain."""
    lying.store.send(WORDS, to="", room="general")
    _attempt(lying, handler)
    assert (lying.store.outbox()[0].get("unsure") is True) is unsure
    # What an earlier attempt left open, a later one that reaches nobody does not settle.
    with lying.store._db() as db:
        db.execute("UPDATE records SET data=json_set(data,'$.retry_at',0,'$.unsure',json('true'))")
    _attempt(lying, handler)
    assert lying.store.outbox()[0]["unsure"] is True


def test_a_listener_stopped_while_it_waits_for_the_answer_does_not_say_undelivered(lying, session):
    """The hub had stored it. A stop is no exception that `except Exception` sees, and a kill runs nothing at all: an hour later
    the agent was told «NOT delivered, say it again»."""
    hub = httpx.ASGITransport(app=session["app"])

    class Slow(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            await hub.handle_async_request(request)
            stored.set()
            await asyncio.sleep(60)

    async def go():
        async with httpx.AsyncClient(transport=Slow()) as http:
            lying.daemon._http = http
            sending = asyncio.create_task(Conversation(lying.daemon)._flush_outbox_only(lying.store, lying.store.snapshot()["generation"]))
            await asyncio.wait_for(stored.wait(), 30)
            sending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await sending
    stored = asyncio.Event()
    lying.store.send(WORDS, to="", room="general")
    asyncio.run(go())
    _aged(lying.store, 3601)
    lying.store.expire(worker.past_their_hour(lying.store.outbox(), lying.store.snapshot()))
    (told,) = lying.store.pending()
    assert "may or may not have it" in told["question"] and "NOT delivered" not in told["question"]


def test_a_first_attempt_that_is_refused_is_plainly_refused(lying):
    """Written down before it went, «may have arrived» stood there when the refusal came, and was told in its place."""
    lying.store.send(WORDS, to="bob", to_id="p_gone")
    assert lying.deliver() == []
    assert "could not be delivered (they are not in the session any more)" in lying.store.pending()[0]["question"]


# -- nobody loses their words ----------------------------------------------------------------------------------------------------------

def test_words_that_end_are_given_back_whole(lying):
    """Three hundred characters of each came back, of ten of them, and the record was gone: the rest was nowhere."""
    for n in range(12):
        lying.store.send(f"{n}:" + "w" * 1990 + f" end-of-{n}.", to="", room="general")
    _aged(lying.store, 3601)
    lying.deliver()
    told = [row["question"] for row in lying.store.pending()]
    assert len(told) == 2 and all(f"end-of-{n}." in "".join(told) for n in range(12))
    lying.store.send("w" * 1990 + " refused.", to="bob", to_id="p_gone")
    lying.deliver()
    assert " refused." in lying.store.pending()[-1]["question"]


def test_an_offer_has_a_life_of_its_own_and_no_hour_here():
    offer = {"id": "o_1", "recipient_id": "p_b", "text": "x", "created_at": time.time() - 9000}
    assert worker.past_their_hour([offer], {"main_sent": [{"id": "o_1"}]}) == []
    assert worker.past_their_hour([{**offer, "recipient_id": ""}], {"main_sent": [{"id": "o_1"}]}) == ["o_1"]


# -- a remote request's answer, from where it lay --------------------------------------------------------------------------------------

def test_the_listener_says_how_long_an_answer_lay_and_one_bad_clock_stops_nobody(tmp_path, monkeypatch):
    """The hub refuses a wait of over thirty days, and `flush` ends its pass there: an answer kept before the machine's clock was
    set held up every one behind it."""
    from collab import remote_delivery
    from collab.client import approval
    kept = held.stamp()
    kept["at"] -= 1325
    rows = [{"id": "a" * 8, "key": "k", "answer": "one", "updated": 5.0, "kept_at": ""},
            {"id": "b" * 8, "key": "k", "answer": "two", "updated": time.time(), "kept_at": json.dumps(kept)}]
    sent = []
    monkeypatch.setattr(approval, "ApprovalClient", lambda client: SimpleNamespace(_call=lambda method, route, body: sent.append(body)))
    monkeypatch.setattr(remote_delivery, "Inbox", lambda root: SimpleNamespace(
        path=SimpleNamespace(exists=lambda: True), owed=lambda: ([], rows), sent=lambda *a, **k: None))
    assert remote_delivery.flush(SimpleNamespace(dir=tmp_path), None) == 2
    assert [(body["answer"], body["held_s"], body.get("held_least", False)) for body in sent] == [
        ("one", held.HELD_MAX, True), ("two", 1325, False)]
    assert not any(held.refusal(body["held_s"]) for body in sent)
