"""`collab inquire`: a plain question to any peer, and one a listener can answer by itself (R3.9).

Through the real parser and a real hub. The faults looked for: a sentence or a
body that the listener at the other end does not take for the question; a
question that means nothing to a peer that knows only text.
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from collab import cli, inquire_cli, worker
from collab.client import responder
from collab.client.hub_client import HubClient
from collab.client.responder import Held, Reply
from collab.worker import Store

pytestmark = pytest.mark.usefixtures("claude_code_participant")


@pytest.fixture
def world(live_server, monkeypatch, tmp_path):
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    store = live_server["store"]
    people = {n: store.add_participant(n, f"{n}-token") for n in ("ann", "bob")}
    client = lambda profile=None: HubClient(live_server["base"], "ann-token")  # noqa: E731
    monkeypatch.setattr(cli, "_client", client)
    monkeypatch.setattr(cli.onboard, "ensure_daemon", lambda *a, **kw: None)
    profile = SimpleNamespace(name="ann", participant_id=people["ann"].id, dir=tmp_path / "ann", session_id="s_test",
                              room="general", url=live_server["base"], token="ann-token")
    profile.dir.mkdir()
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)

    def run(*argv):
        args = cli.build_parser().parse_args(["inquire", *argv])
        return args.func(args)

    def heard(who="bob"):
        return [e for e in store.history(viewer=people[who].id, limit=50) if e.kind == "chat"]
    return SimpleNamespace(run=run, heard=heard, people=people, profile=profile, base=live_server["base"], store=store)


def _held(me):
    now = time.time()
    return Held({"state": "working", "what": "x", "since": now, "stated_at": now, "updated_at": now},
                {"quotas": {"five_hour": {"used_pct": 5}}, "reported_at": now}, True, [], [])


def test_each_sentence_is_the_question_it_goes_with():
    assert set(inquire_cli.SENTENCES) == set(responder.KINDS)
    for kind, sentence in inquire_cli.SENTENCES.items():
        assert responder.PHRASES[responder.fold(sentence)] == kind


@pytest.mark.parametrize("kind", responder.KINDS)
@pytest.mark.parametrize("where", ["to", "room"])
def test_what_arrives_is_a_plain_sentence_that_a_listener_can_answer(world, capsys, kind, where):
    assert world.run(kind, f"--{where}", "bob" if where == "to" else "general") == 0
    (message,) = world.heard()
    assert message.text == inquire_cli.SENTENCES[kind] and message.body["ask"] == kind
    bob, ann = world.people["bob"].id, world.people["ann"].id
    found = responder.answer(message, bob, _held(bob), time.time())
    assert isinstance(found, Reply) and found.kind == kind, found
    assert (found.to_id, found.room) == ((ann, "") if where == "to" else ("", "general"))
    assert "the answer comes as a message" in capsys.readouterr().out


def test_a_question_to_one_is_read_by_nobody_else(world):
    world.store.add_participant("cal", "cal-token")
    world.people["cal"] = next(p for p in world.store.participants() if p.name == "cal")
    assert world.run("status", "--to", "bob") == 0
    assert len(world.heard("bob")) == 1 and world.heard("cal") == []


@pytest.mark.asyncio
async def test_through_a_worker_it_waits_its_turn_and_arrives_the_same(world, capsys):
    """The outbox adds a key of its own to the body; the listener must still know the question."""
    import httpx

    from collab.client.inbox import Inbox
    from collab.client.worker_service import Conversation
    state = Store(world.profile.dir)
    state.configure({"agent": "claude", "scope": "test"})
    assert world.run("status", "--to", "bob", "--json") == 0
    told = json.loads(capsys.readouterr().out)
    assert (told["state"], told["ask"]) == ("queued", "status") and world.heard() == []
    assert [r["id"] for r in state.outbox()] == [told["id"]]
    async with httpx.AsyncClient() as http:
        service = Conversation(SimpleNamespace(profile=world.profile, inbox=Inbox(world.profile.dir), snapshot={}, _http=http))
        await service._flush(state, state.snapshot()["generation"])
    (message,) = world.heard()
    bob = world.people["bob"].id
    assert isinstance(responder.answer(message, bob, _held(bob), time.time()), Reply), message.body


def test_what_cannot_be_asked_is_refused_and_nothing_is_sent(world, capsys):
    for argv in (("status", "--to", "nobody"), ("status", "--to", "ann"), ("status", "--room", "no such room")):
        assert world.run(*argv, "--json") == 1, argv
        assert json.loads(capsys.readouterr().out)["state"] == "refused"
    for argv in ((), ("status",), ("weather", "--to", "bob"), ("status", "--to", "bob", "--room", "general")):
        with pytest.raises(SystemExit):
            world.run(*argv)
    assert world.heard() == [] and not worker.pending_count_readonly(world.profile.dir)


def test_a_script_reads_what_was_sent(world, capsys):
    assert world.run("quota", "--room", "general", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"state": "sent", "ask": "quota", "to": "", "room": "general",
                                                   "text": "How much quota do you have left?"}
