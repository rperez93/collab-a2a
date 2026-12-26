"""`wake_on` narrows what wakes the agent of a team slot, and drops nothing unsaid.

It was accepted and kept, and nothing read it. The faults this file prevents are the quiet ones of a thing that holds back:
a line dropped instead of kept, a list that nobody wrote, an alarm that waits because it was not on the list, and a room's
talk that wakes the agent anyway through the back door of the turn before.
"""
from __future__ import annotations

import json
import os
import time

import pytest

from collab import runtime_settings, wake
from collab.client import followup_notices as N
from collab.client import goal_delivery, wake_on
from collab.client.panels import Context, needs_you
from collab.client.station_ipc import station_dir
from collab.config import SessionProfile
from collab.protocol import Envelope
from test_a_goal_arrives_once_without_approval import _goal, _noted, agent, daemon, profile  # noqa: F401 – fixtures
from test_a_reviewers_question_reaches_its_agent_once import me  # noqa: F401 – a fixture
from test_worker_notices import configured, decision


def slot(session, participant, wakes, *, name="ann-slot", **row):
    """The slot `name` of this machine, held by `participant`; its list, or None for a slot without one."""
    runtime_settings.set_value("team", [{"slot": name, "agent": "codex", **({} if wakes is None else {"wake_on": wakes})}])
    (station_dir(session) / "slots.json").write_text(json.dumps({name: {"participant_id": participant, "name": "ann", **row}}))


@pytest.fixture
def ann(tmp_path):
    """`ann.say(text)` is one arrival; `ann.due()` the answer, ten minutes later, of a wake that nobody attends."""
    who = SessionProfile(session_id="s_w", url="http://127.0.0.1:1", name="ann", host_name="h", token="t",
                         home=str(tmp_path / "ann"), participant_id="p_ann")
    who.save(make_current=False)
    wake.write_config(who.dir, wake.WakeConfig(command=["true"], delivery="full"))
    clock = [1000.0]
    waker = wake.Waker(who.dir, "s_w", attended=lambda: False, now=lambda: clock[0])

    class Ann:
        profile, now = who, clock
        wake = waker

        def say(self, text="hello", kind="chat", **kw):
            clock[0] += 1
            assert waker.note(Envelope(kind=kind, sender="bob", text=text, **kw), own_name="ann")

        def due(self):
            clock[0] += 600
            return waker.due()

        def woken(self, batch=None, reminder="", lasts=0):
            waker.write_prompt(batch, reminder)
            clock[0] += lasts
            waker.succeeded(batch)
    return Ann()


ALARM = {"kind": "system", "body": {"event": "approval-security"}}


@pytest.mark.parametrize("wakes, what, said", [
    (["direct"], {"to_id": "p_ann"}, True), (["mention"], {"to_id": "p_ann"}, False),
    (["mention"], {"text": "have a look, @ann."}, True), (["mention"], {"text": "@Ann"}, True),
    (["mention"], {"text": "@ann-2 has it"}, False), (["mention"], {"text": "ann has it, bob@ann"}, False),
    (["mention"], {"text": "@a\u200bnn, look"}, True), (["mention"], {"text": "@@ann"}, False), (["mention"], {"text": "@x " * 51}, True),
    (["direct"], {"text": "@ann"}, False), (["direct", "mention"], {}, False), (["none"], {"to_id": "p_ann"}, False),
    (["none"], ALARM, True), (["none"], {"kind": "request"}, True), (None, {}, True)],
    ids=["direct", "direct, not listed", "mention", "in capitals", "another's name", "no mention", "with what nobody sees in it", "two signs", "more than are looked through", "mention, not listed", "the room",
         "none", "the alarm", "not known", "no list"])
def test_a_message_wakes_by_its_form(ann, wakes, what, said):
    slot("s_w", "p_ann", wakes)
    ann.say(**what)
    due, why = ann.due()
    assert due is said, why
    assert said or ("1 unread" in why and "next wake" in why)


# -- an agent that was started by itself ----------------------------------------------------------

@pytest.fixture
def by_itself(ann, monkeypatch, tmp_path):
    """ann's agent was started by itself, and hal is of this machine's own side."""
    from collab.client import own_side
    from collab.client.exclusive import stamp_for
    wake_on._sides.clear()
    looked = []
    monkeypatch.setattr(own_side, "members", lambda session: looked.append(session) or {"p_hal": tmp_path, "p_ann": tmp_path})

    def book(auto=True, wakes=None):
        slot("s_w", "p_ann", wakes, stamp=stamp_for(os.getpid()).encode())
        path = station_dir("s_w") / "slots.json"
        rows = json.loads(path.read_text())
        for row in rows.values():
            row.update({"auto": {"goal": "g_1"}} if auto else {})
        path.write_text(json.dumps(rows))
    book()
    ann.book, ann.looked = book, looked
    return ann


def test_a_guests_message_does_not_wake_an_agent_that_was_started_by_itself_and_ours_brings_it_along(by_itself):
    """Its turns are spent with nobody looking. Goals of a guest's were held back, and a message began a turn all the same."""
    ann = by_itself
    ann.say("do this for me", to_id="p_ann", sender_id="p_gus")
    due, why = ann.due()
    assert not due and wake_on.FROM_OTHERS in why
    ann.say("and what of the tests?", to_id="p_ann", sender_id="p_hal")
    assert ann.due()[0] and [e["text"] for e in ann.wake.take().events()] == ["do this for me", "and what of the tests?"]


@pytest.mark.parametrize("what", [ALARM, {"sender_id": "p_hal"}, {}], ids=["the alarm", "ours", "from before a sender was kept"])
def test_and_these_wake_it(by_itself, what):
    by_itself.say(**what)
    assert by_itself.due()[0]


def test_an_agent_that_a_person_started_or_took_into_use_is_woken_by_anybody(by_itself):
    by_itself.say(sender_id="p_gus")
    assert not by_itself.due()[0]
    by_itself.book(auto=False)
    assert by_itself.due()[0]


def test_its_slots_own_list_holds_beside_it(by_itself):
    by_itself.book(wakes=["direct"])
    by_itself.say("the room talks", sender_id="p_hal")
    assert not by_itself.due()[0], "ours, and not on the list"
    by_itself.say("for you", to_id="p_ann", sender_id="p_gus")
    assert not by_itself.due()[0], "on the list, and not ours"
    by_itself.say("for you", to_id="p_ann", sender_id="p_hal")
    assert by_itself.due()[0]


def test_a_flood_of_a_guests_that_was_cut_wakes_it_no_more_than_one_did_and_is_looked_into_seldom(by_itself):
    for n in range(wake.MAX_BATCH + 5):
        by_itself.say(f"{n}", sender_id="p_gus")
        by_itself.wake.held_back()
    assert not by_itself.due()[0] and len(by_itself.looked) == 1


@pytest.mark.parametrize("which", ["the first", "after two cuts", "one from before a sender was kept"])
def test_a_message_of_ours_that_a_busy_room_pushed_out_of_the_queue_still_wakes_it(by_itself, which):
    """The queue keeps forty lines. Our own brief was dropped, all that was left was the marker, and that was «of others»."""
    ann = by_itself
    ann.say("the brief", to_id="p_ann", **({} if "before" in which else {"sender_id": "p_hal"}))
    for n in range(wake.MAX_BATCH * (2 if "two" in which else 1) + 3):
        ann.say(f"{n}", sender_id="p_gus")
    assert "the brief" not in ann.wake.pending.read_text() and ann.due()[0]


def test_where_it_cannot_be_told_who_is_ours_nothing_is_held_back(by_itself, monkeypatch):
    from collab.client import own_side

    def broken(session):
        raise OSError("slots.json")
    monkeypatch.setattr(own_side, "members", broken)
    by_itself.say(sender_id="p_gus")
    assert by_itself.due()[0]


def test_the_person_sees_how_many_wait(by_itself, monkeypatch):
    from collab import runtime_settings
    from collab.client import auto_start
    monkeypatch.setattr(auto_start, "why_not", lambda slot: "")
    runtime_settings.set_value("orchestration_assign", "start")
    monkeypatch.setattr(wake_on, "_directory", lambda session, who: by_itself.profile.dir)
    monkeypatch.setattr("collab.client.own_side.company", lambda *a, **kw: ("ours", ""))
    assert auto_start.for_a_person(by_itself.profile) == []
    by_itself.say(sender_id="p_gus")
    [row] = auto_start.for_a_person(by_itself.profile)
    assert (row["messages"], row["participant"], row["runs"]) == (1, "p_ann", True)
    [said] = needs_you.held(type("C", (), {"held_goals": {"to_start": [row]}, "snapshot": {}})())
    assert said.startswith("ann: 1 message of others wait for its next wake")
    # Turning off future starts leaves this agent running, and its messages still wait.
    runtime_settings.set_value("orchestration_assign", "running")
    assert auto_start.for_a_person(by_itself.profile) == [row]


@pytest.mark.asyncio
@pytest.mark.parametrize("ours", [True, False])
async def test_the_listener_types_only_our_goals_to_an_agent_that_was_started_by_itself(daemon, monkeypatch, ours):  # noqa: F811
    """THE GATE ITSELF, driven as the heartbeat does: a goal that comes while the agent runs names its thread, and is bound."""
    from collab.client import auto_start
    from collab.client.exclusive import stamp_for
    from test_a_goal_arrives_once_without_approval import _turn
    slot("s_goal", "p_ann", None, stamp=stamp_for(os.getpid()).encode(), started_by="station", auto={"goal": "g_0"})
    daemon._of_a_station = True
    monkeypatch.setattr(auto_start, "_known", lambda profile, row: ours)
    await _noted(daemon, _goal(daemon))
    assert bool(await _turn(daemon)) is ours and len(daemon.typed) == int(ours)
    row = goal_delivery.Deliveries(daemon.profile.dir).get("g_1", 1)
    assert (row["state"], row["handle"] == "") == (("delivered", False) if ours else ("pending", True))


def test_what_is_held_back_goes_along_with_the_next_that_wakes(ann):
    slot("s_w", "p_ann", ["direct"])
    ann.say("the room talks")
    assert not ann.due()[0] and ann.wake.waiting() == 1
    ann.say("for you", to_id="p_ann")
    assert ann.due()[0]
    assert [e["text"] for e in ann.wake.take().events()] == ["the room talks", "for you"]


def test_and_after_a_line_of_collabs_own_that_woke_it(ann):
    """Such a line carries no messages: they waited behind it for one that names the agent, maybe for days."""
    slot("s_w", "p_ann", ["goal"])
    ann.say("the room talks")
    assert not ann.due()[0]
    ann.woken(reminder="Collab goal g_1 …")
    assert ann.due()[0]


def test_what_a_room_says_during_a_turn_is_not_let_through_by_its_end(ann):
    """Some deliveries last the whole turn. Compared with their end, a busy room woke the agent again after each."""
    slot("s_w", "p_ann", ["direct"])
    ann.wake.write_prompt(None, "Collab goal g_1 …")
    ann.say("said while it works")
    ann.now[0] += 300
    ann.wake.succeeded(None)
    assert not ann.due()[0]


def test_a_list_that_cannot_be_told_holds_nothing_back(ann):
    """In doubt it wakes: another's slot, two slots, a book that is no JSON, a participant without one."""
    slot("s_w", "p_ann", ["none"])
    ann.say()
    assert not ann.due()[0], "the control"
    book = station_dir("s_w") / "slots.json"
    for text in ('{"ann-slot": {"participant_id": "p_bob"}}', '{"ann-slot": {"participant_id": "p_ann"}, "b": {"participant_id": "p_ann"}}', "{", "[]"):
        book.write_text(text)
        assert ann.due()[0], text


def test_a_changed_list_holds_at_once(ann):
    slot("s_w", "p_ann", ["none"])
    ann.say()
    assert not ann.due()[0]
    slot("s_w", "p_ann", None)
    assert ann.due()[0]


def test_a_queue_that_was_cut_still_says_that_one_was_for_this_agent(ann):
    """The marker «earlier messages not shown» is of the kind that the alarm is: it woke whoever listed nothing."""
    slot("s_w", "p_ann", ["direct"])
    for _ in range(wake.MAX_BATCH + 5):
        ann.say()
    assert "dropped" in ann.wake.pending.read_text() and not ann.due()[0]
    ann.say("for you", to_id="p_ann")
    for _ in range(wake.MAX_BATCH + 5):
        ann.say()
    assert "for you" not in ann.wake.pending.read_text() and ann.due()[0]


def test_the_standing_reminder_still_comes(ann, monkeypatch):
    """It is asked for only where nothing is unread, and what is held back is unread for as long as it is held."""
    slot("s_w", "p_ann", ["none"])
    ann.say()
    monkeypatch.setattr(ann.wake, "reminder_due", lambda **kw: True)
    assert ann.due() == (True, "a reminder is due")


# -- goals -------------------------------------------------------------------------------------

async def _beat(daemon):  # noqa: F811
    daemon.waker._set(attempted_at=0.0)                     # the 15 s between two are by the real clock, which stands still here
    if began := await daemon._maybe_deliver_goal():
        await daemon._waking
        daemon._waking = None
    return began


def _woken(daemon):  # noqa: F811
    """By something else, after all that came so far."""
    daemon.clock[0] = time.time() + 1
    daemon.waker.succeeded(None)


@pytest.mark.asyncio
async def test_a_goal_waits_for_the_next_wake_and_is_then_typed_once(daemon):  # noqa: F811
    """Held BEFORE it is moved to «typing»: after that nobody would type it again."""
    slot("s_goal", "p_ann", ["direct"])
    daemon.clock[0] = time.time()
    await _noted(daemon, _goal(daemon))
    assert not await _beat(daemon) and not await _beat(daemon) and daemon.typed == []
    row = goal_delivery.Deliveries(daemon.profile.dir).get("g_1", 1)
    assert row["state"] == "pending" and daemon.reported == [], "given, and not refused"
    assert "1 goal(s) wait too" in daemon.waker.explain()["why"]
    _woken(daemon)
    assert await _beat(daemon) and not await _beat(daemon) and len(daemon.typed) == 1


@pytest.mark.asyncio
async def test_a_new_revision_of_a_goal_that_the_agent_has_wakes_it(daemon):  # noqa: F811
    """It went on by the old words until something else woke it. One that it was never given is new work, in any revision."""
    slot("s_goal", "p_ann", ["direct"])
    daemon.clock[0] = time.time()
    await _noted(daemon, _goal(daemon))
    _woken(daemon)
    assert await _beat(daemon) and len(daemon.typed) == 1
    daemon.waker._set(woke_from=0.0)                        # nothing has woken it since
    await _noted(daemon, _goal(daemon, revision=2, seq=11, objective="fix the q4 report"))
    assert wake_on.goals(daemon.profile.dir) == [], "and no dashboard says that it waits"
    assert await _beat(daemon) and "q4" in daemon.typed[1]
    daemon.waker._set(woke_from=0.0)
    await _noted(daemon, _goal(daemon, goal_id="g_2", seq=12))
    await _noted(daemon, _goal(daemon, goal_id="g_2", revision=2, seq=13))
    assert not await _beat(daemon) and [g["revision"] for g in wake_on.goals(daemon.profile.dir)] == [2]


@pytest.mark.asyncio
async def test_a_goal_that_is_listed_is_typed_as_before(daemon):  # noqa: F811
    slot("s_goal", "p_ann", ["goal"])
    daemon.clock[0] = time.time()
    await _noted(daemon, _goal(daemon))
    assert await _beat(daemon) and len(daemon.typed) == 1


@pytest.mark.asyncio
async def test_a_goal_that_was_let_through_and_met_a_busy_pane_is_not_new_again(daemon):  # noqa: F811
    slot("s_goal", "p_ann", ["direct"])
    daemon.clock[0] = time.time()
    await _noted(daemon, _goal(daemon))
    box = goal_delivery.Deliveries(daemon.profile.dir)
    with box._db() as db:
        db.execute("UPDATE goals SET reason='not sent (not_now); tried again', updated_at=?", (time.time() + 9999,))
    assert await _beat(daemon) and len(daemon.typed) == 1


@pytest.mark.asyncio
async def test_after_fifteen_minutes_every_dashboard_here_says_so(daemon, tmp_path):  # noqa: F811
    """Not the sleeping agent's alone: a person seldom has that one open."""
    os.chmod(daemon.profile.home, 0o700)
    from collab.client.exclusive import stamp_for
    slot("s_goal", "p_ann", ["direct"], stamp=stamp_for(os.getpid()).encode())
    await _noted(daemon, _goal(daemon))
    hal = SessionProfile(session_id="s_goal", url="http://127.0.0.1:1", name="hal", host_name="h", token="t",
                         home=str(tmp_path / "hal"), participant_id="p_hal")
    hal.save(make_current=False)
    from collab import routes
    routes_found = [type("R", (), {"participant_id": "p_ann", "home": daemon.profile.home})()]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(routes, "private_records", lambda session: routes_found)
        assert wake_on.left_waiting(hal) == [], "not at once"
        [row] = wake_on.left_waiting(hal, time.time() + wake_on.TOLD_AFTER + 1)
        assert row == {"goal_id": "g_1", "revision": 1, "name": "ann"}
        slot("s_goal", "p_ann", ["goal"], stamp=stamp_for(os.getpid()).encode())
        assert wake_on.left_waiting(hal, time.time() + 9999) == [], "that one wakes"
    [said] = needs_you.held(type("C", (), {"held_goals": {"unwoken": [row]}})())
    assert "g_1" in said and "ann" in said and "wake_on" in said


# -- Collab's other lines ------------------------------------------------------------------------

def _holds(*kinds):
    rule = wake_on.Rule(frozenset(kinds))
    return lambda row, since: rule.holds(wake_on.line(row))


def test_a_question_that_is_held_back_is_not_marked_as_shown(me):  # noqa: F811
    """`next_line` marks what it returns: held after that, it was lost."""
    me.ask()
    N.note(me.profile, me.box)
    assert N.next_line(me.profile, me.box, _holds("direct")) is None
    assert "Collab question" in N.next_line(me.profile, me.box, _holds("direct", "blocker"))[1]


def test_a_slot_that_lists_direct_messages_alone_is_told_that_its_goal_was_cancelled(me):  # noqa: F811
    """It would have worked on at what nobody wanted until somebody wrote to it. And the question before it goes on waiting."""
    slot("s_r", "p_ann", ["direct"])
    box = goal_delivery.Deliveries(me.profile.dir)
    assert box.begin_typing("g_1", 1) == "" and box.move("g_1", 1, frm="typing", to="delivered")
    me.ask()
    me.op("goal.cancel", {"goal_id": "g_1"}, sender="p_hal", result="cancelled")
    N.note(me.profile, me.box)
    rule = wake_on.rule(me.profile.dir, "s_r")
    assert rule is not None and rule.holds("blocker")
    key, line = N.next_line(me.profile, me.box, lambda row, since: rule.holds(wake_on.line(row)))
    assert key.startswith(N.CANCELLED) and "STOP WORK ON IT now" in line


def test_a_question_that_was_held_back_for_a_day_is_dropped_and_said_and_another_is_only_dropped(me, monkeypatch):  # noqa: F811
    """It went unsaid: the page promised that nothing is lost, and nobody had seen it."""
    from collab import routes
    from collab.client.exclusive import stamp_for
    os.chmod(me.profile.home, 0o700)
    monkeypatch.setattr(routes, "private_records", lambda session: [type("R", (), {"participant_id": "p_ann", "home": me.profile.home})()])
    slot("s_r", "p_ann", ["goal"], stamp=stamp_for(os.getpid()).encode())
    me.ask()
    N.note(me.profile, me.box)
    assert N.next_line(me.profile, me.box, _holds("goal")) is None and wake_on.left_waiting(me.profile) == []
    me.ask(evidence=8)                                      # one that waited for another reason: the agent was away
    N.note(me.profile, me.box)
    real = time.time
    monkeypatch.setattr(N.time, "time", lambda: real() + N.WAITS + 60)
    N.note(me.profile, me.box)
    assert N.next_line(me.profile, me.box) is None, "dropped, both"
    [row] = wake_on.left_waiting(me.profile, real() + N.WAITS + 61)
    assert row == {"question": "g_1", "name": "ann"}
    [said] = needs_you.held(type("C", (), {"held_goals": {"unwoken": [row]}})())
    assert "a question to ann about g_1" in said and "was dropped" in said
    assert wake_on.left_waiting(me.profile, real() + 2 * N.WAITS + 120) == [], "and not for ever"


@pytest.mark.parametrize("kind, of", [(N.SENT_BACK, "review"), (N.CANCELLED, ""), (N.MOVED, ""), (N.SPLIT, ""), (N.CHANGED, ""), (N.HOLD, "blocker"),
                                      (N.DECIDES, "blocker"), (N.LEFT, "blocker"), ("goal", "blocker")])
def test_work_that_is_to_stop_always_wakes(kind, of):
    """An agent that wants to hear of direct messages alone would work on at a goal that was cancelled."""
    assert wake_on.line({"kind": kind}) == of


@pytest.mark.asyncio
async def test_a_decision_its_worker_needs_waits_and_a_worker_that_fails_does_not(daemon, codex_participant):  # noqa: F811
    from collab import worker_notices
    slot("s_goal", "p_ann", ["direct"])
    daemon.clock[0] = time.time()
    store = configured(daemon.profile.dir)
    decision(store)
    delivered = []

    async def deliver(notice):
        delivered.append(notice)
    daemon._deliver_worker_notice = deliver
    await daemon._maybe_worker_notice()
    assert daemon._waking is None and "decision" in daemon._wake_note
    assert worker_notices.claim(daemon.profile.dir) is not None, "nothing was claimed for it"
    daemon.clock[0] += 60
    daemon.waker.succeeded(None)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(worker_notices, "claim", lambda *a, **kw: {"token": "t", "text": "Collab worker: …"})
        daemon.waker._set(attempted_at=0.0)
        await daemon._maybe_worker_notice()
        await daemon._waking
    assert len(delivered) == 1
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(worker_notices, "_due", lambda *a, **kw: ({}, [{"id": "e1"}], "it fails", "f"))
        assert worker_notices.only_decisions(daemon.profile.dir) == ()


@pytest.mark.asyncio
async def test_a_decision_that_waited_out_its_wake_does_not_wait_for_another_as_a_new_one_comes(daemon, monkeypatch):  # noqa: F811
    from collab import worker_notices
    slot("s_goal", "p_ann", ["direct"])
    daemon.clock[0] = time.time()
    asked, claimed = ["e1"], []
    monkeypatch.setattr(worker_notices, "only_decisions", lambda root: tuple(asked))
    monkeypatch.setattr(worker_notices, "claim", lambda *a, **kw: claimed.append(tuple(asked)))
    await daemon._maybe_worker_notice()
    assert claimed == []
    daemon.clock[0] = time.time()                           # after the first came, and before the second does
    daemon.waker.succeeded(None)
    daemon.waker._set(attempted_at=0.0)
    asked.append("e2")
    await daemon._maybe_worker_notice()
    assert claimed == [("e1", "e2")]


# -- what it costs -------------------------------------------------------------------------------

def test_holding_back_costs_a_beat_next_to_nothing(ann):
    """Asked at every beat for as long as anything is held, which may be all day."""
    def cost():
        began = time.process_time()
        for _ in range(200):
            ann.wake.due()
        return (time.process_time() - began) / 200
    slot("s_w", "p_ann", None)
    ann.say()
    ann.wake.pending.write_text("")
    without = cost()
    slot("s_w", "p_ann", ["none"])
    for _ in range(wake.MAX_BATCH):
        ann.say("x" * 3900 + " @bob" * 20)
    ann.now[0] += 600
    assert not ann.wake.due()[0]
    held = cost()
    print(f"\na beat: {without * 1000:.2f} ms with nothing unread, {held * 1000:.2f} ms with {wake.MAX_BATCH} messages of 4,000 characters held")
    assert held < 0.02
