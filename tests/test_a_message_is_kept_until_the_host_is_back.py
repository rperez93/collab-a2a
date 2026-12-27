"""`collab send --when-back`: words kept by their sender's choice while the host is out of reach.

Without a worker such a message is refused where it was typed, and was lost unless somebody typed it again. Kept, it must arrive
once, say how long it lay, reach nobody that it could not reach if it were written now, and end after an hour with its sender told.
Every host here is a real hub on a port of loopback, and «out of reach» is a port where nobody listens.
"""
from __future__ import annotations

import json
import os
import resource
import socket
import time
from types import SimpleNamespace

import pytest

from collab import cli, held
from collab.client import composer as C
from collab.client import kept, operations
from collab.client.hub_client import HubClient, HubError
from collab.protocol import Envelope
from collab.server.tokens import new_secret
from older import Older
from test_older_clients_meet_this_hub import released  # noqa: F401 – a fixture

WORDS = "the build is green, go on"


@pytest.fixture
def nowhere():
    """An address where nobody listens, and nobody else can come to listen while the test runs."""
    held_port = socket.socket()
    held_port.bind(("127.0.0.1", 0))
    yield f"http://127.0.0.1:{held_port.getsockname()[1]}"
    held_port.close()


@pytest.fixture
def world(live_server, tmp_path, monkeypatch, nowhere):
    """bob, whose host is out of reach until `back()`; ann, whom he writes to; and the hub."""
    hub, token = live_server["store"], new_secret()
    bob = hub.add_participant("bob", token)
    ann = hub.add_participant("ann", new_secret())
    root = tmp_path / "bob"
    root.mkdir()
    (root / "snapshot.json").write_text(json.dumps({"participants": [{"id": ann.id, "name": "ann"}, {"id": bob.id, "name": "bob"}]}))
    profile = SimpleNamespace(dir=root, url=nowhere, token=token, session_id="", name="bob", participant_id=bob.id, room="general")
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)
    monkeypatch.setattr(cli, "_to_here", lambda *a: None)
    monkeypatch.setattr(cli.onboard, "ensure_daemon", lambda *a, **k: None)
    box = operations.Outbox(root)

    def send(*words, **flags):
        return cli.cmd_send(SimpleNamespace(**{"text": list(words), "room": None, "to": None, "thread": None, "when_back": False,
                                               "take_back": None, "kept": False, **flags}))

    def round_(back=True):
        """What the listener does in one pass of its outbox."""
        outcomes = []
        for op_id in box.due(back=back, now=time.time() + 120):
            with HubClient(profile.url, profile.token, session="", state_dir=root) as client:
                outcomes.append(operations.send(box, op_id, client, background=True))
        return outcomes

    return SimpleNamespace(
        send=send, round=round_, box=box, profile=profile, hub=hub, ann=ann, bob=bob, root=root,
        back=lambda: setattr(profile, "url", live_server["base"]),
        chats=lambda: [e for e in hub.history(viewer=None, limit=50) if e.kind == "chat"],
        ids=lambda: [m["op_id"] for m in box.figures()["messages"]])


def _aged(world, seconds):
    with world.box._db() as db:
        for op_id, text in db.execute("SELECT op_id, op FROM ops").fetchall():
            op = json.loads(text)
            op["kept_at"].update(at=op["kept_at"]["at"] - seconds, wall=op["kept_at"]["wall"] - seconds)
            db.execute("UPDATE ops SET op=?, queued_at=queued_at-? WHERE op_id=?",
                       (json.dumps(op, separators=(",", ":"), sort_keys=True), seconds, op_id))


def _told(world):
    return [operations.describe_untold(row) for row in world.box.untold()]


def _said_unsent(text):
    """Once, and however the client's own reason puts it."""
    return sum(text.lower().count(ending) for ending in kept.UNSENT) == 1


@pytest.mark.parametrize("reason", ["no answer", "the host refused it; nothing was sent", "cannot reach it. Nothing of yours was sent",
                                    "cannot reach this session's host at http://h: nothing listens there. This request was not sent"])
def test_that_nothing_was_sent_is_said_once(reason):
    """The client says it itself of a host that nobody can reach, and has had three ways of putting it."""
    assert _said_unsent(kept.not_sent(HubError(reason)))


# -- without the choice ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("flags", [{}, {"to": "ann"}, {"room": "general"}])
def test_without_the_flag_it_is_refused_and_said_that_nothing_was_sent(world, capsys, flags):
    """Kept by itself it would act on somebody hours after its sender had stopped meaning it."""
    assert world.send(WORDS, **flags) == 1
    said = capsys.readouterr()
    assert _said_unsent(said.out + said.err) and "--when-back" in said.out + said.err
    world.back()
    assert world.round() == [] and world.chats() == []


def test_the_composer_says_the_same_and_the_draft_is_where_it_was(world):
    """A refusal must never cost somebody their words; and the two may not tell one person two things."""
    receipt = C.send_chat(world.profile, WORDS, to="ann", to_id=world.ann.id)
    assert not receipt.ok and receipt.keepable and _said_unsent(receipt.detail) and not receipt.unknown
    composer = C.Composer(world.profile, snapshot=lambda: {
        "you_id": world.bob.id, "rooms": ["general"], "participants": [{"id": world.ann.id, "name": "ann"}]}, local_machine="m")
    composer.open()
    composer.destination = C.Destination("direct", world.ann.id, "ann")
    composer.text, composer.cursor = WORDS, len(WORDS)
    composer.submit()
    _settled(composer)
    assert (composer.text, composer.destination.key) == (WORDS, world.ann.id)
    assert "Ctrl-K keeps it here until the host is back" in composer.notice and _said_unsent(composer.notice)
    # Asked for that one message: with other words in the editor the key is nothing.
    composer.field, composer.text, composer.cursor = "text", WORDS + "!", len(WORDS) + 1
    composer.handle(C.CTRL_K)
    assert world.ids() == []
    composer.text, composer.cursor = WORDS, len(WORDS)
    composer.submit()
    _settled(composer)
    composer.handle(C.CTRL_K)
    _settled(composer)
    assert composer.items[-1].state.startswith("kept, NOT sent") and composer.text == "" and len(world.ids()) == 1


def _settled(composer):
    until = time.monotonic() + 20
    while composer.busy:
        assert time.monotonic() < until
        composer.poll()
        time.sleep(0.01)


def test_with_the_host_in_reach_the_flag_changes_nothing(world, capsys):
    world.back()
    assert world.send(WORDS, when_back=True) == 0
    assert "sent to #general" in capsys.readouterr().out and not world.box.path.exists()
    assert [(e.text, e.held_s) for e in world.chats()] == [(WORDS, 0)]


def test_a_host_that_answers_and_is_too_old_is_not_waited_for(world, monkeypatch, capsys):
    """Waiting mends no version. «Kept» would have been a promise that nothing could hold."""
    monkeypatch.setattr("collab.compatibility.incompatibility", lambda *a, **k: "the host runs collab 1.2")
    world.back()
    assert world.send(WORDS, when_back=True) == 1
    said = capsys.readouterr()
    assert "1.2" in said.out + said.err and world.ids() == []


# -- kept ----------------------------------------------------------------------------------------------------------------

def test_it_is_kept_and_arrives_once_saying_how_long_it_lay(world, capsys):
    """Tried five times in the cut, and once more by a sender whose answer was lost: the hub has it once."""
    assert world.send(WORDS, to="ann", when_back=True) == 0
    said = capsys.readouterr().out
    (op_id,) = world.ids()
    assert "kept for @ann, NOT sent" in said and f"--take-back {op_id}" in said
    for _ in range(5):
        assert [o["state"] for o in world.round()] == ["queued"]
    assert world.box.get(op_id)["attempts"] == 0, "no attempt left this machine, and it is not to be said that one may have"
    _aged(world, 22 * 60)
    world.hub.append(Envelope(kind="chat", sender="x", sender_id="p_x", text="meanwhile"))
    world.back()                                    # another address than before, as after a handoff
    assert [o["state"] for o in world.round()] == ["recorded"]
    with world.box._db() as db:                     # its answer had been lost
        db.execute("UPDATE ops SET state='queued', finished_at=0")
    assert world.round()[0]["state"] == "recorded"
    meanwhile, late = world.chats()
    assert late.seq > meanwhile.seq and (late.to_id, late.sender_id) == (world.ann.id, world.bob.id)
    assert late.render_line().endswith(f"[written 22 min before it reached the session] {WORDS}")
    assert _told(world) == [] and world.ids() == []


def test_a_name_that_nobody_had_is_not_kept(world, capsys):
    """With the host away nobody can say whether there is such a member: kept, it would have ended in a refusal an hour on."""
    assert world.send(WORDS, to="ghost", when_back=True) == 1
    said = capsys.readouterr()
    assert "ghost" in said.out + said.err and world.box.figures()["queued"] == 0


def test_taken_back_it_is_never_delivered(world, capsys):
    world.send(WORDS, when_back=True)
    (op_id,) = world.ids()
    assert world.send(take_back=op_id) == 0 and "never sent" in capsys.readouterr().out
    world.back()
    assert world.round() == [] and world.chats() == [] and _told(world) == []
    assert world.send(take_back=op_id) == 1, "and a second time says that it was before"


def test_what_arrived_already_cannot_be_taken_back(world, capsys):
    """«Taken back» of words that everybody has read is the one answer that may not be given."""
    world.send(WORDS, when_back=True)
    (op_id,) = world.ids()
    world.back()
    world.round()
    assert world.send(take_back=op_id) == 1
    said = capsys.readouterr()
    assert "too late" in said.out + said.err


def test_after_an_hour_it_is_dropped_and_its_sender_told(world):
    """And while the host is still away: at that moment its sender stops believing that it is on its way."""
    world.send(WORDS, when_back=True)
    _aged(world, held.TYPED_LIFETIME)
    assert [o["state"] for o in world.round()] == ["expired"]
    (told,) = _told(world)
    assert "waited 1 h and was NOT delivered" in told and WORDS in told
    world.back()
    assert world.round() == [] and world.chats() == []


def test_one_whose_answer_was_lost_is_not_called_undelivered(world, monkeypatch):
    world.send(WORDS, when_back=True)
    world.back()
    monkeypatch.setattr(HubClient, "_submit", lambda *a: (_ for _ in ()).throw(HubError("the answer was lost")))
    assert world.round()[0]["state"] == "queued"
    _aged(world, held.TYPED_LIFETIME)
    assert world.round()[0]["state"] == "expired"
    (told,) = _told(world)
    assert "may or may not be in the session" in told and "NOT delivered" not in told


# -- is what it was written to still so? -----------------------------------------------------------------------------------

@pytest.mark.parametrize("meanwhile, why", [
    (lambda w: w.hub.rename(w.ann.id, "anna"), "another name"),
    (lambda w: w.hub.revoke(w.ann.id), "not in the session any more"),
    (lambda w: (w.hub.rename(w.ann.id, "anna"), w.hub.add_participant("ann", new_secret())), "another name"),
])
def test_a_member_who_is_not_that_member_any_more_gets_nothing(world, meanwhile, why):
    """Whoever has the name by now would have read words that were meant for another."""
    world.send(WORDS, to="ann", when_back=True)
    meanwhile(world)
    world.back()
    assert world.round()[0]["state"] == "refused"
    (told,) = _told(world)
    assert "NOT delivered" in told and why in told and WORDS in told
    assert world.chats() == []


def test_a_room_that_is_not_there_gets_nothing(world):
    """The hub stores a message for a room that nobody made, where nobody listens, and answers «stored»."""
    world.send(WORDS, room="design", when_back=True)
    world.back()
    assert world.round()[0]["state"] == "refused" and world.chats() == []
    assert "room is not there any more" in _told(world)[0]


def test_a_sender_who_is_not_in_the_session_any_more_says_nothing(world):
    world.send(WORDS, when_back=True)
    world.hub.revoke(world.bob.id)
    world.back()
    assert world.round()[0]["state"] == "refused" and world.chats() == []
    assert "you are not in the session any more" in _told(world)[0]


def test_one_that_had_arrived_is_not_refused_for_what_changed_since(world):
    """Its answer was lost, then ann took another name. Refused now, bob was told «NOT delivered» of what she had read."""
    world.send(WORDS, to="ann", when_back=True)
    world.back()
    world.round()
    with world.box._db() as db:
        db.execute("UPDATE ops SET state='queued', finished_at=0")
    world.hub.rename(world.ann.id, "anna")
    assert world.round()[0]["state"] == "recorded" and len(world.chats()) == 1 and _told(world) == []


# -- where it is seen, and what it costs ------------------------------------------------------------------------------------------

def test_its_sender_sees_it_wait_and_how_to_take_it_back(world):
    """What nobody can see waiting, nobody takes back when it is not true any more."""
    from collab.client.panels import Context, health
    world.send(WORDS, to="ann", when_back=True)
    (op_id,) = world.ids()
    figures = world.box.figures()
    (row,) = figures["messages"]
    assert row["target"] == "@ann" and abs(row["until"] - time.time() - 3600) < 60
    text, tone = health._outbox(Context(snapshot={}, events=[], me_id="", me_name="", now=0.0, status={"operations": figures}))
    assert "waiting for the host" in text and f"--take-back {op_id}" in text and tone == "warn"


def test_kept_messages_stay_inside_the_outboxs_bounds(world):
    """THE BOUNDS ARE THE OPERATIONS' (1,000 of them, 4 MiB) AND THE MESSAGES TAKE FROM THEM. The longest message is 8,000
    characters, and 96 KB in JSON if each is an emoji: by number alone 1,000 of those would be 94 MiB.
    MEASURED on 2026-12-27 at a load of about 15 on 14 processors: 1,000 of a hundred characters are 516 KiB on disk; of the longest, 43 fit, 4.05 MiB; the 1,043 kept in
    13 s of wall and 1.3 s of processor."""
    began, cpu = time.monotonic(), resource.getrusage(resource.RUSAGE_SELF)
    for n in range(operations.MAX_QUEUED + 1):
        try:
            world.box.enqueue(kept.message(f"{n} " + "x" * 100, room="general"))
        except operations.Backpressure as full:
            assert f"{operations.MAX_QUEUED} request(s)" in str(full) and "Nothing was dropped" in str(full)
            break
    assert n == operations.MAX_QUEUED
    small = os.path.getsize(world.box.path)
    with world.box._db() as db:
        db.execute("DELETE FROM ops")
    for n in range(300):
        try:
            world.box.enqueue(kept.message("\U0001f6a7" * 8000, room="general"))
        except operations.Backpressure:
            break
    figures = world.box.figures()
    assert figures["queued"] == n and figures["queued_bytes"] <= operations.MAX_QUEUED_BYTES
    size, used = os.path.getsize(world.box.path), resource.getrusage(resource.RUSAGE_SELF)
    print(f"\nFIGURES {operations.MAX_QUEUED} short: {small / 1024:.0f} KiB; {n} of the longest: {size / 1024:.0f} KiB, wall {time.monotonic() - began:.1f} s, "
          f"cpu {used.ru_utime + used.ru_stime - cpu.ru_utime - cpu.ru_stime:.2f} s")
    assert size < 5 * 1024 * 1024


def test_a_host_that_stays_away_is_asked_ever_more_seldom(world):
    """An attempt that is known to have reached nobody is not counted, and the wait grew with the count: one was made every
    three seconds, for the whole hour: 1,166. Now by its age, 69 in all, up to one a minute; and at once when the hub is reached again."""
    world.send(WORDS, when_back=True)
    (op_id,) = world.ids()
    began, now, tries = time.time(), time.time(), 0
    while now - began < 3500:
        if op_id in world.box.due(now=now):
            world.box.unanswered(op_id, now=now, may_be_recorded=False)
            tries += 1
        now += operations_every()
    assert tries < 90
    print(f"\nFIGURES {tries} tries in the hour")
    world.box.unanswered(op_id, now=now, may_be_recorded=False)
    assert world.box.due(now=now + 1) == [] and world.box.due(now=now + 1, back=True) == [op_id]


def operations_every():
    from collab.client.daemon import OUTBOX_EVERY
    return OUTBOX_EVERY


# -- with the worker on: the command and the composer --------------------------------------------------------------------------------

@pytest.mark.usefixtures("claude_code_participant")
@pytest.mark.parametrize("way", ["command", "composer"])
def test_with_the_worker_on_both_hold_a_direct_message_whose_name_is_known_here(world, way, monkeypatch):
    """The composer queued it, by the id that it had; the command refused the same words to the same person."""
    from collab import worker
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    store = worker.Store(world.root)
    store.configure({"agent": "claude", "scope": "Coordinate"})
    if way == "command":
        assert world.send(WORDS, to="ann") == 0
    else:
        composer = _composer(world)
        composer.submit()
        _settled(composer)
        assert composer.items[-1].state.startswith("queued for your worker")
    (row,) = store.outbox()
    assert (row["to"], row["to_id"], row["text"], row["typed"]) == ("ann", world.ann.id, WORDS, True) and row["kept_at"]
    assert not (world.root / "operations.db").exists()


@pytest.mark.usefixtures("claude_code_participant")
@pytest.mark.parametrize("way", ["command", "composer"])
def test_with_the_worker_on_both_refuse_a_name_that_is_not_known_here(world, capsys, way, monkeypatch):
    """There is nobody to bind it to: held by its name alone, it would go to whoever has that name later."""
    from collab import worker
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    store = worker.Store(world.root)
    store.configure({"agent": "claude", "scope": "Coordinate"})
    if way == "command":
        assert world.send(WORDS, to="ghost") == 1
        got = capsys.readouterr()
        said = got.out + got.err
        assert _said_unsent(said)
    else:
        composer = _composer(world)
        composer.destination = C.Destination("direct", "p_ghost", "ghost")
        assert composer.submit() is False and composer.text == WORDS
        said = composer.notice
    assert "ghost" in said and "roster" in said and store.outbox() == []


def _composer(world):
    composer = C.Composer(world.profile, snapshot=lambda: {
        "you_id": world.bob.id, "rooms": ["general"], "participants": [{"id": world.ann.id, "name": "ann"}]}, local_machine="m")
    composer.open()
    composer.destination = C.Destination("direct", world.ann.id, "ann")
    composer.text, composer.cursor = WORDS, len(WORDS)
    return composer


@pytest.mark.asyncio
@pytest.mark.usefixtures("claude_code_participant")
async def test_the_worker_knows_what_was_said_when_the_host_was_back(world, monkeypatch):
    """It goes out beside the worker's own outbox. ann then asks about it, and a worker that had not heard of it answered in
    bob's name as though bob had said nothing. A stand-in answers for the model here, and what it is given is looked at."""
    from collab import worker
    from collab.client.inbox import Inbox
    from collab.client.worker_service import Conversation
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    store = worker.Store(world.root)
    store.configure({"agent": "claude", "scope": "Coordinate"})
    world.send(WORDS, to="ann", when_back=True)
    assert "main_sent" not in store.snapshot(), "nobody has heard it yet, and it may be taken back"
    world.back()
    assert world.round()[0]["state"] == "recorded"
    given = []

    async def stand_in(*args, **by_name):
        given.append(json.dumps([args, by_name], default=str))
        return {"summary": "", "replies": [], "escalations": []}

    monkeypatch.setattr("collab.worker_runtime.run_turn", stand_in)
    inbox = Inbox(world.root)
    try:
        inbox.record(Envelope(seq=90, kind="chat", sender="ann", sender_id=world.ann.id, to="bob", to_id=world.bob.id, text="go on with what?"))
        await Conversation(SimpleNamespace(profile=world.profile, inbox=inbox, _http=None, snapshot={
            "participants": [{"name": "ann", "id": world.ann.id}]})).turn()
    finally:
        inbox.close()
    assert len(given) == 1 and WORDS in given[0]
    (noted,) = store.snapshot()["main_sent"]
    assert (noted["status"], noted["to_id"], noted["private"]) == ("delivered", world.ann.id, True)
    # Sent once more, its answer lost: noted once.
    with world.box._db() as db:
        db.execute("UPDATE ops SET state='queued', finished_at=0")
    world.round()
    assert len(store.snapshot()["main_sent"]) == 1


# -- taken back to collab 2.5 ---------------------------------------------------------------------------------------------------------

@pytest.mark.usefixtures("claude_code_participant")
def test_collab_2_5_reads_what_this_one_leaves(world, monkeypatch, tmp_path, released):  # noqa: F811
    """A person may take a session back to 2.5.0, and this branch writes rows that it has never seen: a kind in `operations.db`,
    keys in the worker's records, a field on an event, a column of an offer's answer. RUN BY THE RELEASED CODE ITSELF. It knows no
    kept messages: it sends one to the operations' route, is refused, and tells its person so. It is not lost in silence."""
    from collab import remote_requests, worker
    from collab.client.inbox import Inbox
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    store = worker.Store(world.root)
    store.configure({"agent": "claude", "scope": "Coordinate"})
    store.defer(store.send("typed", to="ann", to_id=world.ann.id), retry_at=0, error="ReadTimeout", unsure=True)
    world.send(WORDS, to="ann", when_back=True)
    (op_id,) = world.ids()
    inbox = Inbox(world.root)
    inbox.record(Envelope(seq=1, kind="chat", sender="ann", sender_id=world.ann.id, text="late", held_s=1325))
    inbox.close()
    with remote_requests.Inbox(world.root)._db() as db:
        db.execute("INSERT INTO replies(id,key,answer,sha256,sent,updated,kept_at) VALUES('r1','k','pass','s',0,1,'{}')")

    old = Older(released("v2.5.0"), tmp_path / "older")
    try:
        old("from collab import worker, remote_requests\nfrom collab.client import operations\nfrom collab.client.inbox import Inbox")
        old(f"ROOT = Path({str(world.root)!r}); box = operations.Outbox(ROOT)")
        assert old("[(r['text'], r['to_id']) for r in worker.Store(ROOT).outbox()]") == [["typed", world.ann.id]]
        assert old("[e.text for e in Inbox(ROOT, readonly=True).after(0)]") == ["late"]
        assert old("[r['answer'] for r in remote_requests.Inbox(ROOT).owed()[1]]") == ["pass"]
        assert old("box.figures()['queued']") == 1
        old("from collab.client.hub_client import OpRefused\nclass Hub:\n    def submit_op(self, op):\n        raise OpRefused(400, 'unknown_kind', 'no such kind')")
        assert old(f"operations.send(box, {op_id!r}, Hub(), background=True)['state']") == "refused"
        (told,) = old("[operations.describe_untold(r) for r in box.untold()]")
        assert op_id in told and "was not run" in told
    finally:
        old.close()


# -- an attempt, and what may be said of it ---------------------------------------------------------------------------------------------

def _while_it_goes(world, monkeypatch, meanwhile):
    """`meanwhile` runs when the message is on its way and before the hub has it; then the hub stores it."""
    real = HubClient._submit

    def submit(self, path, body):
        meanwhile()
        return real(self, path, body)
    monkeypatch.setattr(HubClient, "_submit", submit)


def test_taken_back_while_it_goes_it_is_never_called_unsent(world, monkeypatch):
    """The lease was 20 s and one attempt against a slow host took 26: «taken back; it was never sent», and then it arrived. WHAT IS
    PROMISED: one that is on its way when it is taken back MAY arrive, and its sender is told so. Nobody can call it back from there."""
    world.send(WORDS, when_back=True)
    (op_id,) = world.ids()
    world.back()
    said = []

    def meanwhile():
        said.append(kept.take_back(world.profile, op_id))
        with world.box._db() as db:                  # however long the lease is, once it is over
            db.execute("UPDATE ops SET lease_until=0")
        said.append(kept.take_back(world.profile, op_id))
    _while_it_goes(world, monkeypatch, meanwhile)
    world.round()
    assert said[0] == (False, "it is being sent at this moment; ask again in a few seconds")
    assert said[1][0] and "may be in the session" in said[1][1] and "never sent" not in said[1][1]
    assert len(world.chats()) == 1


def test_taken_back_while_the_host_is_looked_at_it_does_not_go(world, monkeypatch):
    """Between the claim and the sending lies the look at the host, up to half a minute long."""
    world.send(WORDS, when_back=True)
    (op_id,) = world.ids()
    world.back()
    real, said = HubClient.check_host, []

    def looks(self, **how):
        real(self, **how)
        if not said:
            with world.box._db() as db:
                db.execute("UPDATE ops SET lease_until=0")
            said.append(kept.take_back(world.profile, op_id))
    monkeypatch.setattr(HubClient, "check_host", looks)
    assert [o["state"] for o in world.round()] == ["withdrawn"]
    assert said == [(True, "taken back; it was never sent")] and world.chats() == []


def test_the_lease_is_kept_for_as_long_as_the_message_may_take(world, monkeypatch):
    world.send(WORDS, when_back=True)
    (op_id,) = world.ids()
    world.back()
    until = []

    def meanwhile():
        with world.box._db() as db:
            until.append(db.execute("SELECT lease_until, attempts FROM ops").fetchone())
    _while_it_goes(world, monkeypatch, meanwhile)
    world.round()
    assert until[0][0] - time.time() > 45 and until[0][1] == 1


@pytest.mark.parametrize("after", ["taken back", "its hour"])
def test_a_listener_killed_before_it_wrote_the_answer_down_leaves_it_open(world, monkeypatch, nowhere, after):
    """SIGKILL runs no handler. The hub had it and the row said that no attempt was ever made. Killed here by an exception that
    nothing in `send` sees."""
    class Killed(BaseException):
        pass

    def dies(self, *args, **how):
        raise Killed
    world.send(WORDS, when_back=True)
    (op_id,) = world.ids()
    world.back()
    with monkeypatch.context() as patch:
        patch.setattr(kept, "tell_the_worker", dies)
        patch.setattr(operations.Outbox, "unanswered", lambda *a, **k: None)
        with pytest.raises(Killed):
            world.round()
    assert len(world.chats()) == 1 and world.box.get(op_id)["attempts"] == 1
    world.profile.url = nowhere
    with world.box._db() as db:
        db.execute("UPDATE ops SET lease_until=0")
    if after == "taken back":
        said = kept.take_back(world.profile, op_id)[1]
    else:
        _aged(world, held.TYPED_LIFETIME)
        world.round()
        (said,) = _told(world)
        assert "may or may not be in the session" in kept.take_back(world.profile, op_id)[1], "and asked later, the same"
    assert "never sent" not in said and "NOT delivered" not in said and "may" in said


@pytest.mark.parametrize("status", [429, 503])
def test_a_host_that_said_not_now_has_not_had_it(world, monkeypatch, status):
    from collab.client.hub_client import NotAuthority, OpDeferred
    world.send(WORDS, when_back=True)
    (op_id,) = world.ids()
    world.back()
    answer = OpDeferred(30) if status == 429 else NotAuthority("frozen")
    monkeypatch.setattr(HubClient, "_submit", lambda *a: (_ for _ in ()).throw(answer))
    world.round()
    assert world.box.get(op_id)["attempts"] == 0
    with world.box._db() as db:
        db.execute("UPDATE ops SET lease_until=0")
    assert kept.take_back(world.profile, op_id) == (True, "taken back; it was never sent")


def test_the_hour_is_measured_by_its_own_stamp_and_not_by_the_time_of_day(world):
    """The row's `queued_at` is a time of day: with the clock put right by two hours meanwhile it ended at once, or lived for three."""
    world.send(WORDS, when_back=True)
    with world.box._db() as db:
        db.execute("UPDATE ops SET queued_at=queued_at-7200")
    assert [o["state"] for o in world.round()] == ["queued"]
    _aged(world, held.TYPED_LIFETIME)
    with world.box._db() as db:
        db.execute("UPDATE ops SET queued_at=?", (time.time(),))
    assert [o["state"] for o in world.round()] == ["expired"]


# -- what its sender sees -------------------------------------------------------------------------------------------------------------------

def test_it_answers_after_one_look_at_a_host_that_is_not_there(world, monkeypatch):
    """Each look costs up to five seconds in a cut that says nothing, and the command looked twice: 10.5 s across two hosts."""
    looks, real = [], HubClient.check_host
    monkeypatch.setattr(HubClient, "check_host", lambda self, **how: looks.append(1) or real(self, **how))
    assert world.send(WORDS, when_back=True) == 0
    assert len(looks) == 1 and len(world.ids()) == 1


def test_long_words_that_end_come_back_whole(world):
    text = "w" * 7980 + " the end."
    world.send(text, when_back=True)
    _aged(world, held.TYPED_LIFETIME)
    world.round()
    assert text in _told(world)[0]


def test_every_kept_message_can_be_found_and_taken_back(world, capsys):
    """`figures` has the first ten, and the ids of the rest were nowhere; and the panel named none as soon as a request waited too."""
    from collab.client.panels import Context, health
    for n in range(14):
        world.send(f"number {n}.", when_back=True)
    world.box.enqueue({"op_id": "op_" + "a" * 32, "kind": "launch.request", "body": {}})
    capsys.readouterr()
    assert world.send(kept=True) == 0
    listed = capsys.readouterr().out
    assert all(f"number {n}." in listed for n in range(14)) and listed.count("--take-back op_") == 14
    figures = world.box.figures()
    text, _ = health._outbox(Context(snapshot={}, events=[], me_id="", me_name="", now=0.0, status={"operations": figures}))
    assert "number 0." in text and "13 more: collab send --kept" in text and "1 waiting for the hub beside" in text


def test_status_shows_what_waits(world, capsys, monkeypatch, tmp_path):
    from collab.config import SessionProfile
    from collab.client.operations import Outbox
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "h"))
    mine = SessionProfile(session_id="s_1", url=world.profile.url, name="bob", host_name="ann", token="t", home=str(tmp_path / "h"), participant_id=world.bob.id)
    mine.save()
    for n in range(12):
        Outbox(mine.dir).enqueue(kept.message(f"number {n}.", to="ann", to_id=world.ann.id))
    assert cli.main(["status"]) == 0
    said = capsys.readouterr().out
    assert said.count("--take-back op_") == 10 and "to @ann «number 0.»" in said and "and 2 more: collab send --kept" in said


def test_a_send_whose_answer_was_lost_is_not_called_failed(world, capsys, monkeypatch):
    """Said again on «failed», it is in the session twice. The composer has said «outcome unknown» of the same since it was made."""
    import httpx
    world.back()

    def lost(self, env):
        self.check_host()
        raise HubError("cannot reach the hub") from httpx.ReadTimeout("no answer")
    monkeypatch.setattr(HubClient, "send", lost)
    assert world.send(WORDS) == 1
    said = capsys.readouterr()
    assert "outcome unknown" in said.out + said.err and "othing was sent" not in said.out + said.err


# -- what `worker off` sends, through the real client ------------------------------------------------------------------------------------------

@pytest.mark.usefixtures("claude_code_participant")
def test_whatever_a_worker_that_is_switched_off_sends_says_how_long_it_lay(world, tmp_path):
    """To a room, to one member, a file and a comment: four ways through `HubClient`, and each had to carry it by itself."""
    from collab import worker
    store = worker.Store(world.root)
    store.configure({"agent": "claude", "scope": "Coordinate"})
    world.hub.upsert_task("T_1", title="T", state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="alice")
    (tmp_path / "n.txt").write_text("x")
    store.send("to the room", to="", room="general")
    store.send("to ann", to="ann", to_id=world.ann.id)
    store.queue_file(tmp_path / "n.txt", room="general")
    store.queue_comment("task", "T_1", "tests pass")
    with store._db() as db:
        for row in db.execute("SELECT id,data FROM records WHERE kind='outbox'").fetchall():
            data = json.loads(row["data"])
            data["kept_at"]["at"] -= 1325
            db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps(data), row["id"]))
    world.back()
    assert cli.cmd_worker(SimpleNamespace(worker_action="off")) == 0
    late = [e for e in world.hub.history(viewer=None, limit=50) if e.held_s]
    assert sorted((e.kind, e.held_s // 60) for e in late) == [("chat", 22), ("chat", 22), ("file", 22), ("task", 22)]
    assert store.outbox() == []


@pytest.mark.usefixtures("claude_code_participant")
@pytest.mark.parametrize("lost, unsure", [(True, True), (False, False)])
def test_a_worker_that_is_switched_off_knows_what_may_have_arrived(world, monkeypatch, lost, unsure):
    import httpx
    from collab import worker
    store = worker.Store(world.root)
    store.configure({"agent": "claude", "scope": "Coordinate"})
    store.send(WORDS, to="ann", to_id=world.ann.id)
    if lost:
        world.back()

        def send(self, env):
            self.check_host()
            raise HubError("cannot reach the hub") from httpx.ReadTimeout("no answer")
        monkeypatch.setattr(HubClient, "send", send)
    assert cli.cmd_worker(SimpleNamespace(worker_action="off")) == 0
    assert (store.outbox()[0].get("unsure") is True) is unsure


def test_not_sent_is_said_only_where_the_hub_has_nothing(world, monkeypatch, capsys):
    """The host comes back right after the look that did not find it, and loses the answer to whatever is sent. The command once made
    an attempt of its own there: the hub had the message, and «kept, NOT sent» was printed of it."""
    import httpx
    real_submit, real_look, looks = HubClient._submit, HubClient.check_host, []

    def submit(self, path, body):
        real_submit(self, path, body)
        raise HubError("the answer was lost") from httpx.ReadTimeout("no answer")

    def look(self, **how):
        looks.append(1)
        if len(looks) == 1:
            world.back()
            raise HubError("cannot reach the hub") from httpx.ConnectError("refused")
        return real_look(self, **how)
    monkeypatch.setattr(HubClient, "_submit", submit)
    monkeypatch.setattr(HubClient, "check_host", look)
    assert world.send(WORDS, when_back=True) == 0
    assert "NOT sent" in capsys.readouterr().out and world.chats() == []


def test_a_kept_message_ends_by_the_longer_of_two_clocks(world):
    """The machine stood still for eight hours, three minutes by its own clock. Both clocks are stood in for."""
    world.send(WORDS, when_back=True)
    with world.box._db() as db:
        op = json.loads(db.execute("SELECT op FROM ops").fetchone()[0])
        op["kept_at"]["wall"] -= 8 * 3600
        db.execute("UPDATE ops SET op=?", (json.dumps(op, separators=(",", ":"), sort_keys=True),))
    world.back()
    assert [o["state"] for o in world.round()] == ["expired"] and world.chats() == []
    assert WORDS in _told(world)[0]
