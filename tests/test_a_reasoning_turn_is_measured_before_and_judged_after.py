"""What a reasoning turn asks, whether it fits, and what its answer is still worth (R3.7, the pure part).

The faults looked for: a turn larger than its cap by a count that was too kind; an
action taken on a state that has moved; a finding lost or asked twice while the
budget is spent; words where only pointers belong. No model and no process here.
"""
from __future__ import annotations

import ast
import json
from dataclasses import replace
from pathlib import Path

import pytest

from collab.client import turn as T
from collab.client.cli_reasoner import FIELDS, prompt
from collab.client.followup import HUMAN, STEPS, Person
from collab.client.reasoner import Outcome
from collab.client.review_loop import About, Finding
from collab.client.turn import Case, Queue, State

NOW = 1_800_000_000.0
GOAL = {"id": "g_1", "revision": 3, "state": "active", "stage": "blocked", "holder": "p_hal", "evidence_seq": 7,
        "assignment": {"generation": 1, "assignee": "p_hal", "state": "active"}, "objective": "move the refunds",
        "report": {"evidence": [{"id": "run_93", "kind": "test", "result": "failed", "url": "SECRET"}]},
        "acceptance": ["SECRET"], "proposals": ["SECRET"]}
TASK = {"id": "T_1", "owner_id": "p_hal", "updated_at": 5, "title": "SECRET"}
PEOPLE = {p: Person(True) for p in ("p_hal", "p_liv")}


def case(n=1, *, condition="holder_blocked", evidence=7, **changed):
    name = f"g_{n}"
    return Case(**{"finding": Finding("review.finding", name, "goal", condition, evidence, "local", About(holder="p_hal")),
                   "why": "no_answer", "goal": {**GOAL, "id": name}, "candidates": ("p_liv",), "tasks": (TASK,), **changed})


OWN = T.CLI_TOKENS["claude"]


def made(cases, input_tokens=8000, own_tokens=OWN):
    return T.batch(cases, "rq_1", 9, prompt=prompt, input_tokens=input_tokens, output_tokens=1000, own_tokens=own_tokens)


# --- what is asked ----------------------------------------------------------------------------

def test_only_a_goal_the_ladder_sends_to_a_person_is_worth_a_turn():
    goal = case().finding
    assert [do for do in STEPS if T.worth_a_turn(goal, do)] == [HUMAN]
    assert not T.worth_a_turn(replace(goal, subject_kind="thread"), HUMAN)
    assert not T.worth_a_turn(replace(goal, about=About(private=True)), HUMAN)


def test_the_turn_holds_pointers_and_the_objective_and_nothing_else():
    asked = made([case()]).turn
    (said,) = asked.context["findings"]
    assert said == {"goal": {"id": "g_1", "revision": 3, "state": "active", "stage": "blocked", "holder": "p_hal",
                             "objective": "move the refunds"},
                    "condition": "holder_blocked", "evidence_revision": 7, "why": "no_answer",
                    "evidence": [{"id": "run_93", "kind": "test", "result": "failed"}], "candidates": ["p_liv"],
                    "tasks": [{"id": "T_1", "owner": "p_hal"}]}
    assert "SECRET" not in prompt(asked)


def test_the_objective_is_cut_and_cleaned():
    evil = "ship\x1b[2J it\u202e\n" + "z" * 5000
    goal = made([case(goal={**GOAL, "objective": evil})]).turn.context["findings"][0]["goal"]
    assert len(goal["objective"]) == T.OBJECTIVE_MAX and not any(c in goal["objective"] for c in "\x1b\u202e\n")
    assert made([case(goal={**GOAL, "objective": ["x"]})]).turn.context["findings"][0]["goal"]["objective"] == ""


def test_an_objective_with_half_a_character_costs_nobody_a_turn():
    said = made([case(goal={**GOAL, "objective": "move\ud800 it"})]).turn.context["findings"][0]["goal"]["objective"]
    assert said == "move\ufffd it" and prompt(made([case(goal={**GOAL, "objective": "a\ud800"})]).turn).encode()


def test_a_handoff_may_be_proposed_only_where_there_is_a_task_and_somebody_for_it():
    assert made([case()]).turn.allowed == {T.FOLLOWUP, T.HANDOFF} == set(FIELDS)
    for less in ({"tasks": ()}, {"candidates": ()}):
        assert made([case(**less)]).turn.allowed == {T.FOLLOWUP}


# --- whether it fits --------------------------------------------------------------------------

def test_every_byte_counts_as_a_token_and_the_clis_own_prompt_comes_on_top():
    assert T.preflight("x" * 3000, 8000, 5000) == 0 and T.preflight("x" * 3001, 8000, 5000) == -1
    assert T.preflight("\u20ac" * 1000, 8000, 5000) == 0          # three bytes each


def test_what_each_cli_was_measured_to_take_is_under_its_figure():
    """The three paid turns of 2026-12-22, 2,026 bytes of ours in each: a figure under the
    most the CLI's own part can have been would send turns over their cap."""
    for cli, in_all in (("claude", 4422), ("codex", 8803)):
        assert in_all - 2026 // 4 < T.CLI_TOKENS[cli] < 1.25 * in_all
    assert T.room(prompt, 8000, T.CLI_TOKENS["claude"]) > 1600, "less than two findings with a whole objective"
    assert T.room(prompt, 8000, T.CLI_TOKENS["codex"]) < 0


def test_the_oldest_that_fit_go_and_the_rest_wait_in_their_order():
    long = {**GOAL, "objective": "z" * 500}
    cases = [case(n, goal={**long, "id": f"g_{n}"}, tasks=(), since=NOW + n) for n in (3, 1, 2, 4)]
    found = made(cases)
    assert [c.finding.subject for c in found.cases] == ["g_1", "g_2"] and found.never == ()
    assert T.preflight(prompt(found.turn), 8000, OWN) >= 0
    assert T.preflight(prompt(made([*found.cases, cases[0]], 10**6).turn), 8000, OWN) < 0, "a third would have fitted"


def test_a_smaller_finding_does_not_go_before_an_older_one():
    """Else a large one would wait for as long as small ones kept coming."""
    long = {**GOAL, "objective": "z" * 500}
    cases = [case(n, goal={**long, "id": f"g_{n}"}, since=NOW + n) for n in (1, 2, 3)]
    small = case(4, goal={**GOAL, "id": "g_4", "objective": ""}, tasks=(), candidates=(), since=NOW + 4)
    # A cap that two long ones and the small one just fit under, and three long ones do not.
    cap = 10**6 - T.preflight(prompt(made([*cases[:2], small], 10**6).turn), 10**6, OWN)
    assert made([*cases[:2], small], cap).cases == (*cases[:2], small)
    assert made(cases, cap).cases == tuple(cases[:2]) == made([*cases, small], cap).cases


def test_one_that_can_never_fit_is_said_and_holds_nobody_up():
    huge = case(1, candidates=tuple("p_" + "x" * 900 for _ in range(4)), since=NOW)
    found = made([huge, case(2, since=NOW + 1)])
    assert found.never == (huge,) and [c.finding.subject for c in found.cases] == ["g_2"]
    assert made([huge]).turn is None and made([]).turn is None
    assert made([case()], input_tokens=OWN).turn is None


def test_a_turn_that_took_more_than_its_cap_is_noticed():
    for usage, over in (({"input": 8001}, True), ({"input": 8000}, False), ({"output": 9000}, False), ("unknown", False)):
        assert T.over_cap(Outcome("ok", usage=usage), 8000) is over


# --- what the answer is still worth -----------------------------------------------------------

def _ask(**changed):
    return {"kind": T.FOLLOWUP, "target": {"participant": "p_hal"}, "body": {
        "subject": "g_1", "subject_kind": "goal", "condition": "holder_blocked", "evidence_revision": 7, "question": "?",
        **changed}}


def _hand(to="p_liv", task="T_1"):
    return {"kind": T.HANDOFF, "body": {"task_id": task, "to": to}}


STILL = State({"g_1": GOAL}, {"T_1": TASK}, PEOPLE)


def _goal(**changed):
    return replace(STILL, goals={"g_1": {**GOAL, **changed}})


@pytest.mark.parametrize("action,after,code", [
    (_ask(), STILL, "ok"), (_hand(), STILL, "ok"),
    (_ask(), State(), "subject_gone"), (_ask(), _goal(state="cancelled"), "subject_gone"),
    (_hand(), _goal(state="verified"), "subject_gone"),
    (_ask(), _goal(revision=4), "revision_moved"), (_ask(), _goal(state="reported"), "revision_moved"),
    # What moves neither of those: the holder says something else, or promises (R10C-10).
    (_ask(), _goal(stage="working"), "stage_changed"), (_hand(), _goal(stage=""), "stage_changed"),
    (_ask(), _goal(promises=[{"evidence_kind": "test", "due_at": NOW + 600, "kept": False, "overdue": False}]), "promised"),
    (_ask(), _goal(evidence_seq=8), "evidence_moved"), (_hand(), _goal(evidence_seq=8), "evidence_moved"),
    (_ask(), _goal(holder="p_liv"), "holder_changed"),
    (_ask(), _goal(assignment={**GOAL["assignment"], "state": "released"}), "holder_changed"),
    (_hand(), replace(STILL, tasks={}), "subject_gone"),
    (_hand(), replace(STILL, tasks={"T_1": {**TASK, "owner_id": "p_liv"}}), "holder_changed"),
    (_hand(), replace(STILL, tasks={"T_1": {**TASK, "updated_at": 6}}), "revision_moved"),
    ({**_ask(), "target": {"participant": "p_eve"}}, STILL, "not_a_candidate"), ({**_ask(), "target": None}, STILL, "not_a_candidate"),
    (_hand(to="p_hal"), STILL, "not_a_candidate"),          # to the one who has it
    (_ask(), replace(STILL, people={"p_hal": Person(True, removed=True)}), "target_gone"),
    (_ask(), replace(STILL, people={"p_hal": Person(False)}), "target_gone"), (_ask(), replace(STILL, people={}), "target_gone"),
    # About something it was not given, or a kind it may not propose.
    (_ask(subject="g_2"), STILL, "not_allowed"), (_ask(evidence_revision=8), STILL, "not_allowed"),
    (_ask(condition="no_evidence"), STILL, "not_allowed"), (_ask(subject_kind="task"), STILL, "not_allowed"),
    (_hand(task="T_9"), STILL, "not_allowed"), ({"kind": "goal.cancel", "body": {"goal_id": "g_1"}}, STILL, "not_allowed"),
    ({}, STILL, "not_allowed"), ({"kind": T.FOLLOWUP, "body": None}, STILL, "not_allowed")])
def test_an_action_is_worth_something_only_while_what_it_was_decided_on_stands(action, after, code):
    assert code in T.CODES and T.revalidate(action, [case()], after) == code


def test_a_task_the_model_was_not_shown_cannot_be_handed_on():
    many = tuple({**TASK, "id": f"T_{n}"} for n in range(T.TASKS_MAX + 1))
    after = replace(STILL, tasks={t["id"]: t for t in many})
    assert T.revalidate(_hand(task="T_0"), [case(tasks=many)], after) == "ok"
    assert T.revalidate(_hand(task=f"T_{T.TASKS_MAX}"), [case(tasks=many)], after) == "not_allowed"


def test_a_handoff_of_a_task_as_the_hub_really_serves_it_is_one_the_contract_takes(client, session):
    """The first paid turns found what no stub could: every handoff there could be was refused,
    because a real task's revision is a time with a fraction. Here the answer is made from
    nothing but what the turn shows."""
    from collab.client.cli_reasoner import answer
    from collab.orchestration_schema import validate_reasoner_message
    headers = {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {session['host_token']}"}
    made_task = client.post("/ext/collab/v1/tasks", headers=headers, json={"title": "move refunds", "action": "propose"})
    assert made_task.status_code == 200, made_task.text
    task_id = made_task.json()["task"]["id"]
    assert client.post("/ext/collab/v1/tasks", headers=headers, json={"id": task_id, "action": "claim"}).status_code == 200
    (task,) = [t for t in client.get("/ext/collab/v1/snapshot", headers=headers).json()["tasks"] if t["id"] == task_id]
    assert task["owner_id"] and isinstance(task["updated_at"], float), "no longer what the case is about"
    held = case(tasks=(task,), goal={**GOAL, "holder": task["owner_id"]})
    asked = made([held]).turn
    (shown,) = asked.context["findings"]
    said = {"task_id": shown["tasks"][0]["id"], "to": shown["candidates"][0], "note": "please take it"}
    assert set(said) == {f.split(" ")[0] for f in FIELDS[T.HANDOFF].split(", ")}, "the fields the prompt asks for"
    message = {"v": 1, "type": "result", "request_id": asked.request_id,
               "actions": [{**said, "action_id": "ac_1", "kind": T.HANDOFF}]}
    (action,) = validate_reasoner_message(message)["actions"]
    after = State({"g_1": held.goal}, {task_id: task}, {"p_liv": Person(True)})
    assert T.revalidate(action, [held], after) == "ok"
    assert T.revalidate(action, [held], replace(after, tasks={task_id: {**task, "updated_at": task["updated_at"] + 1}})) == "revision_moved"
    outcome = answer(asked, {"reason": "", "actions": [{"kind": T.HANDOFF, "body": json.dumps(said)}]})
    assert outcome.ok and outcome.actions[0]["body"] == said


# --- what waits -------------------------------------------------------------------------------

def test_a_finding_waits_once_on_its_newest_evidence_and_keeps_its_place():
    queue = Queue()
    for n in range(100):
        assert queue.offer(case(1), NOW + n) and queue.offer(case(2), NOW + n)
    assert len(queue) == 2 and [c.since for c in queue.cases] == [NOW, NOW]
    queue.offer(case(1, evidence=8), NOW + 200)
    queue.offer(case(1, evidence=7), NOW + 300)             # an old reading that came late
    assert [(c.key[0], c.key[2], c.since) for c in queue.cases] == [("g_2", 7, NOW), ("g_1", 8, NOW + 200)]


def test_a_full_queue_says_what_it_did_not_take():
    queue = Queue(most=3)
    assert [queue.offer(case(n), NOW) for n in range(5)] == [True, True, True, False, False]
    assert (len(queue), queue.dropped) == (3, 2) and queue.offer(case(0, evidence=9), NOW)


def test_what_was_asked_leaves_the_queue_unless_it_has_news():
    queue = Queue()
    queue.offer(case(1), NOW)
    queue.offer(case(2), NOW)
    asked = queue.cases
    queue.offer(case(2, evidence=8), NOW + 1)               # during the turn
    queue.take(asked)
    assert [c.key for c in queue.cases] == [("g_2", "holder_blocked", 8)]
    queue.was_told(queue.cases[0])
    queue.keep_only([])
    assert len(queue) == 0 and not queue.told, "what is over is not remembered for ever"


def test_the_oldest_blocker_is_told_once_and_then_the_next():
    queue = Queue()
    queue.offer(case(1, condition="no_evidence"), NOW)      # quiet, not stopped
    queue.offer(case(2), NOW + 60)
    queue.offer(case(3, condition="goal_unheld"), NOW + 120)
    told = []
    for _ in range(5):
        if found := queue.blocker(NOW + 660):
            told.append(found[1])
            queue.was_told(found[0])
    assert told == ["g_2 has waited 10 min for a reasoning turn, and the budget is spent: holder blocked. Please look at it; "
                    "2 more findings wait.",
                    "g_3 has waited 9 min for a reasoning turn, and the budget is spent: goal unheld. Please look at it; "
                    "2 more findings wait."]
    assert len(queue) == 3, "telling somebody loses nothing"
    again = Queue(told=queue.told)
    again.offer(case(2), NOW)
    assert again.blocker(NOW) is None                       # nor after a restart
    again.offer(case(2, evidence=8), NOW)
    assert again.blocker(NOW)[0].key[2] == 8


# --- pure -------------------------------------------------------------------------------------

def test_it_has_no_path_to_a_model_a_process_the_disk_or_the_network():
    forbidden = {"cli_reasoner", "read_turn", "FakeReasoner", "subprocess", "socket", "httpx", "urllib", "asyncio", "worker_runtime",
                 "bounded_process", "hub_client", "light_http", "os", "time", "sqlite3", "pathlib", "threading", "runtime_settings"}
    imported = set()
    for node in ast.walk(ast.parse(Path(T.__file__).read_text())):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            imported |= {(node.module or "").split(".")[-1]} | {alias.name for alias in node.names}
    # `reasoner` can start one: only its two records are taken from it.
    assert imported & {"reasoner", "Turn", "Outcome"} and not imported & forbidden, sorted(imported & forbidden)


def test_the_wire_takes_the_turn_as_it_is_made():
    asked = made([case(1), case(2)]).turn
    assert json.loads(asked.line())["context"] == asked.context
