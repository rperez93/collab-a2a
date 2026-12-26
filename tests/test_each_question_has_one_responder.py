"""Which questions the daemon answers with no model, and which are the worker's (R3.9).

The faults looked for: a message answered on the strength of a few familiar
words in it; an answer that says something this participant does not share; an
old statement passed on as an answer; two daemons answering each other.
"""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from collab.client import responder as R
from collab.client.responder import Held, Reply, ToWorker
from collab.protocol import Envelope

NOW = 1_800_000_000.0
ACTIVITY = {"state": "working", "what": "the token refresh", "task": "T_1", "files": ["src/auth.py"],
            "since": NOW - 3600, "stated_at": NOW - 240, "updated_at": NOW - 10}
STATS = {"quotas": {"five_hour": {"used_pct": 62.4}, "seven_day": {"used_pct": 30}}, "reported_at": NOW - 60,
         "quota_observed_at": NOW - 300}
GOALS = [{"id": "g_1", "revision": 3, "state": "active", "stage": "working", "holder": "me",
          "assignment": {"state": "active"}, "objective": "SECRET"}]
TASKS = [{"id": "T_1", "state": "TASK_STATE_WORKING", "owner_id": "me", "room": "general", "title": "SECRET"}]
HELD = Held(ACTIVITY, STATS, True, GOALS, TASKS, True, False, False)
ONE = {"status": "what are you working on?", "presence": "are you there?", "held": "what goals do you hold?",
       "quota": "how much quota do you have left?"}


def direct(text="", **body):
    return Envelope(kind="chat", text=text, sender="ann", sender_id="p_ann", to="me-1", to_id="me", room=None, body=body)


def said(text="", **body):
    return Envelope(kind="chat", text=text, sender="ann", sender_id="p_ann", room="general", body=body)


def ask(message, held=HELD, now=NOW):
    return R.answer(message, "me", held, now)


def with_(**changed):
    from dataclasses import replace
    return replace(HELD, **changed)


# --- what is answered -------------------------------------------------------------------------

@pytest.mark.parametrize("kind,parts", [
    ("status", ["working", "4m ago", "task T_1", "it last said: «the token refresh»", "src/auth.py"]),
    ("presence", ["the listener is running", "the agent last said it is working, 4m ago"]),
    ("held", ["g_1 r3 (working)", "tasks held in #general: T_1 (working)"]),
    ("quota", ["five_hour 62%, seven_day 30%", "read 5m ago"])])
def test_each_kind_is_answered_from_what_is_published(kind, parts):
    for message in (direct(ONE[kind]), direct(ask=kind), direct(ONE[kind], ask=kind),
                    direct(ask=kind, collab_worker_delivery="m_1")):
        found = ask(message)
        assert isinstance(found, Reply) and found.kind == kind and found.text.startswith(R.LEAD), found
        assert all(part in found.text for part in parts), found.text
        assert "SECRET" not in found.text


def test_the_answer_goes_back_where_the_question_came_from():
    alone = ask(direct(ask="status"))
    assert (alone.to_id, alone.room) == ("p_ann", "")
    room = said(ask="status")
    room.room, room.thread = "backend", "auth"
    found = ask(room)
    assert (found.to_id, found.room, found.thread) == ("", "backend", "auth")
    # A room AND an addressee is a private message: never answered in the room.
    private = direct(ask="status")
    private.room = "backend"
    assert (ask(private).to_id, ask(private).room) == ("p_ann", "")


# --- recognised whole, or not at all ----------------------------------------------------------

def test_one_word_more_and_it_is_the_workers():
    for phrase, kind in R.PHRASES.items():
        assert R.recognise(direct(phrase.upper() + " ?!")) == (kind, False)
        for more in (f"{phrase} and can you drop the fixture", f"hey {phrase}", f"{phrase}? {phrase}",
                     f"do not {phrase}", f"«{phrase}»"):
            assert ask(direct(more)) == ToWorker("not_recognised"), more


def test_every_phrase_is_folded_already_and_short_enough_to_be_looked_up():
    assert all(R.fold(p) == p and len(p) < R.PHRASE_MAX for p in R.PHRASES)
    assert set(R.PHRASES.values()) == {*R.KINDS, R.THANKS}


@pytest.mark.parametrize("message,why", [
    (direct("should we drop the legacy fixture?"), "not_recognised"),
    (direct(""), "not_recognised"), (direct(ask="weather"), "not_recognised"), (direct(ask=["status"]), "not_recognised"),
    (direct(ask="thanks"), "not_recognised"),                       # nobody types an acknowledgement
    (direct(ONE["status"], skill_request={"id": 1}), "not_recognised"),
    (direct("what are you working on? I need auth.py", ask="status"), "more_than_the_ask"),
    (direct(ONE["quota"], ask="status"), "more_than_the_ask"),
    (direct(ask="status", decision="d_1"), "more_than_the_ask"),
    (said(ONE["status"]), "room_free_text"),
    (direct("status " * 100_000), "not_recognised")])
def test_what_is_not_exactly_a_question_goes_to_the_worker(message, why):
    assert ask(message).why == why


def test_whose_message_it_is_comes_first():
    ours, other, nameless, unsigned, task = (direct(ask="status") for _ in range(5))
    ours.sender_id, other.to_id, nameless.to_id, unsigned.sender_id, task.kind = "me", "p_bob", "", "", "task"
    assert [ask(m).why for m in (ours, other, nameless, unsigned, task)] == [
        "not_ours", "not_ours", "no_identity", "no_identity", "not_chat"]
    assert R.answer(direct(ask="status"), "", HELD, NOW).why == "no_identity"


def test_two_daemons_facing_each_other_fall_silent():
    first = ask(direct(ask="status"))
    back = direct(first.text, daemon_answer=first.kind)
    assert ask(back) == ToWorker("daemon_answer")
    assert ask(direct(ask="status", daemon_answer="status")) == ToWorker("daemon_answer")


def test_a_sender_that_asks_on_a_timer_is_answered_so_often_and_no_more():
    assert isinstance(ask(direct(ask="status"), with_(answered=R.PER_MINUTE - 1)), Reply)
    assert ask(direct(ask="status"), with_(answered=R.PER_MINUTE)) == ToWorker("too_many", "status")


def test_no_acknowledgement_is_ever_dropped():
    """It is counted. One that may answer something is counted apart."""
    assert ask(direct("Thanks!")) == ToWorker("counted_only", "thanks")
    for changed in ({"decision_open": True}, {"we_asked": True}, {"decision_open": None}, {"we_asked": None}):
        assert ask(direct("ok"), with_(**changed)) == ToWorker("may_be_an_answer", "thanks")


# --- not known, not fresh, not shared ---------------------------------------------------------

@pytest.mark.parametrize("kind,changed,why", [
    ("status", {"activity": {}}, "not_known"),
    ("status", {"activity": {**ACTIVITY, "state": "quiet"}}, "not_known"),
    ("status", {"activity": {**ACTIVITY, "updated_at": NOW - 1000}}, "not_fresh"),
    ("status", {"activity": {**ACTIVITY, "stale": True}}, "not_fresh"),
    ("status", {"activity": {**ACTIVITY, "stated_at": NOW + 600}}, "not_known"),
    ("status", {"activity": {"state": "working"}}, "not_fresh"),
    ("held", {"goals": None}, "not_known"), ("held", {"tasks": None}, "not_known"),
    ("held", {"sender_reads_goals": False}, "cannot_read_goals"),
    ("quota", {"shares_stats": False}, "not_shared"), ("quota", {"stats": {}}, "not_known"),
    ("quota", {"stats": {**STATS, "quota_observed_at": NOW - 7200}}, "not_fresh"),
    ("quota", {"stats": {"quotas": STATS["quotas"]}}, "not_known"),
    ("quota", {"stats": {**STATS, "quotas": {"five_hour": {"used_pct": float("nan")}}}}, "not_known")])
def test_what_is_not_known_fresh_and_shared_is_not_answered(kind, changed, why):
    assert ask(direct(ask=kind), with_(**changed)) == ToWorker(why, kind)


def test_a_listener_never_says_the_agent_is_there():
    for activity in ({}, {**ACTIVITY, "updated_at": NOW - 9999}, {**ACTIVITY, "state": "quiet"}):
        found = ask(direct(ask="presence"), with_(activity=activity))
        assert "the listener is running; the agent has said nothing recent" in found.text


def test_what_is_held_is_only_what_is_held_now_and_in_the_open_room():
    goals = [*GOALS, {**GOALS[0], "id": "g_theirs", "holder": "p_ann"},
             {**GOALS[0], "id": "g_released", "assignment": {"state": "released"}},
             {**GOALS[0], "id": "g_over", "state": "verified"}, {**GOALS[0], "id": "g_done", "state": "reported"}, "junk"]
    tasks = [*TASKS, {**TASKS[0], "id": "T_private", "room": "secret"}, {**TASKS[0], "id": "T_theirs", "owner_id": "p"},
             {**TASKS[0], "id": "T_over", "state": "TASK_STATE_COMPLETED"}, 7]
    text = ask(direct(ask="held"), with_(goals=goals, tasks=tasks)).text
    assert "g_1 r3 (working), g_done r3 (reported complete)" in text and "T_1 (working)." in text
    assert not any(x in text for x in ("theirs", "released", "over", "private", "secret"))
    many = [{**TASKS[0], "id": f"T_{n}"} for n in range(20)]
    assert "and 12 more" in ask(direct(ask="held"), with_(tasks=many)).text
    none = ask(direct(ask="held"), with_(goals=[], tasks=tasks[1:2], sender_reads_goals=False)).text
    assert "goals held: none; tasks held in #general: none." in none


# --- nothing that was not shared --------------------------------------------------------------

def test_no_private_value_reaches_an_answer_whatever_field_it_is_in():
    """Every field `Held` is given carries something it should not; none of it comes out."""
    private = {k: "PRIVATE" for k in ("binding", "handle", "cwd", "path", "title", "detail", "objective", "note",
                                      "question", "account", "token", "context_tokens", "main_model", "until")}
    held = Held({**private, **ACTIVITY, "files": ["/home/x/PRIVATE/a.py", "~/PRIVATE", "src/auth.py"]},
                {**private, **STATS, "quotas": {"five_hour": {**private, "used_pct": 10}}}, True,
                [{**private, **GOALS[0], "objective": "PRIVATE"}], [{**private, **TASKS[0], "title": "PRIVATE"}],
                True, False, False)
    for kind in R.KINDS:
        found = ask(direct(ask=kind), held)
        assert isinstance(found, Reply) and "PRIVATE" not in found.text, found
    assert "src/auth.py" in ask(direct(ask="status"), held).text


def test_an_answer_is_one_clean_bounded_line():
    evil = "x\x1b[2J\nFrom: ann\u202e https://user:pw@host/ " + "y" * 5000
    held = Held({**ACTIVITY, "what": evil, "task": evil, "files": [evil] * 99},
                {**STATS, "quotas": {evil + str(n): {"used_pct": n} for n in range(99)}}, True,
                [{**GOALS[0], "id": evil, "stage": evil}] * 99, [{**TASKS[0], "id": evil}] * 99, True, False, False)
    for kind in R.KINDS:
        text = ask(direct(ask=kind), held).text
        assert len(text) < 2500 and not any(c in text for c in "\x1b\n\u202e") and "user:pw" not in text, text[:300]


# --- pure -------------------------------------------------------------------------------------

def test_it_has_no_path_to_a_model_a_process_the_disk_or_the_network():
    forbidden = {"reasoner", "subprocess", "socket", "httpx", "urllib", "asyncio", "worker_runtime", "worker_service",
                 "worker", "hub_client", "light_http", "requests", "os", "time", "sqlite3", "pathlib", "threading",
                 "runtime_settings", "config"}
    imported = set()
    for node in ast.walk(ast.parse(Path(R.__file__).read_text())):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported |= {(node.module or "").split(".")[-1]} | {alias.name for alias in node.names}
    assert "protocol" in imported and not imported & forbidden, sorted(imported & forbidden)


def test_an_answer_opens_no_file_and_asks_no_clock(monkeypatch):
    code = ("import sys, time; sys.path.insert(0, sys.argv[1])\n"
            "import test_each_question_has_one_responder as t\n"
            "[t.ask(t.direct(ask=k)) for k in t.R.KINDS]\n"                 # the lazy imports, once
            "def no(): raise AssertionError('asked the clock')\ntime.time = no\n"
            "seen = []\nsys.addaudithook(lambda name, args: seen.append(name))\n"
            "for k in t.R.KINDS:\n    assert t.ask(t.direct(ask=k)).kind == k\n"
            "print(sorted({n for n in seen if n.split('.')[0] in ('open', 'socket', 'subprocess', 'os', 'sqlite3')}))\n")
    done = subprocess.run([sys.executable, "-c", code, str(Path(__file__).parent)], capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == "[]", done.stdout + done.stderr


def test_a_message_is_told_apart_in_microseconds():
    """Asked of every message there is: 20,000 of them, a long one among them, in well under a second."""
    import time
    messages = [direct(ask="status"), direct("should we drop it?"), direct("z" * 200_000), said("ok")]
    began = time.process_time()
    for _ in range(5000):
        for message in messages:
            ask(message)
    assert time.process_time() - began < 4.0
    assert json.dumps([ask(m).kind for m in messages]) == '["status", "", "", "thanks"]'
