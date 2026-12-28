"""Small lines that said more than was known, or something that was not so. Each was read in a session of its own, on 2026-12-27."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from collab import cli
from collab.client.daemon_files import DaemonPaths
from collab.config import SessionProfile


@pytest.fixture
def ann(live_server, tmp_path, monkeypatch):
    """A member with a profile of her own, as `collab join` leaves it; no listener runs. `bob` is there too."""
    store = live_server["store"]
    for name in ("ann", "bob"):
        store.add_participant(name, f"{name}-token", meta={"orchestration": 1})
    me = next(p for p in store.participants() if p.name == "ann")
    profile = SessionProfile(session_id="s_test", url=live_server["base"], name="ann", host_name="alice", token="ann-token",
                             home=str(tmp_path / "ann"), participant_id=me.id)
    profile.save(make_current=False)
    for asks in ("_require_profile", "_require_own_profile"):
        monkeypatch.setattr(cli, asks, lambda args, _p=profile: _p)
    monkeypatch.setattr(cli, "_to_here", lambda *a: None)
    return profile


def _runs(capsys, *words):
    args = cli.build_parser().parse_args(list(words))
    status = args.func(args)
    out = capsys.readouterr()
    return status, out.out, out.err


# -- who is there -----------------------------------------------------------------------------------------------

#: Those that ask the hub who has the name, up to the name.
NAMING = {"intake": ("intake", "new", "x", "--to"), "bring": ("bring", "x", "--to"), "inquire": ("inquire", "presence", "--to")}


@pytest.mark.parametrize("which", sorted(NAMING))
def test_with_the_host_away_nobody_says_that_a_name_is_not_there(ann, capsys, which):
    """«nobody here is called bob» OF SOMEBODY WHO WAS: the roster had not been read. With the host there it is so, and says what to type."""
    words = NAMING[which]
    status, *said = _runs(capsys, *words, "zoe")
    assert status == 1 and "nobody here is called zoe: `collab who` names those who are; nothing was sent or queued" in "".join(said)
    ann.url = "http://127.0.0.1:9"
    status, *said = _runs(capsys, *words, "bob")
    assert status == 1 and "cannot look up bob (" in "".join(said) and "nobody here is called" not in "".join(said)


# -- a listener that is stopped ----------------------------------------------------------------------------------

@pytest.mark.parametrize("words", [("recv", "--notice"), ("recv",), ("recv", "--json")])
def test_reading_with_the_listener_stopped_says_so_and_ends_well(ann, capsys, monkeypatch, words):
    """IT PRINTED NOTHING, as in a quiet conversation, and nobody looked for the listener. Not on the output, which a program reads, and with status 0: a
    hook or a loop on it does not end over this."""
    assert _runs(capsys, *words) == (0, "", "the listener is not running, and nothing arrives here until it does: `collab daemon start`\n")
    monkeypatch.setattr(cli, "is_running", lambda profile: 4711)
    assert _runs(capsys, *words) == (0, "", "")


# -- how long ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("since, says", [(60, "time left        9m\n"), (599, "time left        1s\n"), (601, "time left        expired\n")])
def test_what_is_left_of_a_proposal_is_not_ago(ann, capsys, monkeypatch, since, says):
    """«time left  9m ago» of one that had nine minutes left."""
    now = time.time()
    monkeypatch.setattr(cli, "time", SimpleNamespace(**{**vars(time), "time": lambda: now}))
    monkeypatch.setattr(cli, "config_new_consensus_minutes", lambda: 10)
    monkeypatch.setattr(cli, "_roster_now", lambda profile: [{"id": "p_bob", "name": "bob"}])
    monkeypatch.setattr(cli, "_open_proposal", lambda profile: {"id": "fs_1", "by": "ann", "by_id": "p_ann", "reason": "", "at": now - since, "votes": {}})
    assert says in _runs(capsys, "new", "--status")[1]


def test_no_line_says_ago_twice_or_of_what_has_lasted():
    """The three others that were made of the same words: «last delivered 5m ago ago», «declined for 3m ago» and «up 5m ago»."""
    from pathlib import Path
    source = Path(cli.__file__).read_text(encoding="utf-8")
    assert cli._span(300) == "5m" and cli._ago_seconds(300) == "5m ago"
    assert "_ago_seconds(time.time() - delivered)} ago" not in source and "declined for {_ago_seconds" not in source and "up {_ago_seconds" not in source


# -- a task that changes hands -----------------------------------------------------------------------------------

@pytest.mark.parametrize("change, text, line", [("handoff", "T_1 was offered to you", "T_1 was offered on"), ("release", "T_1 is no longer yours", "T_1 was let go"),
                                                ("accept", "T_1 is no longer yours", "T_1 was taken over")])
def test_a_task_that_changes_hands_is_told_without_empty_brackets(change, text, line):
    """«bob ownership: T_1 was offered to you []»: a state stood in the brackets, and this message has none."""
    from collab.protocol import KIND_TASK, Envelope, task_line
    body = {"action": "ownership", "id": "T_1", "change": change, "previous_owner_id": "p_1", "handoff_to_id": "", "by_host": False}
    assert Envelope(kind=KIND_TASK, sender="bob", sender_id="p_bob", text=text, body=body).render_line() == f"[task T_1] bob: {text}"
    assert task_line(body) == line, "and in no word of the protocol's"


# -- a board on which everything is done --------------------------------------------------------------------------

def test_a_board_with_everything_done_is_not_an_empty_one(ann, capsys):
    """«no tasks yet» of a board with every task finished. CLOSED, and not «finished or cancelled»: one that failed is neither."""
    assert "no tasks yet" in _runs(capsys, "task", "list", "--open")[1]
    _runs(capsys, "task", "propose", "tidy up")
    _runs(capsys, "task", "propose", "tidy down")
    rows = cli._client(ann).__enter__().tasks()
    assert "tidy up" in _runs(capsys, "task", "list", "--open")[1]
    for row, ends in zip(rows, ("cancel", "fail")):
        _runs(capsys, "task", "claim", "--id", row["id"])
        assert _runs(capsys, "task", ends, "--id", row["id"])[0] == 0
    assert "no open tasks; 2 closed — `collab task list` has them" in _runs(capsys, "task", "list", "--open")[1]
    assert "tidy up" in _runs(capsys, "task", "list")[1]


# -- the worker's own sending --------------------------------------------------------------------------------------

def test_a_message_through_the_worker_to_a_name_that_is_not_there_is_refused_in_words(ann, capsys, monkeypatch):
    """`collab worker send --to zoe` ENDED IN A TRACEBACK. It is the one subcommand of the worker's that asks the hub and did not take its refusal
    (`off` asks too, and does). Status 1, as its other refusals, and nothing waits in the outbox."""
    from collab import worker
    monkeypatch.setattr(worker.Store, "enabled", lambda self: True)
    status, *said = _runs(capsys, "worker", "send", "--to", "zoe", "x")
    assert status == 1 and "nobody here is called zoe: `collab who` names those who are; nothing was sent or queued" in "".join(said)
    ann.url = "http://127.0.0.1:9"
    status, *said = _runs(capsys, "worker", "send", "--to", "bob", "x")
    assert status == 1 and "cannot look up bob (" in "".join(said)
    assert worker.Store(ann.dir).outbox() == []


# -- a task that was let go --------------------------------------------------------------------------------------

@pytest.fixture
def at_work(ann, live_server, capsys):
    """ann has claimed a task, and her listener has said so. `beat()` is one turn of that listener's own renewal; `later()` moves ITS CLOCK past it."""
    import asyncio

    import httpx

    from collab.client import daemon as listener
    from collab.client.hub_client import HubClient
    _runs(capsys, "task", "propose", "tidy up")
    with HubClient(live_server["base"], "bob-token") as bob:
        task = bob.tasks()[0]["id"]
        assert _runs(capsys, "task", "claim", "--id", task)[0] == 0
        mine = listener.Daemon(ann)

        def beat():
            async def once():
                async with httpx.AsyncClient() as client:
                    await mine._renew_activity(client)
            asyncio.run(once())

        def said():
            """What #general was told of ann since the last time it was asked."""
            events = [e for e in live_server["store"].history(limit=200) if e.kind == "activity" and e.sender == "ann" and e.seq > said.seen]
            said.seen = max([said.seen, *(e.seq for e in events)])
            return [(e.body.get("state"), e.body.get("task")) for e in events]
        said.seen = 0
        beat()
        said()

        def later():
            mine._activity_sent_at -= listener.ACTIVITY_REFRESH + 1
        yield SimpleNamespace(task=task, bob=bob, listener=mine, beat=beat, later=later, said=said, profile=ann, store=live_server["store"],
                              roster=lambda: next(p for p in bob.participants()["participants"] if p["name"] == "ann").get("activity") or {})


def _checked(capsys):
    return _runs(capsys, "check", "--verbose")[1]


def test_a_task_that_was_released_is_said_to_be_worked_on_by_nobody(at_work, capsys):
    """THE HUB WAS NEVER STOPPED. It showed her idle; her own copy had «working», `collab check` found the two apart, and five minutes later her listener told
    everybody «working on» the task that she had let go."""
    assert at_work.roster()["task"] == at_work.task
    status, out, _ = _runs(capsys, "task", "release", "--id", at_work.task)
    assert status == 0 and "and you are shown as idle again" in out and at_work.said() == [("idle", None)]
    assert at_work.roster()["state"] == "idle" and "but only here, not on the roster" not in _checked(capsys)
    at_work.beat()
    at_work.later()
    at_work.beat()
    assert at_work.roster()["state"] == "idle" and "but only here, not on the roster" not in _checked(capsys)
    assert ("working", at_work.task) not in at_work.said()


@pytest.mark.parametrize("heard", ["at once", "away at that moment"])
def test_a_task_that_the_other_side_took_is_over_here_too(at_work, capsys, heard):
    """NO COMMAND RUNS HERE as somebody accepts it. The listener hears `ownership`, or the accept that everybody hears, and asks the board; one that was
    away asks before it says those words again."""
    from collab import activity
    _runs(capsys, "task", "handoff", "--id", at_work.task, "--to", "bob")
    at_work.later()
    at_work.beat()
    assert at_work.said() == [("working", at_work.task)], "hers until it is taken"
    at_work.bob.task_action("claim", task_id=at_work.task)
    if heard == "at once":
        for event in at_work.store.history(limit=10, viewer=at_work.profile.participant_id):
            at_work.listener._note_our_task(event)
    else:
        at_work.later()
    at_work.beat()
    assert at_work.said() == [("idle", None)] and activity.read_local(at_work.profile)["state"] == "idle" and at_work.roster()["state"] == "idle"
    assert "but only here, not on the roster" not in _checked(capsys)


@pytest.mark.parametrize("ends", ["she lets it go", "the other side takes it"])
def test_a_private_rooms_task_is_over_too_and_its_title_was_told_to_nobody_outside(at_work, capsys, ends):
    """WHERE TWO MENDS MEET: the claim sends no title of a private room's task, and its words are known as hers all the same. The hub shows the others no
    task, so a listener that went by that would not have known what to ask about."""
    from collab import activity
    bob = at_work.bob.participants()["participants"]
    at_work.bob.create_room("quiet", private=True, members=[p["id"] for p in bob if p["name"] == "ann"])
    at_work.bob.task_action("propose", title="move the vault", room="quiet")
    hidden = next(t["id"] for t in at_work.bob.tasks() if t["title"] == "move the vault")
    _runs(capsys, "task", "release", "--id", at_work.task)
    at_work.said()
    status, out, _ = _runs(capsys, "task", "claim", "--id", hidden)
    assert status == 0 and "shows you at private work" in out and activity.of_our_task(at_work.profile) == hidden
    at_work.later()
    at_work.beat()
    assert at_work.roster()["what"] == "move the vault" and at_work.said()[-1] == ("working", None)
    assert "vault" not in str([e.to_dict() for e in at_work.store.history(limit=200) if e.kind == "activity"])
    if ends == "she lets it go":
        assert "and you are shown as idle again" in _runs(capsys, "task", "release", "--id", hidden)[1]
    else:
        _runs(capsys, "task", "handoff", "--id", hidden, "--to", "bob")
        at_work.bob.task_action("claim", task_id=hidden)
        at_work.later()
    at_work.beat()
    assert activity.read_local(at_work.profile)["state"] == "idle" and at_work.said()[-1] == ("idle", None) and at_work.roster()["state"] == "idle"


@pytest.mark.parametrize("said", ["the claim's words, and no listener had said them yet", "words of her own, said since"])
def test_whichever_words_were_said_of_a_task_that_was_hers_are_over_with_it(at_work, capsys, said):
    """KNOWN TO HAVE BEEN HERS by the claim, where nobody asked the board before it was gone; and by the board, where `collab working --task` came after."""
    from collab import activity
    if said.startswith("the claim"):
        _runs(capsys, "task", "release", "--id", at_work.task)
        _runs(capsys, "task", "claim", "--id", at_work.task)
    else:
        _runs(capsys, "working", "the tricky half", "--task", at_work.task)
        at_work.beat()
    _runs(capsys, "task", "handoff", "--id", at_work.task, "--to", "bob")
    at_work.bob.task_action("claim", task_id=at_work.task)
    at_work.later()
    at_work.beat()
    assert activity.read_local(at_work.profile)["state"] == "idle" and at_work.said()[-1] == ("idle", None)


def test_who_lets_one_task_go_while_at_another_stays_at_that(at_work, capsys):
    """And a task claimed again is not ended by the older release, which a listener that was away hears after it."""
    from collab import activity
    _runs(capsys, "task", "propose", "tidy down")
    other = next(t["id"] for t in at_work.bob.tasks() if t["title"] == "tidy down")
    _runs(capsys, "task", "claim", "--id", other)
    assert "shown as idle" not in _runs(capsys, "task", "release", "--id", at_work.task)[1]
    _runs(capsys, "task", "release", "--id", other)
    _runs(capsys, "task", "claim", "--id", other)
    at_work.said()
    for event in at_work.store.history(limit=200):
        at_work.listener._note_our_task(event)
    at_work.beat()
    assert at_work.said() == [("working", other)] and activity.read_local(at_work.profile)["task"] == other == at_work.roster()["task"]


def test_words_about_somebody_elses_task_are_left_alone(at_work, capsys):
    """`collab working --task T` of one that was never hers is a statement of its own."""
    from collab import activity
    at_work.bob.task_action("propose", title="bob's own")
    other = next(t["id"] for t in at_work.bob.tasks() if t["title"] == "bob's own")
    at_work.bob.task_action("claim", task_id=other)
    _runs(capsys, "working", "reading along", "--task", other)
    at_work.later()
    at_work.beat()
    assert activity.read_local(at_work.profile)["what"] == "reading along" and at_work.said()[-1] == ("working", other)


def _answers(monkeypatch, *, status=200, body=b"", headers=None, fails=None, asked=None):
    """What the hub says of one task, forged: everything else goes to the hub that there is."""
    import contextlib

    import httpx
    real = httpx.AsyncClient.stream

    def stream(self, method, url, **kw):
        if not url.endswith("/tasks"):
            return real(self, method, url, **kw)
        if asked is not None:
            asked.append(kw.get("params"))
        if fails is not None:
            raise fails

        @contextlib.asynccontextmanager
        async def forged():
            yield httpx.Response(status, headers=headers, stream=httpx.ByteStream(body), request=httpx.Request(method, url))
        return forged()
    monkeypatch.setattr(httpx.AsyncClient, "stream", stream)


def _row(at_work, **kw):
    import json
    return json.dumps({"tasks": [{"id": at_work.task, "state": "TASK_STATE_WORKING", "owner_id": "p_other", "owner": "bob", **kw}]}).encode()


@pytest.mark.parametrize("answer", ["nobody there", "a fault", "no board", "not in it", "no json", "compressed", "another's, and compressed"])
def test_what_is_not_known_of_a_task_is_no_no(at_work, monkeypatch, answer):
    """WITHHELD, THE WORDS GREW OLD: with a board that failed and a hub that answered all else, a member at work read as «last said … not since» after a quarter
    of an hour. They are said as they stand, and nobody is set to idle for an answer that did not come."""
    import httpx

    from collab import activity
    _answers(monkeypatch, **{"nobody there": {"fails": httpx.ConnectError("nobody there")}, "a fault": {"status": 500, "body": _row(at_work)},
                             "no board": {"body": b'{"tasks": null}'}, "not in it": {"body": b'{"tasks": []}'}, "no json": {"body": b"[" * 100_000},
                             "compressed": {"body": b"x", "headers": {"content-encoding": "gzip"}},
                             "another's, and compressed": {"body": _row(at_work), "headers": {"content-encoding": "br"}}}[answer])
    at_work.later()
    at_work.beat()
    assert at_work.said() == [("working", at_work.task)] and activity.read_local(at_work.profile)["task"] == at_work.task


def test_the_board_is_asked_about_that_one_task(at_work, monkeypatch):
    """A list of the open ones may be cut, and a task that fell off it read as somebody else's."""
    asked = []
    _answers(monkeypatch, body=_row(at_work), asked=asked)
    at_work.later()
    at_work.beat()
    assert asked == [{"task": at_work.task}] and at_work.said() == [("idle", None)]
    monkeypatch.undo()
    at_work.bob.task_action("propose", title="another")
    rows = at_work.bob._request("GET", "/ext/collab/v1/tasks", params={"task": at_work.task})["tasks"]
    assert [row["id"] for row in rows] == [at_work.task], "and the hub answers about no other"


@pytest.mark.parametrize("ours, row, is_ours", [
    ("p_me", {"owner_id": "p_me", "owner": "a name that was changed"}, True), ("p_me", {"owner_id": "p_other", "owner": "ann"}, False),
    ("p_me", {"owner_id": "", "owner": ""}, False), ("p_me", {"owner_id": None, "owner": None}, False),
    ("p_me", {"owner_id": "p_me", "owner": "ann", "state": "TASK_STATE_COMPLETED"}, False), ("p_me", {"owner_id": "p_me", "state": "TASK_STATE_FAILED"}, False),
    ("", {"owner_id": "p_me", "owner": "ann"}, True), ("", {"owner_id": "p_other", "owner": "bob"}, None), ("p_me", {"owner_id": "", "owner": "bob"}, None)])
def test_whose_a_task_is_goes_by_the_id_and_a_name_alone_never_says_no(at_work, monkeypatch, ours, row, is_ours):
    """A member whose profile had no participant id yet – the roster had not been readable – was set to idle at its own work. And a closed task keeps its
    owner: «working on» it would have been renewed for ever."""
    import asyncio

    import httpx
    _answers(monkeypatch, body=_row(at_work, **row))
    monkeypatch.setattr(at_work.listener.profile, "participant_id", ours)

    async def ask():
        async with httpx.AsyncClient() as client:
            return await at_work.listener._have_we(client, at_work.task)
    assert asyncio.run(ask()) is is_ours


def test_a_task_that_somebody_else_closed_is_worked_on_by_nobody(at_work):
    """Played with the hub: it still has her as its owner."""
    at_work.store._db.execute("UPDATE tasks SET state='TASK_STATE_COMPLETED' WHERE id=?", (at_work.task,))
    at_work.store._task_rev += 1
    at_work.later()
    at_work.beat()
    assert at_work.said() == [("idle", None)]


@pytest.mark.parametrize("hub", ["sends without end", "a byte now and then", "says nothing"])
def test_a_hub_that_does_not_end_its_answer_costs_little_and_holds_nobody_up(at_work, monkeypatch, hub):
    """MEASURED BEFORE: 1,899 MiB and 5.8 s of processor within 6.5 s for the first; the second was not over after 30 s. And a wake's own word waited for the
    lock that was held meanwhile."""
    import asyncio
    import resource
    import time as clock

    import httpx

    from collab.client import daemon as listener
    monkeypatch.setattr(listener, "WHOSE_SECONDS", 1.5)
    taken = []

    async def serve(reader, writer):
        try:
            asked = await reader.readuntil(b"\r\n\r\n")
            if b"/tasks" not in asked.split(b"\r\n")[0]:
                taken.append(clock.monotonic())
                writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\nconnection: close\r\n\r\n{}")
                await writer.drain()
                return
            if hub == "says nothing":
                await asyncio.sleep(30)
            writer.write(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n\r\n")
            while True:
                writer.write(b"x" * 65536 if hub == "sends without end" else b"x")
                await writer.drain()
                if hub != "sends without end":
                    await asyncio.sleep(0.2)
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    async def play():
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        monkeypatch.setattr(at_work.listener.profile, "url", "http://127.0.0.1:%d" % server.sockets[0].getsockname()[1])
        async with httpx.AsyncClient() as client:
            began, used = clock.monotonic(), resource.getrusage(resource.RUSAGE_SELF)
            at_work.later()
            beat = asyncio.create_task(at_work.listener._renew_activity(client))
            await asyncio.sleep(0.2)
            await asyncio.wait_for(at_work.listener._report_activity(client), 1.0)      # a wake's own word
            woken = taken[0] - began
            await asyncio.wait_for(beat, 6)
            spent = resource.getrusage(resource.RUSAGE_SELF)
        server.close()
        return clock.monotonic() - began, woken, spent.ru_utime + spent.ru_stime - used.ru_utime - used.ru_stime, spent.ru_maxrss - used.ru_maxrss
    took, woken, cpu, grown = asyncio.run(play())
    print(f"{hub}: {took:.2f} s, woken after {woken:.2f} s, {cpu:.2f} s of processor, {grown / 1024:.0f} MiB more")
    assert took < 6 and woken < 1.2 and cpu < 1.5 and grown < 64 * 1024


def test_talk_about_her_task_has_nobody_ask_and_nothing_said(at_work, monkeypatch):
    """Ten comments in twenty seconds made seven lines to everybody."""
    asked = []
    _answers(monkeypatch, body=_row(at_work), asked=asked)
    before = max(e.seq for e in at_work.store.history(limit=50))
    at_work.bob.add_comment("task", at_work.task, "well done")
    for event in at_work.store.history(limit=50):
        if event.seq > before:
            at_work.listener._note_our_task(event)
    at_work.beat()
    assert asked == [] and at_work.said() == []


def test_what_is_heard_while_the_words_are_being_posted_is_asked_after(at_work, monkeypatch):
    """The post that returned wrote down when it was sent, over the mark that the event had made: bob had the task, and she was at work on it for five minutes."""
    import httpx

    from collab import activity
    _task_of(at_work)
    real, once = httpx.AsyncClient.post, []

    async def post(self, url, **kw):
        if not once:
            once.append(1)
            at_work.bob.task_action("claim", task_id=at_work.task)
            for event in at_work.store.history(limit=10, viewer=at_work.profile.participant_id):
                at_work.listener._note_our_task(event)
        return await real(self, url, **kw)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    at_work.later()
    at_work.beat()
    at_work.beat()
    assert once and activity.read_local(at_work.profile)["state"] == "idle" == at_work.roster()["state"]


def _task_of(at_work):
    from collab.client.hub_client import HubClient
    with HubClient(at_work.profile.url, at_work.profile.token) as ann:
        ann.task_action("handoff", task_id=at_work.task, to="bob")


@pytest.mark.parametrize("verb, next_too", [("complete", True), ("release", False)])
def test_the_command_says_its_lines_where_the_listener_was_faster(at_work, monkeypatch, capsys, verb, next_too):
    """The listener had set the copy to idle before the command looked at it, and neither line was printed. After a release nothing is said of the next task."""
    from collab import activity, task_pickup
    from collab.client.hub_client import HubClient
    real = HubClient.task_action
    monkeypatch.setattr(task_pickup, "completion_offer", lambda *a: "next")

    def action(self, *a, **kw):
        done = real(self, *a, **kw)
        activity.write_local(at_work.profile, activity.sanitise({"state": "idle"}))
        return done
    monkeypatch.setattr(HubClient, "task_action", action)
    out = _runs(capsys, "task", verb, "--id", at_work.task)[1]
    assert "and you are shown as idle again" in out and ("next: `collab task list --open`" in out) is next_too


def test_a_claim_is_known_to_be_hers_where_the_hub_did_not_take_the_words(at_work, monkeypatch, capsys):
    """The hub took the claim and not the activity: her own copy knows whose the task is all the same."""
    from collab import activity
    from collab.client.hub_client import HubClient, HubError
    _runs(capsys, "task", "release", "--id", at_work.task)

    def refused(self, *a, **kw):
        raise HubError("busy")
    monkeypatch.setattr(HubClient, "report_activity", refused)
    _runs(capsys, "task", "claim", "--id", at_work.task)
    assert activity.of_our_task(at_work.profile) == at_work.task


def test_what_she_says_while_the_board_is_asked_is_what_stands(at_work, monkeypatch):
    """The answer is about the words that were there as it was asked: she began on something else meanwhile, and that was made idle."""
    import httpx

    from collab import activity
    real = httpx.AsyncClient.stream

    def stream(self, method, url, **kw):
        activity.write_local(at_work.profile, {"state": "working", "what": "something else"})
        return real(self, method, url, **kw)
    at_work.bob.task_action("propose", title="x")
    monkeypatch.setattr(httpx.AsyncClient, "stream", stream)
    at_work.later()
    at_work.beat()
    assert activity.read_local(at_work.profile)["what"] == "something else" and at_work.said() == [("working", None)]


@pytest.mark.parametrize("listener", ["there", "down as it was taken"])
def test_a_whole_listener_hears_that_the_task_is_somebody_elses(live_server, tmp_path, monkeypatch, capsys, listener):
    """Played through: the command, the feed, the beat. Within a beat or two where the listener is there, and before a word is said where it is started later."""
    from collab import activity
    from collab.client.hub_client import HubClient
    from whole_daemon import World, until
    world = World(live_server, tmp_path / "cal")
    for asks in ("_require_profile", "_require_own_profile"):
        monkeypatch.setattr(cli, asks, lambda args: world.profile)

    def told():
        return [(e.body.get("state"), e.body.get("task")) for e in world.store.history(limit=200) if e.kind == "activity" and e.sender == "cal"]

    def over():
        return activity.read_local(world.profile).get("state") == "idle" and told()[-1] == ("idle", None)
    with HubClient(live_server["base"], "ann-token") as ann:
        ann.task_action("propose", title="tidy up")
        task = ann.tasks()[0]["id"]

        def first(daemon):
            _runs(capsys, "task", "claim", "--id", task)
            until(lambda: daemon._last_activity.get("task") == task, "said by the listener", 20)
            _runs(capsys, "task", "handoff", "--id", task, "--to", "ann")
            if listener == "there":
                ann.task_action("claim", task_id=task)
                until(over, "heard", 20)
        world.run(first)
        if listener != "there":
            ann.task_action("claim", task_id=task)
            assert activity.read_local(world.profile)["state"] == "working"
            before = len(told())
            world.run(lambda daemon: until(over, "asked", 20))
            assert ("working", task) not in told()[before:]
