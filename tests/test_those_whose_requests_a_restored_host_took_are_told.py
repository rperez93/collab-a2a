"""A host started from a backup made before a handoff answers «recorded» until it hears of its successor. Whoever had asked
kept that «recorded» for good: nothing sent it again, and nobody said that the session might not have it.

Now that host tells the machines that are connected as it lets go, each of its own requests and by their ids. A machine acts on
it for requests that its own outbox has as recorded by that very host, says so once to whoever asked, and sends nothing.

WHAT THIS DOES NOT SHOW, because it is not so: a message, a task or a comment is in no outbox, and of those their author is told only
how many (test_of_messages_a_restored_host_took_their_author_is_told_how_many.py); and nobody is told who is not connected in that
moment, nor by a backup that never hears of its successor."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from collab import cli, launch_cli, succession
from collab.client import former_host, given_back, intake, operations
from collab.client.hub_client import HubClient
from collab.compatibility import request_headers
from collab.config import SessionProfile
from collab.server import held_here, tell_authors
from older import Older
from test_a_restored_host_lists_what_it_alone_holds import ask, listed, member, silent_successor, watched  # noqa: F401
from test_a_returning_host_does_not_republish import machine  # noqa: F401 – the fixture
from test_older_clients_meet_this_hub import released  # noqa: F401 – the fixture
from whole_daemon import World, until

WORDS = "the words are in no telling"


def _op(session, kind="intake.create", **more):
    return {"op_id": "op_" + os.urandom(16).hex(), "kind": kind, "session": session, "v": 1, **({"body": {"text": WORDS}} | more)}


def _profile(machine, who, home):  # noqa: F811
    made = SessionProfile(session_id=machine.cfg.session_id, url=machine.now().local_url, name=who.name, host_name="alice",
                          token=who.token, participant_id=who.id, home=str(home))
    made.save(make_current=False)
    return made


# --- 1: whoever asked learns of it, once, and nothing is sent ------------------------------------------

def test_a_member_whose_request_a_restored_host_recorded_is_told_once_and_nothing_is_sent_again(machine, tmp_path):  # noqa: F811
    """THE WHOLE OF IT: a hub process on the restored file, a whole listener for ann and none for bob."""
    ann, bob = member(machine), member(machine, "bob")
    new, proves = silent_successor(machine)
    p = machine.start()
    hers, his = _profile(machine, ann, tmp_path / "ann"), _profile(machine, bob, tmp_path / "bob")
    mine, theirs = _op(hers.session_id), _op(his.session_id)
    box = operations.Outbox(hers.dir)

    def meanwhile(listener):
        assert operations.submit(hers, mine)["state"] == operations.submit(his, theirs)["state"] == "recorded"
        assert ask(machine, ann, "POST", "/messages", {"text": "a message", "room": "general"}).status_code == 200
        assert box.untold() == []
        new.key = proves
        assert p.wait(timeout=60) == 0
        until(lambda: box.get(mine["op_id"])["state"] == operations.FORMER_HOST, "the telling in ann's outbox", 10)
    World.run(SimpleNamespace(profile=hers), meanwhile)
    assert {mine["op_id"], theirs["op_id"]} <= {w["id"] for w in listed(machine)["writes"]}
    # ONCE, WITH WHAT IS NEEDED TO SEND IT AGAIN, and found again until its day is over.
    [row] = box.untold()
    assert [one["text"] for one in given_back.rows(hers.dir)] == ["a message"], "whole, and so in no count beside it"
    line = operations.describe_untold(row)
    assert row["op_id"] == mine["op_id"] and f"`collab again {mine['op_id']}`" in line and "may not be in the session" in line
    assert "intake.create" in line and WORDS not in line
    box.told(row["op_id"])
    assert box.untold() == [] and box.figures()[operations.FORMER_HOST] == [mine["op_id"]] and box.figures()["not_run"] == []
    # NOTHING BY ITSELF: neither in the outbox nor at the new host.
    assert box.due() == [] and box.figures()["queued"] == 0
    assert not any(b"POST" in r.split(b"\r\n")[0] for r in new.raw)
    # THE LIMIT THAT REMAINS: nobody listened for bob in that moment.
    assert operations.Outbox(his.dir).get(theirs["op_id"])["state"] == "recorded" and operations.Outbox(his.dir).untold() == []


@pytest.mark.parametrize("first", ["the answer", "the telling"])
def test_the_telling_is_taken_in_whichever_comes_first(outbox, monkeypatch, first):
    """The answer to the command and the telling come by two connections. Read once, a telling that was first changed nothing,
    and the entry said «recorded» for good a moment later."""
    import asyncio
    from collab.client.daemon import Daemon
    listener = Daemon.__new__(Daemon)
    listener.profile = outbox.profile
    monkeypatch.setattr(Daemon, "FORMER_HOST_AGAIN", 0.3)
    op = _op("s_x")
    outbox.box.enqueue(op)

    def answered():
        outbox.box.settle(op["op_id"], "recorded", {}, host=succession.Term(3, OLD[1]))

    async def both():
        if first == "the answer":
            answered()
        listener._hear_a_former_host(json.dumps(outbox.says([op["op_id"]])))
        await asyncio.sleep(0.15)
        assert outbox.state(op["op_id"]) == ("queued" if first == "the telling" else operations.FORMER_HOST)
        if first == "the telling":
            answered()
        await asyncio.gather(*listener._former_host_said)
    asyncio.run(both())
    assert outbox.state(op["op_id"]) == operations.FORMER_HOST and [r["op_id"] for r in outbox.box.untold()] == [op["op_id"]]


# --- 2: only what this outbox recorded with that host ----------------------------------------------------

OLD, ANOTHER = succession.new_signing_key(), succession.new_signing_key()


@pytest.fixture
def outbox(tmp_path):
    """An outbox with one request that the host of term 3 recorded; `says` makes a telling, `state` is that request's."""
    profile = SimpleNamespace(session_id="s_x", participant_id="p_ann", dir=tmp_path)
    box = operations.Outbox(tmp_path)

    def recorded(host=succession.Term(3, OLD[1]), kind="intake.create"):
        op = _op("s_x", kind)
        box.enqueue(op)
        box.settle(op["op_id"], "recorded", {"operation": {}}, host=host)
        return op["op_id"]

    def says(ids, key=OLD, **other):
        said = {"session": "s_x", "term": 3, "to": "p_ann", "ids": ids, **other}
        return {**said, "signature": succession.sign(key[0], "former-host", said)}
    mine = recorded()
    return SimpleNamespace(box=box, profile=profile, recorded=recorded, says=says, mine=mine, state=lambda one=mine: box.get(one)["state"],
                           hear=lambda said: former_host.heard(profile, said if isinstance(said, str) else json.dumps(said)))


def test_a_telling_from_anybody_else_or_about_anything_else_changes_nothing(outbox):
    o, other = outbox, "op_" + "0" * 32
    good = o.says([o.mine])
    for what, said in {
            "another host's key": o.says([o.mine], key=ANOTHER),
            "another term, signed by the same host": o.says([o.mine], term=4),
            "another session": o.says([o.mine], session="s_y"),
            "for somebody else": o.says([o.mine], to="p_bob"),
            "ids put in after it was signed": {**o.says([other]), "ids": [other, o.mine]},
            "a term put in after it was signed": {**o.says([o.mine], term=2), "term": 3},
            "signed for another purpose": {**good, "signature": succession.sign(OLD[0], "grant", {k: v for k, v in good.items() if k != "signature"})},
            "no signature": {**good, "signature": ""}, "one that is no text": {**good, "signature": [1]},
            "a field put in after it was signed": {**good, "send": "it"}, "one less": {k: v for k, v in good.items() if k != "to"},
            "an id nobody has": o.says([other]), "no ids": o.says([]), "ids that are none": o.says([o.mine, 5]),
            "too many": o.says([o.mine] * (former_host.MOST + 1)), "true for a term": o.says([o.mine], term=True),
            "no JSON": "{", "a list": "[]", "nested without end": "[" * 100_000}.items():
        assert o.hear(said) == [] and o.state() == "recorded" and o.box.untold() == [], what
    assert o.hear(good) == [o.mine] and o.state() == operations.FORMER_HOST, "and the true one does"
    more = o.recorded()
    assert o.hear(o.says([more], others={"a later build": "may say more"})) == [more], "and passes over what it does not know"
    told = o.box.get(o.mine)
    assert told["answer"] == {"operation": {}}, "and what that host had made of it is still known"
    assert o.hear(good) == [] and o.box.get(o.mine) == told, "said twice, it is one telling"


def test_only_what_that_host_had_recorded_and_somebody_had_asked_for_changes(outbox):
    """A loop's own requests stay as they are: finding one unrecorded, it would send it again by itself."""
    o = outbox
    assert {"goal.ack", "followup.sent"} < set(operations.NOBODY_ASKED) and not {"goal.progress", "dispute.open"} & set(operations.NOBODY_ASKED)
    unproved, by_another = o.recorded(host=None), o.recorded(host=succession.Term(3, ANOTHER[1]))
    loops = [o.recorded(kind=kind) for kind in operations.NOBODY_ASKED]
    from collab.client.review_sender import _known
    asked = o.recorded(kind="goal.revise")                     # a person's kind too, so it is told; to the loop it is recorded
    assert o.hear(o.says([asked])) == [asked] and _known(o.box, asked) == {"state": "recorded"}
    waiting = _op("s_x")
    o.box.enqueue(waiting)
    refused = _op("s_x")
    o.box.enqueue(refused)
    o.box.settle(refused["op_id"], "refused", {"code": "x"}, host=succession.Term(3, OLD[1]))
    assert o.hear(o.says([unproved, by_another, *loops, waiting["op_id"], refused["op_id"], o.mine])) == [o.mine]
    assert {o.state(one) for one in (unproved, by_another, *loops)} == {"recorded"}
    assert o.state(waiting["op_id"]) == "queued" and o.state(refused["op_id"]) == "refused"


def test_once_the_new_host_has_recorded_it_the_old_ones_telling_changes_nothing(outbox):
    o = outbox
    assert o.hear(o.says([o.mine])) == [o.mine] and o.box.again(o.mine) and not o.box.again(o.mine)
    o.box.settle(o.mine, "recorded", {}, host=succession.Term(4, ANOTHER[1]))
    assert o.hear(o.says([o.mine])) == [] and o.state() == "recorded" and o.box.untold() == []


def test_it_is_said_once_though_the_listener_was_started_anew_before_and_after(outbox, capsys):
    """What was heard and what was said are both in the file, so a listener that ends between the two owes it still, and one
    that ends after them does not say it again."""
    assert outbox.hear(outbox.says([outbox.mine])) == [outbox.mine]
    for lines in (1, 0, 0):                                    # each opens the file as a new process does
        cli._print_requests_not_run(outbox.profile, False)
        assert capsys.readouterr().out.count(outbox.mine) == 2 * lines, "its id, and once more in the command"


def test_one_line_says_all_that_wait_and_names_each_so_that_it_can_be_sent_again(outbox, capsys):
    """Each was a line of its own, and typed by the wake each is a turn of the agent's: thirty requests were thirty turns."""
    ids = [outbox.mine, *(outbox.recorded(kind="goal.revise") for _ in range(11))]
    assert outbox.hear(outbox.says(ids)) == ids
    first, second = outbox.box.untold()
    lines = [operations.describe_untold(row) for row in (first, second)]
    assert lines[0].startswith("Collab request: 10 of your requests") and lines[1].startswith("Collab request: 2 of your requests")
    assert [one for line in lines for one in ids if f"{one} (" in line] == ids and all("`collab again ID`" in line for line in lines)
    outbox.box.told(first["op_id"])
    assert [row["op_id"] for row in outbox.box.untold()] == [second["op_id"]], "and the ten are said"
    cli._print_requests_not_run(outbox.profile, True)
    assert len(capsys.readouterr().out.splitlines()) == 1 and outbox.box.untold() == []


def test_the_201st_request_is_in_a_second_telling_and_changes_too(outbox, tmp_path):
    import asyncio
    ids, put, starts, loop = [outbox.recorded() for _ in range(201)], [], [], asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    (tmp_path / "host").mkdir()
    (tmp_path / "host" / succession.FILE).write_text(json.dumps({"private": OLD[0], "public": OLD[1]}))

    async def ask_one(member, said, *, event):
        put.append(json.dumps(said))
        return True
    tell = tell_authors.install(SimpleNamespace(on_event=lambda name: starts.append), SimpleNamespace(ask=ask_one, waiting=lambda who: False),
                                SimpleNamespace(path=tmp_path / "host" / "hub.db", term=3), "s_x")
    try:
        asyncio.run_coroutine_threadsafe(starts[0](), loop).result(5)
        tell([{"id": one, "author_id": "p_ann"} for one in ids])
    finally:
        loop.call_soon_threadsafe(loop.stop)
    assert [len(outbox.hear(said)) for said in put] == [200, 1] and {outbox.state(one) for one in ids} == {operations.FORMER_HOST}


# --- 3: sent again by its person, it is done once --------------------------------------------------------

@pytest.fixture
def cal(live_server, tmp_path, monkeypatch):  # noqa: F811
    """A member of a real hub, whose `collab` commands are run in this process. `taken(op)`: that hub said that it had lost the
    session, as the listener takes it in."""
    store = live_server["store"]
    person = store.add_participant("cal", "cal-token", meta={"orchestration": 1})
    store.set_policy("shared", set_by="test")
    profile = SessionProfile(session_id="s_test", url=live_server["base"], name="cal", host_name="alice", token="cal-token",
                             home=str(tmp_path / "cal"), participant_id=person.id)
    profile.save(make_current=False)
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)
    monkeypatch.setattr(launch_cli, "_hub", lambda p: HubClient(p.url, p.token, session=p.session_id, state_dir=p.dir))

    def taken(op_id):
        said = {"session": "s_test", "term": int(store.term), "to": person.id, "ids": [op_id]}
        private, _ = succession.host_key(Path(store.path).parent)
        assert former_host.heard(profile, json.dumps({**said, "signature": succession.sign(private, "former-host", said)})) == [op_id]

    def run(*argv):
        args = cli.build_parser().parse_args(list(argv))
        return args.func(args)
    return SimpleNamespace(store=store, profile=profile, box=operations.Outbox(profile.dir), taken=taken, run=run, app=live_server["app"])


def _times(store, op_id):
    with store._lock:
        times = store._db.execute("SELECT COUNT(*) FROM operations WHERE op_id=?", (op_id,)).fetchone()[0]
    return times, store.max_seq()


def test_sent_again_it_is_done_once_where_the_session_has_it_and_recorded_where_it_has_not(cal, capsys):
    has = _op("s_test")
    assert operations.submit(cal.profile, has)["state"] == "recorded"
    before = _times(cal.store, has["op_id"])
    assert before[0] == 1
    cal.taken(has["op_id"])
    assert cal.run("again", has["op_id"]) == 0 and "nothing was done twice" in capsys.readouterr().out
    assert _times(cal.store, has["op_id"]) == before and cal.box.get(has["op_id"])["state"] == "recorded"
    # ONE THAT THE SESSION NEVER HAD: the same host's word for it, and no row there.
    lost, (_, key) = _op("s_test"), succession.host_key(Path(cal.store.path).parent)
    cal.box.enqueue(lost)
    cal.box.settle(lost["op_id"], "recorded", {}, host=succession.Term(int(cal.store.term), key))
    cal.taken(lost["op_id"])
    assert _times(cal.store, lost["op_id"])[0] == 0
    assert cal.run("again", lost["op_id"]) == 0 and "recorded by the session's host" in capsys.readouterr().out
    assert _times(cal.store, lost["op_id"])[0] == 1


def test_again_refuses_every_request_that_no_such_telling_named_and_says_why(cal, monkeypatch, tmp_path, capsys):
    """It must not be a way to send any old request twice. Nothing leaves this machine for one that it refuses."""
    made = {}
    for state in ("recorded", "queued", "refused", "expired", "withdrawn"):
        op = _op("s_test")
        cal.box.enqueue(op)
        if state != "queued":
            cal.box.settle(op["op_id"], state, {"code": "x"}, host=succession.Term(1, OLD[1]))
        made[state] = op["op_id"]
    done = _op("s_test")                                       # marked, and sent again already: the session had it
    assert operations.submit(cal.profile, done)["state"] == "recorded"
    cal.taken(done["op_id"])
    assert cal.run("again", done["op_id"]) == 0
    theirs = _op("s_test")                                     # marked, and in the outbox of somebody else on this machine
    other = operations.Outbox(tmp_path)
    other.enqueue(theirs)
    other.settle(theirs["op_id"], "recorded", {}, host=succession.Term(1, OLD[1]))
    assert other.of_a_former_host([theirs["op_id"]], 1, lambda key: True) == [theirs["op_id"]]
    capsys.readouterr()
    monkeypatch.setattr(launch_cli, "_hub", lambda p: pytest.fail("it was sent"))
    before = {one: cal.box.get(one) for one in (*made.values(), done["op_id"])}
    for one, why in ((made["recorded"], "it is recorded"), (made["queued"], "still waiting"), (made["refused"], "«refused»"),
                     (made["expired"], "«expired»"), (made["withdrawn"], "withdrawn"), (done["op_id"], "it is recorded"),
                     (theirs["op_id"], "no request by that id"), ("op_" + "0" * 32, "no request by that id"), ("", "no request by that id")):
        assert cal.run("again", one) == 1
        said = capsys.readouterr()
        assert why in " ".join((said.out + said.err).split()), (one, said)
    assert before == {one: cal.box.get(one) for one in before}


def test_one_that_the_session_had_too_long_ago_to_say_is_not_to_be_made_anew(cal, capsys):
    """The hub answers `replayed` for an hour past a request's time and 410 after that; the mark stands for a day. It said «not taken …
    a new request needs a new op_id», and then «make the request anew»: whoever did as told did it twice."""
    op = _op("s_test")
    assert operations.submit(cal.profile, op)["state"] == "recorded"
    cal.taken(op["op_id"])
    with cal.store._lock:
        cal.store._db.execute("UPDATE operations SET created_at=created_at-8000, expires_at=expires_at-8000 WHERE op_id=?", (op["op_id"],))
        cal.store._db.commit()
    before = cal.store.max_seq()
    for _ in range(2):
        assert cal.run("again", op["op_id"]) == 1
        said = capsys.readouterr()
        said = " ".join((said.out + said.err).split())
        assert "the session had it already" in said and "Do NOT make the request anew" in said and "not taken" not in said, said
    assert cal.store.max_seq() == before


@pytest.mark.parametrize("result, code", [("conflict", 1), ("dispute", 1), ("committed", 0)])
@pytest.mark.parametrize("replayed", [True, False])
def test_an_edit_that_was_kept_aside_is_not_said_to_have_gone_through(cal, monkeypatch, capsys, result, code, replayed):
    op = _op("s_test", "goal.revise", body={"goal_id": "g_1", "objective": "x"})
    cal.box.enqueue(op)
    cal.box.settle(op["op_id"], "recorded", {}, host=succession.Term(int(cal.store.term), succession.host_key(Path(cal.store.path).parent)[1]))
    cal.taken(op["op_id"])
    monkeypatch.setattr(launch_cli, "_send_from_outbox", lambda *a: {"state": "recorded", "replayed": replayed, "operation": {
        "result": result, "goal_id": "g_1", "proposal_id": "pr_1"}})
    assert cal.run("again", op["op_id"]) == code
    said = capsys.readouterr()
    assert ("not applied" in said.out + said.err) is bool(code)


def test_two_at_once_send_it_once(cal):
    op = _op("s_test")
    assert operations.submit(cal.profile, op)["state"] == "recorded"
    cal.taken(op["op_id"])
    won = []
    both = [threading.Thread(target=lambda: won.append(cal.box.again(op["op_id"]))) for _ in range(8)]
    [t.start() for t in both]
    [t.join(20) for t in both]
    assert sorted(won) == [False] * 7 + [True]


def test_the_same_private_request_typed_again_is_the_same_request_sent_again(cal):
    """Its record here said «already sent» to the same words for good, and the session had never had it."""
    first = intake.create(cal.profile, WORDS)
    op_id = intake.known(cal.profile)[first["id"]]["op_id"]
    cal.taken(op_id)
    with cal.store._lock:                                      # the session's file, which has none of it
        cal.store._db.execute("DELETE FROM operations")
        cal.store._db.execute("DELETE FROM intakes")
        cal.store._db.commit()
    second = intake.create(cal.profile, WORDS)
    assert second["id"] == first["id"] and _times(cal.store, op_id)[0] == 1 and cal.box.get(op_id)["state"] == "recorded"


def _long_ago(store, op_id):
    """The hub has had it for longer than it answers a retry."""
    with store._lock:
        store._db.execute("UPDATE operations SET created_at=created_at-8000, expires_at=expires_at-8000 WHERE op_id=?", (op_id,))
        store._db.commit()


def test_the_same_words_typed_again_long_after_make_no_second_request(cal):
    """The hub said 410 and it read as «refused»; the same words once more were then taken for new ones, and it had two requests."""
    first = intake.create(cal.profile, WORDS)
    op_id = intake.known(cal.profile)[first["id"]]["op_id"]
    cal.taken(op_id)
    _long_ago(cal.store, op_id)
    before = cal.store.max_seq()
    for _ in range(3):
        again = intake.create(cal.profile, WORDS)
        assert (again["id"], again["result"]) == (first["id"], "already_sent")
    with cal.store._lock:
        assert cal.store._db.execute("SELECT COUNT(*) FROM intakes").fetchone()[0] == 1
    assert cal.store.max_seq() == before


def test_one_that_the_listener_sent_again_long_after_is_not_said_to_have_not_run(cal):
    """`collab again` found no host, so the entry waited and the listener sent it: «was answered «expired» by the hub and was not run»."""
    op = _op("s_test")
    assert operations.submit(cal.profile, op)["state"] == "recorded"
    cal.taken(op["op_id"])
    _long_ago(cal.store, op["op_id"])
    here, cal.profile.url = cal.profile.url, "http://127.0.0.1:9"
    assert cal.run("again", op["op_id"]) == 1
    cal.profile.url = here
    assert cal.box.get(op["op_id"])["state"] == "queued"
    with HubClient(here, cal.profile.token, session="s_test", state_dir=cal.profile.dir) as hub:
        assert operations.send(cal.box, op["op_id"], hub, background=True)["state"] == "expired"
    [row] = cal.box.untold()
    line = operations.describe_untold(row)
    assert operations.HAD_IT in line and "not run" not in line and not line.endswith("– ")


def test_a_launch_asked_about_long_after_is_not_said_to_be_refused(cal, monkeypatch):
    op = _op("s_test")
    assert operations.submit(cal.profile, op)["state"] == "recorded"
    cal.taken(op["op_id"])
    _long_ago(cal.store, op["op_id"])
    monkeypatch.setattr(launch_cli, "_not_negotiated", lambda *a: "")
    state, line = launch_cli.request(cal.profile, op)
    assert state == "uncertain" and operations.HAD_IT in line


@pytest.mark.parametrize("kind, answer, had", [
    ("goal.set", {"status": 410, "code": "expired"}, True), ("launch.status", {"status": 410, "code": "expired"}, False),
    ("goal.set", {"status": 409, "code": "expired"}, False), ("goal.set", {"code": "expired_unsent"}, False), ("goal.set", {}, False)])
def test_what_is_read_as_the_session_having_had_it(kind, answer, had):
    assert operations.had_it(kind, answer) is had


# --- 4: the host ends whatever the telling does ------------------------------------------------------------

@pytest.mark.parametrize("fault", ["it raises", "it hangs"])
def test_the_host_ends_whatever_the_telling_does_and_the_list_is_written(watched, monkeypatch, fault):  # noqa: F811
    monkeypatch.setattr(held_here, "WITHIN", 1.0)
    hang, told = threading.Event(), []

    def telling(rows, since):
        told.append((watched.store.authority()["state"], listed(watched.machine) is not None, [r["author"] for r in rows]))
        if fault == "it hangs":
            hang.wait(30)
        raise RuntimeError("no")
    watch = next(t for t in threading.enumerate() if t.name == "handed-over")
    watch.tell_authors = telling
    try:
        assert watched.go(8) < 5
        assert told == [("relinquished", True, ["ann"])], "after the mark, and after the list"
    finally:
        hang.set()


@pytest.mark.parametrize("feeds", ["never take it", "take no more", "have no loop"])
def test_the_telling_has_an_end_of_its_own(tmp_path, monkeypatch, feeds):
    """Two seconds, inside the five that the list and the telling have together."""
    import asyncio
    monkeypatch.setattr(tell_authors, "WITHIN", 0.5)
    succession.host_key(tmp_path)
    starts, loop = [], asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()

    async def put(*a, **k):
        if feeds == "never take it":
            await asyncio.sleep(60)
        return True
    app = SimpleNamespace(on_event=lambda name: starts.append)
    tell = tell_authors.install(app, SimpleNamespace(ask=put, waiting=lambda who: True), SimpleNamespace(path=tmp_path / "hub.db", term=1), "s_x")
    try:
        if feeds != "have no loop":
            asyncio.run_coroutine_threadsafe(starts[0](), loop).result(5)
        began = time.monotonic()
        tell([{"id": "op_" + "a" * 32, "author_id": "p_ann"}])
        assert time.monotonic() - began < 2
    finally:
        loop.call_soon_threadsafe(loop.stop)


def test_a_member_whose_machine_reads_nothing_does_not_hold_the_host(cal):
    """A real socket: a feed that was opened and is never read from, with more waiting in it than the two machines' buffers take."""
    import asyncio
    import socket
    from urllib.parse import urlparse
    succession.host_key(Path(cal.store.path).parent)
    at, me, hub, loops = urlparse(cal.profile.url), cal.profile.participant_id, cal.app.state.hub, []
    real = hub.ask

    async def noting(*a, **k):
        loops.append(asyncio.get_running_loop())
        return await real(*a, **k)
    hub.ask = noting
    with socket.socket() as deaf:
        deaf.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        deaf.connect((at.hostname, at.port))
        deaf.sendall(b"GET /ext/collab/v1/events HTTP/1.1\r\nHost: x\r\n" + "".join(
            f"{k}: {v}\r\n" for k, v in request_headers("cal-token").items()).encode() + b"\r\n")
        until(lambda: me in hub.connected(), "the feed", 10)
        cal.app.state.tell_authors([{"id": "op_" + "a" * 32, "author_id": me}])       # which gives us the hub's loop
        for _ in range(200):
            asyncio.run_coroutine_threadsafe(real(me, {"what": "nothing", "fill": "x" * 100_000}), loops[0]).result(5)
        time.sleep(0.5)
        assert hub.waiting([me]), "it reads after all"
        began = time.monotonic()
        cal.app.state.tell_authors([{"id": "op_" + "b" * 32, "author_id": me}])
        took = time.monotonic() - began
    assert tell_authors.WITHIN - 0.2 < took < tell_authors.WITHIN + 0.6


def test_each_member_hears_of_its_own_requests_by_their_ids_and_of_nothing_else(tmp_path):
    import asyncio
    put, starts, loop = [], [], asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, daemon=True).start()
    _, public = succession.host_key(tmp_path)

    async def ask_one(member, said, *, event):
        put.append((member, event, said))
        return True
    tell = tell_authors.install(SimpleNamespace(on_event=lambda name: starts.append), SimpleNamespace(ask=ask_one, waiting=lambda who: False),
                                SimpleNamespace(path=tmp_path / "hub.db", term=3), "s_x")
    asyncio.run_coroutine_threadsafe(starts[0](), loop).result(5)
    many = [f"op_{n:032x}" for n in range(tell_authors.AT_A_TIME * tell_authors.PIECES + 5)]
    tell([{"id": one, "author_id": "p_ann", "author": "ann", "kind": "goal.set"} for one in many]
         + [{"id": "op_" + "b" * 32, "author_id": "p_bob", "author": "bob", "kind": "goal.set"}, {"id": "412", "author_id": "p_bob", "kind": "chat"},
            {"id": "T_1", "author_id": "p_cal", "kind": "task"}])
    loop.call_soon_threadsafe(loop.stop)
    assert {(m, e) for m, e, _ in put} == {("p_ann", "former-host"), ("p_bob", "former-host")}
    assert [one for m, _, s in put if m == "p_ann" for one in s["ids"]] == many[:-5] and len(put) == tell_authors.PIECES + 1
    for who, _, said in put:
        assert set(said) == {"session", "term", "to", "ids", "signature"} and said["to"] == who
        assert len(said["ids"]) <= former_host.MOST and len(json.dumps(said)) < 32 * 1024
        assert succession.signed_by(public, "former-host", {k: v for k, v in said.items() if k != "signature"}, said["signature"])


# --- 5: an older member, an older outbox ---------------------------------------------------------------------

def test_a_listener_of_the_last_release_passes_over_it_and_goes_on_hearing_the_room(cal, tmp_path, released, monkeypatch):  # noqa: F811
    old = Older(released("v2.4.4"), tmp_path / "older")
    try:
        old(f"SessionProfile(session_id='s_test', url={cal.profile.url!r}, name='cal', host_name='alice', token='cal-token', "
            f"participant_id={cal.profile.participant_id!r}, home=str(Path('state').resolve())).save()")
        old("L = Listener(SessionProfile.load('s_test'))")
        assert old("until(lambda: L.daemon.state == 'live')")
        said, _ = [], succession.host_key(Path(cal.store.path).parent)      # made when a member first asks for it, as this one does not
        monkeypatch.setattr(tell_authors.logger, "warning", lambda text, *a: said.append(text % a))
        cal.app.state.tell_authors([{"id": "op_" + "a" * 32, "author_id": cal.profile.participant_id}])
        assert len(said) == 1 and "1 of them heard so on their feed" in said[0], said
        httpx.post(cal.profile.url + "/ext/collab/v1/messages", json={"text": "still there?"},
                   headers=request_headers("cal-token")).raise_for_status()
        assert old("until(lambda: 'still there?' in L.heard())") and old("L.error") == "" and old("L.states[-1]") == "live"
    finally:
        old.close()


def test_an_outbox_from_before_is_read_and_its_entries_stay_as_they_are(tmp_path):
    """Nobody noted which host had recorded them, so no host's word changes them."""
    op = _op("s_x")
    with sqlite3.connect(tmp_path / "operations.db") as db:
        db.execute("CREATE TABLE ops (op_id TEXT PRIMARY KEY, op TEXT NOT NULL, size INTEGER NOT NULL, state TEXT NOT NULL, queued_at REAL"
                   " NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0, lease_until REAL NOT NULL DEFAULT 0,"
                   " deferred_until REAL NOT NULL DEFAULT 0, answer TEXT NOT NULL DEFAULT '{}', finished_at REAL NOT NULL DEFAULT 0,"
                   " background INTEGER NOT NULL DEFAULT 0, told INTEGER NOT NULL DEFAULT 0)")
        db.execute("INSERT INTO ops (op_id, op, size, state, queued_at, finished_at) VALUES (?,?,1,'recorded',?,?)",
                   (op["op_id"], json.dumps(op), time.time(), time.time()))
    db.close()
    assert operations.Outbox(tmp_path).figures()[operations.FORMER_HOST] == []
    said = {"session": "s_x", "term": 3, "to": "p_ann", "ids": [op["op_id"]]}
    profile = SimpleNamespace(session_id="s_x", participant_id="p_ann", dir=tmp_path)
    assert former_host.heard(profile, json.dumps({**said, "signature": succession.sign(OLD[0], "former-host", said)})) == []
    assert operations.Outbox(tmp_path).get(op["op_id"])["state"] == "recorded"


def test_an_older_collab_writes_into_an_outbox_that_has_more_columns(outbox):
    """Two builds at once on one machine: an older listener and a newer command. Its statements, as it has them: they name
    their columns, and what it settles has no host."""
    theirs = _op("s_x")
    with sqlite3.connect(outbox.box.path) as db:
        db.execute("INSERT INTO ops (op_id, op, size, state, queued_at) VALUES (?,?,?,?,?)", (theirs["op_id"], json.dumps(theirs), 1, "queued", time.time()))
        db.execute("UPDATE ops SET state=?, answer=?, finished_at=?, lease_until=0, background=? WHERE op_id=? AND state='queued'",
                   ("recorded", "{}", time.time(), 1, theirs["op_id"]))
    db.close()
    assert outbox.hear(outbox.says([theirs["op_id"], outbox.mine])) == [outbox.mine] and outbox.state(theirs["op_id"]) == "recorded"
