"""S2.10 client half: an operation is on disk before it is sent, and is sent
again — the same op_id — until the hub gives a definitive answer.

Before the outbox an op with no answer was in nobody's hands: the person was
told to repeat the command with `--request <id>`, and if they did not, nothing
ever asked again.
"""
from __future__ import annotations

import json
import os
import time

import pytest

from collab.client import operations
from collab.client.hub_client import HubError, OpDeferred, OpRefused


def op(n: int = 1, pad: int = 0) -> dict:
    return {"op_id": f"op_{n:032x}", "kind": "launch.request", "session": "s_test", "v": 1,
            "body": {"slot": "builder", **({"brief": "x" * pad} if pad else {})}}


class Hub:
    """Answers from a script: a value to return or an exception to raise."""

    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []

    def submit_op(self, sent):
        self.sent.append(sent["op_id"])
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


RECORDED = {"operation": {"op_id": "x", "seq": 41}, "replayed": False}


def test_an_op_is_on_disk_before_it_is_sent_and_recorded_when_the_hub_answers(tmp_path):
    box = operations.Outbox(tmp_path)
    box.enqueue(op())
    assert box.get(op()["op_id"])["state"] == "queued"
    assert operations.send(box, op()["op_id"], Hub(RECORDED))["state"] == "recorded"
    row = box.get(op()["op_id"])
    assert row["state"] == "recorded" and row["answer"]["operation"]["seq"] == 41
    assert box.due() == []


def test_no_answer_keeps_it_and_backs_off(tmp_path):
    box = operations.Outbox(tmp_path)
    box.enqueue(op())
    hub = Hub(HubError("down"), HubError("down"), {"operation": {"seq": 7}, "replayed": True})
    assert operations.send(box, op()["op_id"], hub)["state"] == "queued"
    row = box.get(op()["op_id"])
    assert row["attempts"] == 1 and row["next_at"] - time.time() == pytest.approx(1.0, abs=0.5)
    operations.send(box, op()["op_id"], hub)
    assert box.get(op()["op_id"])["next_at"] - time.time() == pytest.approx(2.0, abs=0.5)
    assert [operations.backoff(n) for n in (1, 2, 3, 6, 7, 30)] == [1, 2, 4, 32, 60, 60]
    # The resend the hub had recorded all along: `replayed`, the same op_id.
    assert operations.send(box, op()["op_id"], hub)["state"] == "recorded"
    assert hub.sent == [op()["op_id"]] * 3


@pytest.mark.parametrize("refusal, state", [
    (OpRefused(409, "op_id_reused", "different content"), "refused"),
    (OpRefused(403, "denied", "not in this mode"), "refused"),
    (OpRefused(409, "version_not_negotiated"), "refused"),
    (OpRefused(410, "expired", "past its retry window"), "expired"),
])
def test_a_definitive_refusal_ends_it_and_it_is_never_sent_again(tmp_path, refusal, state):
    box = operations.Outbox(tmp_path)
    box.enqueue(op())
    assert operations.send(box, op()["op_id"], Hub(refusal))["state"] == state
    assert box.get(op()["op_id"])["state"] == state
    assert box.due(now=time.time() + 3600) == []
    again = operations.send(box, op()["op_id"], Hub())          # no answer scripted: not sent
    assert again["state"] == state


def test_a_deferral_waits_as_told_and_is_reported_as_backpressure(tmp_path):
    box = operations.Outbox(tmp_path)
    box.enqueue(op())
    assert operations.send(box, op()["op_id"], Hub(OpDeferred(90)))["reason"] == "deferred"
    figures = box.figures()
    assert figures["queued"] == 1 and figures["deferred_until"] > time.time() + 80
    assert box.due() == [] and box.due(now=time.time() + 91) == [op()["op_id"]]


def test_the_same_id_again_is_the_same_request(tmp_path):
    box = operations.Outbox(tmp_path)
    first = box.enqueue(op())
    assert box.enqueue(op()) == first


def test_one_sender_at_a_time_the_other_is_told_it_is_held(tmp_path):
    """The command's inline attempt and the daemon's resend do not overlap;
    if they ever did, the hub's `replayed` would make it harmless."""
    box = operations.Outbox(tmp_path)
    box.enqueue(op())
    assert box.claim(op()["op_id"]) is not None
    assert operations.send(box, op()["op_id"], Hub())["state"] == "held"
    assert box.due() == []
    assert box.due(now=time.time() + operations.LEASE + 1) == [op()["op_id"]]


def test_finished_rows_are_kept_a_day_then_pruned(tmp_path):
    box = operations.Outbox(tmp_path)
    box.enqueue(op(), now=1000.0)
    box.settle(op()["op_id"], "recorded", RECORDED, now=1000.0)
    box.due(now=1000.0 + operations.KEEP_FINISHED - 1)
    assert box.get(op()["op_id"]) is not None
    box.due(now=1000.0 + operations.KEEP_FINISHED + 1)
    assert box.get(op()["op_id"]) is None


def test_a_full_outbox_says_what_waits_and_for_how_long_and_drops_nothing(tmp_path):
    box = operations.Outbox(tmp_path)
    start = time.time() - 600
    for n in range(operations.MAX_QUEUED):
        box.enqueue(op(n), now=start)
    with pytest.raises(operations.Backpressure) as full:
        box.enqueue(op(10_000))
    said = str(full.value)
    assert f"{operations.MAX_QUEUED} request(s)" in said and "10 min" in said
    assert "Nothing was dropped" in said and full.value.queued == operations.MAX_QUEUED
    assert box.figures()["full"] and box.get(op(10_000)["op_id"]) is None


def test_the_outbox_at_its_byte_bound_stays_small_on_disk(tmp_path):
    """RESOURCE: the largest ops the schema allows, until the byte bound
    refuses one. Measured at load 11: 63–65 ops of 16 KiB, the file 1.04 MiB;
    one enqueue 11–19 ms (a transaction with its fsync), so filling took 1–4 s."""
    box = operations.Outbox(tmp_path)
    began = time.perf_counter()
    n = 0
    with pytest.raises(operations.Backpressure):
        while True:
            box.enqueue(op(n, pad=16_000))
            n += 1
    took = time.perf_counter() - began
    size = os.path.getsize(box.path)
    assert 250 <= n <= 262
    assert size < 5 * 1024 * 1024, f"{size} bytes at the bound"
    assert took < 60.0, f"{took:.2f} s to fill"


# -- `collab status` shows the same figures, read-only -----------------------------------

@pytest.fixture
def status_profile(tmp_path, monkeypatch):
    import json as _json
    import types
    from collab import cli
    from collab.config import SessionProfile
    home = tmp_path / "collab"
    (home / "sessions" / "s").mkdir(parents=True)
    profile = SessionProfile(session_id="s", url="http://h/", name="me", host_name="host",
                             token="t", home=str(home), participant_id="p_me")
    profile.save()
    monkeypatch.setattr(cli.SessionProfile, "current", classmethod(lambda c: profile))
    monkeypatch.setattr(cli, "is_running", lambda p: None)
    (profile.dir / "status.json").write_text(_json.dumps(
        {"session_id": "s", "state": "live", "heartbeat": time.time()}))
    return profile, lambda **kw: cli.cmd_status(types.SimpleNamespace(**{"session": None, "json": False, **kw}))


def _tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_status_of_a_session_that_never_queued_creates_nothing(status_profile, capsys):
    """A status command that makes files is the `collab url` fault again."""
    profile, status = status_profile
    before = _tree(profile.dir)
    status()
    status(json=True)
    assert _tree(profile.dir) == before, "collab status wrote into the session directory"
    assert "operations" not in capsys.readouterr().out


def test_status_shows_what_waits_with_no_daemon_running(status_profile, capsys):
    import json as _json
    profile, status = status_profile
    operations.Outbox(profile.dir).enqueue(op(1), now=time.time() - 600)
    status()
    text = capsys.readouterr().out
    assert "operations" in text and "1 waiting to reach the hub, oldest 10 min" in text
    status(json=True)
    payload = _json.loads(capsys.readouterr().out)
    assert payload["operations"]["queued"] == 1 and payload["operations"]["full"] is False


def test_status_names_what_the_listener_settled_as_not_run(status_profile, capsys):
    """A request refused or expired by the listener's own attempt happened with
    nobody watching. `collab status` names it – with nothing queued at all,
    which used to print no operations line – until the listen stream has said
    it; and it still creates nothing."""
    import json as _json
    profile, status = status_profile
    box = operations.Outbox(profile.dir)
    box.enqueue(op(1))
    box.settle(op(1)["op_id"], "refused", {"code": "paused", "detail": "the session is paused"},
               background=True)
    before = _tree(profile.dir)
    status()
    text = capsys.readouterr().out
    line = next(ln for ln in text.splitlines() if ln.strip().startswith("operations"))
    assert "none waiting" in line and "NOT RUN: 1" in line
    assert f"{op(1)['op_id']} refused" in line and "collab listen" in line
    status(json=True)
    assert _json.loads(capsys.readouterr().out)["operations"]["not_run"] == [
        {"op_id": op(1)["op_id"], "state": "refused"}]
    assert _tree(profile.dir) == before, "collab status wrote into the session directory"
    box.told(op(1)["op_id"])
    status()
    assert "operations" not in capsys.readouterr().out, "said once, then gone from status"


# -- review C14/C15: an op's age, and the order of the person's intent --------------

def test_an_op_queued_longer_than_its_lifetime_is_never_sent(tmp_path):
    """C14: queued while the hub was away; the hub back the next morning used
    to record and run it as if just made. Its own ttl, counted from when the
    person asked, ends it here — expired, not sent."""
    box = operations.Outbox(tmp_path)
    box.enqueue({**op(), "ttl_seconds": 300}, now=time.time() - 301)
    hub = Hub(RECORDED)
    outcome = operations.send(box, op()["op_id"], hub)
    assert outcome["state"] == "expired" and outcome["code"] == "expired_unsent"
    assert hub.sent == [] and box.get(op()["op_id"])["state"] == "expired"


def test_an_op_sent_without_an_answer_and_then_past_its_lifetime_is_unknown_not_unsent(tmp_path):
    """F4: one attempt went out and no answer came back – the hub may have
    recorded and run it. Settling it «expired_unsent» told the person a launch
    had not happened while it ran. Nor is it sent again to find out: a hub
    that never saw it would record it now, late (C14)."""
    box = operations.Outbox(tmp_path)
    box.enqueue({**op(), "ttl_seconds": 300}, now=time.time() - 301)
    box.unanswered(op()["op_id"], now=time.time() - 300)
    hub = Hub(RECORDED)
    outcome = operations.send(box, op()["op_id"], hub, background=True)
    assert outcome["state"] == "expired" and outcome["code"] == "expired_unanswered"
    assert "unknown" in outcome["detail"] and "1 time(s)" in outcome["detail"]
    assert hub.sent == [], "sent again past its lifetime"
    line = operations.describe_untold(box.untold()[0])
    assert "may or may not have run" in line
    assert "reached the hub" not in line and "was not run" not in line


@pytest.mark.parametrize("answer, said, unsaid", [
    ({"code": "expired_unsent", "detail": "not sent"}, "expired before it was ever sent", "by the hub"),
    ({"status": 410, "code": "expired"}, "was answered «expired» by the hub", "before it"),
])
def test_an_expiry_is_said_for_what_is_known(answer, said, unsaid):
    """F4: the hub's own 410 is an answer FROM the hub; it used to be said
    as «expired before it reached the hub»."""
    line = operations.describe_untold({"op_id": op()["op_id"], "kind": "launch.request",
                                       "state": "expired", "answer": answer})
    assert said in line and unsaid not in line


def test_a_later_unpause_withdraws_a_pause_that_never_reached_the_hub(tmp_path):
    """C15, the reviewer's sequence: `collab pause` queued (hub away), then
    `collab unpause` answered at once; the daemon then sent the old pause and
    the session ended PAUSED. The latest word wins; the withdrawal is said."""
    box = operations.Outbox(tmp_path)

    def pause_op(n, kind):
        return {"op_id": f"op_{n:032x}", "kind": kind, "session": "s_test", "v": 1,
                "body": {"reason": "deploy"}}

    box.enqueue(pause_op(1, "assignments.pause"), now=time.time() - 30)
    row = box.enqueue(pause_op(2, "assignments.resume"))
    assert [w["kind"] for w in row["withdrawn"]] == ["assignments.pause"]
    assert box.get(pause_op(1, "")["op_id"])["state"] == "withdrawn"
    assert box.due(now=time.time() + 3600) == [pause_op(2, "")["op_id"]]
    hub = Hub(RECORDED)
    assert operations.send(box, pause_op(1, "")["op_id"], hub)["state"] == "withdrawn"
    assert hub.sent == [], "a withdrawn pause was sent"


def test_an_unrelated_op_withdraws_nothing(tmp_path):
    box = operations.Outbox(tmp_path)
    box.enqueue(op(1))
    assert box.enqueue(op(2))["withdrawn"] == []


def test_the_same_id_with_other_content_while_queued_is_refused_and_replaces_nothing(tmp_path):
    """C18: `--request <id>` repeated with a CHANGED body while the first was
    still queued: the hub recorded the OLD op and the station was handed the
    NEW one. Refused here, as the hub would; the queued op stays as it was."""
    box = operations.Outbox(tmp_path)
    box.enqueue(op(pad=0))
    changed = {**op(), "body": {"slot": "builder", "brief": "something else"}}
    with pytest.raises(operations.OpIdReused) as caught:
        box.enqueue(changed)
    assert "nothing was replaced" in str(caught.value)
    assert box.get(op()["op_id"])["op"]["body"] == {"slot": "builder"}
    assert box.enqueue({**op(), "ttl_seconds": 120})["state"] == "queued", \
        "a changed lifetime alone is still the same request"


# -- C5: what the daemon settled with nobody watching is said, once ---------------

def test_a_request_the_daemon_saw_refused_is_said_once_to_whoever_asked(tmp_path):
    box = operations.Outbox(tmp_path)
    box.enqueue(op(1))
    box.enqueue(op(2))
    operations.send(box, op(1)["op_id"], Hub(OpRefused(403, "denied", "not in this mode")),
                    background=True)
    operations.send(box, op(2)["op_id"], Hub(OpRefused(403, "denied", "inline")))  # in front of them
    untold = box.untold()
    assert [r["op_id"] for r in untold] == [op(1)["op_id"]]
    assert box.figures()["not_run"] == [{"op_id": op(1)["op_id"], "state": "refused"}]
    line = operations.describe_untold(untold[0])
    assert "launch.request" in line and "was refused by the hub" in line and "not in this mode" in line
    box.told(op(1)["op_id"])
    assert box.untold() == [] and box.figures()["not_run"] == []


def test_an_answer_too_long_to_keep_is_shortened_never_cut_mid_json(tmp_path):
    """C11: `settle` cut the answer at 4096 characters of JSON, which could not
    be read back — and every read of the outbox failed on that row."""
    box = operations.Outbox(tmp_path)
    box.enqueue(op())
    box.settle(op()["op_id"], "refused", {"status": 409, "code": "x", "detail": "y" * 10_000,
                                          "extra": "z" * 10_000})
    row = box.get(op()["op_id"])
    assert row["answer"]["code"] == "x" and len(json.dumps(row["answer"])) <= 4096


def test_one_unreadable_row_does_not_hold_the_ones_behind_it(tmp_path):
    """C11: a damaged row raised on every pass, and everything queued after it
    waited for ever."""
    import sqlite3
    box = operations.Outbox(tmp_path)
    box.enqueue(op(1), now=time.time() - 5)
    box.enqueue(op(2))
    db = sqlite3.connect(box.path)
    db.execute("UPDATE ops SET op='{not json' WHERE op_id=?", (op(1)["op_id"],))
    db.commit()
    db.close()
    hub = Hub(RECORDED)
    for op_id in box.due():
        operations.send(box, op_id, hub)
    assert hub.sent == [op(2)["op_id"]]
    assert [r["op_id"] for r in box.untold()] == [op(1)["op_id"]]


# -- F5: the family scan, what a withdrawal knows, and not-run said by the wake ------

def _pause(n, kind="assignments.pause"):
    return {"op_id": f"op_{n:032x}", "kind": kind, "session": "s_test", "v": 1,
            "body": {"reason": "deploy"}}


def test_an_unreadable_queued_row_never_stops_a_pause_being_queued(tmp_path):
    """F5(b): the family scan read every queued row's JSON unguarded; one
    damaged row raised there, and no later pause or unpause could be queued."""
    import sqlite3
    box = operations.Outbox(tmp_path)
    box.enqueue(op(1))
    with sqlite3.connect(box.path) as db:
        db.execute("UPDATE ops SET op='{not json' WHERE op_id=?", (op(1)["op_id"],))
    row = box.enqueue(_pause(2))
    assert row["state"] == "queued" and row["withdrawn"] == []


def test_a_withdrawal_says_whether_the_op_had_been_sent(tmp_path):
    """F5(a): «had not reached the hub» was said of a pause sent once with no
    answer – which the hub may have recorded. Each withdrawal now carries
    its attempts, so whoever reports it can tell the two apart."""
    box = operations.Outbox(tmp_path)
    box.enqueue(_pause(1), now=time.time() - 60)
    box.unanswered(_pause(1)["op_id"])
    sent = box.enqueue(_pause(2, "assignments.resume"))["withdrawn"]
    unsent = box.enqueue(_pause(3))["withdrawn"]
    assert [(w["op_id"], w["attempts"]) for w in sent] == [(_pause(1)["op_id"], 1)]
    assert [(w["op_id"], w["attempts"]) for w in unsent] == [(_pause(2)["op_id"], 0)]


@pytest.fixture
def woken(tmp_path, monkeypatch):
    """A daemon with a wake armed and nothing else: what `_maybe_wake` uses."""
    from collab import wake
    from collab.client import daemon as d
    from collab.client.daemon_files import DaemonPaths
    from collab.config import SessionProfile
    profile = SessionProfile(session_id="s_req", url="http://127.0.0.1:1", name="ann", host_name="h",
                             token="t", home=str(tmp_path / "ann"), participant_id="p_ann")
    profile.save(make_current=False)
    wake.write_config(DaemonPaths(profile.dir).root, wake.WakeConfig(
        command=["true"], delivery="full", settle=0, min_gap=0))
    dm = d.Daemon.__new__(d.Daemon)
    dm.profile, dm.paths = profile, DaemonPaths(profile.dir)
    dm.waker = wake.Waker(DaemonPaths(profile.dir).root, "s_req", attended=lambda: False)
    dm._waking = None
    dm.typed = []
    dm.arrives = True

    async def deliver(batch, reminder):
        dm.typed.append(reminder)
        if dm.arrives:
            dm.waker.succeeded(batch)

    dm._wake = deliver
    monkeypatch.setattr(d, "watchers", lambda profile: [])
    return dm


@pytest.mark.asyncio
async def test_a_request_settled_as_not_run_is_said_through_the_wake_as_its_own_kind(woken):
    """F5(c): only `collab listen` said these, so an agent woken by tmux or
    codex never heard its launch was refused. Typed as a «request» notice –
    its own notice file and reason, not the standing reminder – and marked
    told only once it arrived."""
    from collab import wake
    box = operations.Outbox(woken.profile.dir)
    box.enqueue(op(1))
    operations.send(box, op(1)["op_id"], Hub(OpRefused(403, "denied", "not in this mode")),
                    background=True)
    woken.arrives = False
    assert await woken._maybe_request_notice()
    await woken._waking
    assert len(box.untold()) == 1, "marked told though it never arrived"
    woken.arrives = True
    assert await woken._maybe_request_notice()
    await woken._waking
    line = woken.typed[-1]
    assert line.startswith("Collab request: ") and wake.notice_kind(line) == "request"
    assert "was refused by the hub and was not run" in line and box.untold() == []
    assert not await woken._maybe_request_notice(), "said twice"


@pytest.mark.asyncio
async def test_with_a_monitor_armed_the_wake_leaves_it_to_listen(woken, monkeypatch):
    from collab.client import daemon as d
    box = operations.Outbox(woken.profile.dir)
    box.enqueue(op(1))
    operations.send(box, op(1)["op_id"], Hub(OpRefused(403, "denied", "x")), background=True)
    monkeypatch.setattr(d, "watchers", lambda profile: ["a monitor"])
    assert not await woken._maybe_request_notice() and woken.typed == []


def test_a_budget_operation_refused_in_a_round_is_not_told_as_a_request_not_run(tmp_path):
    """Nobody asked for it, and the runner reads the answer itself. A person's own still is told."""
    from collab import orchestration_schema as schema
    from collab.client.operations import Outbox
    box = Outbox(tmp_path)
    for kind, body in (("budget.reserve", {"request_id": "rq_1", "reason": "review.finding", "input_tokens": 1, "output_tokens": 1}),
                       ("budget.settle", {"request_id": "rq_1"}), ("budget.release", {"request_id": "rq_1"}),
                       ("goal.release", {"goal_id": "g_1", "revision": 1})):
        op = schema.validate({"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body})
        box.enqueue(op)
        box.settle(op["op_id"], "refused", {"code": "x"}, background=True)
    assert [row["kind"] for row in box.untold()] == ["goal.release"]


def test_what_a_machine_says_of_itself_is_not_told_as_a_request_not_run(tmp_path):
    """«Your goal.ack request was refused», to an agent that had made none, and in `collab status` until somebody had read it. Ten such hid a person's own."""
    from collab import orchestration_schema as schema
    from collab.client.operations import NOBODY_ASKED, Outbox
    box = Outbox(tmp_path)
    assert "goal.ack" in NOBODY_ASKED and "goal.progress" not in NOBODY_ASKED
    ids = []
    for kind, body in [("goal.ack", {"goal_id": f"g_{n}", "revision": 1, "stage": "stored"}) for n in range(11)] + [
            ("goal.release", {"goal_id": "g_1", "revision": 1})]:
        op = schema.validate({"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body})
        box.enqueue(op)
        box.settle(op["op_id"], "refused" if len(ids) % 2 else "expired", {"code": "x"}, background=True)
        ids.append(op["op_id"])
    assert [row["op_id"] for row in box.untold()] == ids[-1:] == [row["op_id"] for row in box.figures()["not_run"]]
    # A row that is no JSON emptied the status's whole list, and one without a kind was hidden there while the agent was told of it.
    with box._db() as db:
        for op_id, text in (("op_torn", '{"kind'), ("op_nameless", '{"body":{}}'), ("op_null", '{"kind":null}')):
            db.execute("INSERT INTO ops (op_id, op, size, state, queued_at, finished_at, background, told, answer)"
                       " VALUES (?,?,1,'refused',1,1,1,0,'{}')", (op_id, text))
    shown = {row["op_id"] for row in box.figures()["not_run"]}
    assert shown == {row["op_id"] for row in box.untold()} == {ids[-1], "op_torn", "op_nameless", "op_null"}
