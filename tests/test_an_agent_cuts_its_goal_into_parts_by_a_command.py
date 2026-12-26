"""`collab goal split` and what becomes of it at the holders (R3.12 D), with whole daemons on a real hub.

The hub's half is test_a_goal_is_split_into_parts_that_know_what_they_came_from. By the clock and the stand-in panes of
test_a_request_asks_one_question_and_wakes_nobody_while_it_waits.
"""
from __future__ import annotations

import io
import json
from types import SimpleNamespace

import pytest

from collab import goal_cli
from collab.client import goal_delivery as G, panels as P
from collab.protocol import KIND_OP, Envelope, op_line
from test_a_goal_is_held_until_what_it_waits_for_is_done import goal, said
from test_a_request_asks_one_question_and_wakes_nobody_while_it_waits import here_only, team  # noqa: F401


def split(team, who, goal_id, parts, monkeypatch, **args):  # noqa: F811
    """By the command, its parts on standard input, as an agent sends them."""
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(parts)))
    return goal_cli.run(SimpleNamespace(goal_action="split", goal_id=goal_id, parts="-", json=False, **args), team.profiles[who])


def ids(team):  # noqa: F811
    return dict(team.rows("SELECT part, goal_id FROM goal_parts"))


def finish(team, goal_id, who, by, revision=1):  # noqa: F811
    team.op(who, "goal.complete", {"goal_id": goal_id, "revision": revision, "evidence": [{"id": f"e{goal_id}", "kind": "test"}]})
    team.op(by, "goal.verify", {"goal_id": goal_id, "revision": revision, "result": "verified"})


PARTS = [{"part": "db", "objective": "the table", "checks": ["it migrates"], "to": "ann"},
         {"part": "api", "objective": "the route", "checks": ["it answers"], "to": "hal", "after": ["db"], "subagents": True},
         {"part": "ui", "objective": "the page", "checks": ["it shows"], "to": "ann", "after": ["api"]}]


@here_only
def test_each_part_is_typed_once_to_its_holder_when_its_turn_comes_and_waits_when_the_whole_is_changed(team, monkeypatch, capsys):  # noqa: F811
    def life(daemons):
        whole = goal(team, "bob", "do it all")
        team.until(lambda: team.handed("bob", f"Collab goal {whole}"), "the whole before bob")
        assert split(team, "bob", whole, PARTS, monkeypatch) == 0, said(capsys)
        told, part = said(capsys), ids(team)
        assert "in 3 parts" in told and f"db: {part['db']} made, for ann" in told and "for hal · held" in told
        team.until(lambda: team.handed("ann", f"Collab goal {part['db']}"), "the first part before ann")
        team.pass_time(daemons, 600, 30)
        assert not team.handed("hal", part["api"]) and not team.handed("ann", part["ui"]), "typed before its turn"
        finish(team, part["db"], "ann", "hal")
        team.until(lambda: team.handed("hal", f"Collab goal {part['api']}"), "the second part before hal")
        [line] = team.handed("hal", part["api"])
        assert f'from "bob", cut from goal {whole}. ' in line and "settled from" not in line and "collab intake" not in line
        assert f"It is a part of goal {whole}, and is reported by itself" in line and G.MAY_DELEGATE in line and '"the route"' in line
        # THE WHOLE GETS OTHER WORDS while the third waits: it goes on waiting, whatever it waited for before.
        made = team.rows(f"SELECT intake_id FROM intake_goals WHERE goal_id='{whole}'")[0][0]
        from collab.client import intake
        intake.change(team.profiles["ann"], made, "please do it all, and well")
        intake.claim(team.profiles["hal"], made)
        intake.ready(team.profiles["hal"], made, "do it all well", ["c"])
        assert goal_cli.run(SimpleNamespace(goal_action="set", intake=made, to="", json=False), team.profiles["hal"]) == 0, said(capsys)
        finish(team, part["api"], "hal", "bob")
        team.pass_time(daemons, 600, 30)
        assert not team.handed("ann", part["ui"]), "typed from words that are gone"
        parts = [PARTS[0], PARTS[1], {**PARTS[2], "objective": "the page, and well"}]
        assert split(team, "bob", whole, parts, monkeypatch) == 0, said(capsys)
        team.until(lambda: team.handed("ann", f"Collab goal {part['ui']}"), "the third part before ann")
        assert '"the page, and well"' in team.handed("ann", part["ui"])[0]
        team.pass_time(daemons, 600, 30)
        assert [len(team.handed(w, f"Collab goal {part[k]}")) for w, k in (("ann", "db"), ("hal", "api"), ("ann", "ui"))] == [1, 1, 1]
        # EACH RECEIVED UNDER ITS OWN ID, by the daemon that has it, and nothing under the whole's from ann or hal.
        stored = {(g, who) for g, who in team.rows(
            "SELECT json_extract(payload, '$.body.op.body.goal_id'), json_extract(payload, '$.body.issuer') FROM events WHERE"
            f" kind='{KIND_OP}' AND json_extract(payload, '$.body.op.kind')='goal.ack' AND"
            " json_extract(payload, '$.body.op.body.stage')='stored'")}
        assert {(part[k], team.people[w].id) for k, w in (("db", "ann"), ("api", "hal"), ("ui", "ann"))} <= stored
        assert {who for g, who in stored if g == whole} == {team.people["bob"].id}
        # WHERE ITS PERSON LOOKS.
        assert goal_cli.run(SimpleNamespace(goal_action="show", goal_id=whole, json=False), team.profiles["bob"]) == 0
        shown = said(capsys)
        assert "2 of 3 parts verified" in shown and f"ui: {part['ui']} · active" in shown and "ann" in shown
        assert goal_cli.run(SimpleNamespace(goal_action="show", goal_id=part["ui"], json=False), team.profiles["bob"]) == 0
        assert f"part «ui» of goal {whole}, cut from its revision 2" in said(capsys)

    team.live_with(life, 400)


@here_only
def test_a_holder_whose_goal_somebody_else_split_is_told_once_and_one_who_did_it_is_not(team, monkeypatch, capsys):  # noqa: F811
    kept = {}

    def life(daemons):
        kept["a"], kept["b"] = goal(team, "bob", "do A"), goal(team, "bob", "do B")
        team.until(lambda: len(team.handed("bob", "Collab goal")) == 2, "both before bob")
        # HAL handled the request, and splits what bob holds; bob splits the other himself.
        for who, whole in (("hal", kept["a"]), ("bob", kept["b"])):
            assert split(team, who, whole, [{**p, "to": "ann"} for p in PARTS[:2]], monkeypatch) == 0, said(capsys)
        team.until(lambda: team.lines("bob", "Collab check: "), "the word before bob")
        team.pass_time(daemons, 600, 30)

    team.live_with(life, 300)
    [line] = team.lines("bob", "Collab check: ")
    assert f'Collab check: "hal" split goal {kept["a"]}, which you hold, into parts' in line and "you report it when every part" in line


@here_only
def test_a_holder_whose_goal_was_cancelled_is_told_once_to_stop(team):  # noqa: F811
    """A cancel reached the holder's store and never the holder: the agent worked on to the end of what nobody wanted
    (review R26-2). Not told: whoever cancelled it, one that had reported it, and one that was never given it."""
    kept = {}

    def life(daemons):
        kept["a"], kept["b"], kept["c"] = (goal(team, "bob", f"do {x}") for x in "ABC")
        kept["d"] = goal(team, "bob", "after A", kept["a"])
        team.until(lambda: len(team.handed("bob", "Collab goal")) == 3, "three before bob, and not the one that waits")
        team.op("bob", "goal.complete", {"goal_id": kept["c"], "revision": 1, "evidence": [{"id": "e", "kind": "commit", "sha": "abc1234"}]})
        box = G.Deliveries(team.profiles["bob"].dir)
        team.until(lambda: box.done(kept["c"], 1), "the report noted at bob's")
        for who, which in (("bob", "b"), ("hal", "c"), ("hal", "d"), ("hal", "a")):
            team.op(who, "goal.cancel", {"goal_id": kept[which]}, expected_revision=1)
        team.until(lambda: team.lines("bob", "Collab check: "), "the word before bob")
        team.pass_time(daemons, 600, 30)

    team.live_with(life, 300)
    [line] = team.lines("bob", "Collab check: ")
    assert f'goal {kept["a"]}, which you were given, was cancelled by "hal". STOP WORK ON IT now' in line


@here_only
def test_a_part_that_waits_is_let_go_with_the_whole_and_whoever_waits_for_it_is_told(team, monkeypatch, capsys):  # noqa: F811
    """The cancel names the whole, which ann's daemon had never heard of: the part stayed «pending» there for good."""
    def life(daemons):
        whole = goal(team, "bob", "do it all")
        team.until(lambda: team.handed("bob", f"Collab goal {whole}"), "the whole before bob")
        assert split(team, "bob", whole, PARTS, monkeypatch) == 0, said(capsys)
        ui, box = ids(team)["ui"], G.Deliveries(team.profiles["ann"].dir)
        team.until(lambda: box.path.exists() and box.get(ui, 1), "the third part noted at ann's")
        assert box.get(ui, 1)["state"] == "pending"
        made = goal(team, "bob", "after the page", ui)
        team.op("bob", "goal.cancel", {"goal_id": whole}, expected_revision=1)
        team.until(lambda: box.get(ui, 1)["state"] == "cancelled", "the part let go")
        team.until(lambda: team.lines("hal", "Collab check: "), "the word before hal")
        assert any(f"cancelled goal {ui}, and goal {made}, which you set" in line for line in team.lines("hal", "Collab check: "))

    team.live_with(life, 300)


@here_only
def test_a_part_given_by_a_second_split_is_typed_to_whoever_was_named(team, monkeypatch, capsys):  # noqa: F811
    """A part that nobody held went on lying there, though the second split named somebody (review R25-4)."""
    kept = {}

    def life(daemons):
        kept["whole"] = whole = goal(team, "bob", "do it all")
        # AND GIVEN ON BY HAND, by an operation that does not say it is a part.
        parts = [{**PARTS[0], "to": "ann"}, {k: v for k, v in PARTS[1].items() if k not in ("to", "after")}]
        assert split(team, "bob", whole, parts, monkeypatch) == 0
        assert "with nobody: `collab goal give" in said(capsys)
        kept.update(ids(team))
        team.until(lambda: team.handed("ann", f"Collab goal {kept['db']}"), "the first before ann")
        from collab.client import intake
        made = team.rows(f"SELECT intake_id FROM intake_goals WHERE goal_id='{whole}'")[0][0]
        intake.change(team.profiles["ann"], made, "please do it all, and well")
        intake.claim(team.profiles["hal"], made)
        intake.ready(team.profiles["hal"], made, "do it all well", ["c"])
        assert goal_cli.run(SimpleNamespace(goal_action="set", intake=made, to="", json=False), team.profiles["hal"]) == 0
        said(capsys)
        assert split(team, "bob", whole, [{**parts[0], "to": "hal"}, {**parts[1], "to": "hal"}], monkeypatch) == 1
        told = said(capsys)
        assert f"part db ({kept['db']}) is held by" in told and f"release {whole}" not in told and f"{whole} is still held" not in told
        assert team.rows("SELECT MAX(parent_revision) FROM goal_parts") == [(1,)], "all of it, or none"
        assert split(team, "bob", whole, [parts[0], {**parts[1], "to": "hal"}], monkeypatch) == 0
        told = said(capsys)
        assert f"db: {kept['db']} kept as it was, for ann" in told
        assert f"api: {kept['api']} given on, for hal" in told
        team.until(lambda: team.handed("hal", f"Collab goal {kept['api']}"), "the second before hal")
        team.op("ann", "goal.release", {"goal_id": kept["db"], "revision": 1})
        assert goal_cli.run(SimpleNamespace(goal_action="give", goal_id=kept["db"], to="bob", reason="", json=False), team.profiles["hal"]) == 0
        team.until(lambda: team.handed("bob", f"Collab goal {kept['db']}"), "the first before bob")
        assert f'from "hal", cut from goal {whole}. ' in team.handed("bob", f"Collab goal {kept['db']}")[0]
        team.pass_time(daemons, 300, 30)
    team.live_with(life, 300)
    [line] = team.handed("hal", f"Collab goal {kept['api']}")
    assert "replaces any earlier" not in line and team.handed("hal", kept["db"]) == []


# --- the command's own check, before anything is sent ---------------------------------------------

@pytest.mark.parametrize("raw,wrong", [
    ("no", "no JSON list"), ("{}", "a JSON list of 2 to 16"), ("[1, 2]", "part 1 is no object"), (json.dumps([PARTS[0]]), "2 to 16"),
    (json.dumps([PARTS[0], {**PARTS[1], "checks": []}]), "part api has no checks"),
    (json.dumps([PARTS[0], {**PARTS[1], "check": ["x"]}]), "part api has a word that is not known: check"),
    (json.dumps([PARTS[0], {**PARTS[1], "to": "nobody"}]), "part api: no participant called 'nobody'"),
    (json.dumps([PARTS[0], {**PARTS[1], "after": "db"}]), "part api: after is a list"), ("[" * 100_000, "no JSON list"),
    (" " * (goal_cli.MAX_PARTS_FILE + 1), "over 512 KiB")])
def test_a_file_that_is_wrong_says_which_part_and_what(monkeypatch, tmp_path, raw, wrong):
    monkeypatch.setattr("sys.stdin", io.StringIO(raw))
    profile = SimpleNamespace(dir=tmp_path, session_id="s")
    with pytest.raises(goal_cli._Said) as refused:
        goal_cli._parts("-", profile, {"p_a": "ann", "p_h": "hal"})
    assert wrong in str(refused.value)
    with pytest.raises(goal_cli._Said, match="cannot read the parts from"):
        goal_cli._parts(str(tmp_path / "not there"), profile, {})


# --- a peer's hub, and its words -------------------------------------------------------------------

def event(*parts, **outcome):
    return Envelope(kind=KIND_OP, sender="hal", sender_id="p_hal", seq=9, body={
        "op": {"kind": "goal.split", "op_id": "op_1", "body": {"goal_id": "g_w"}}, "issuer": "p_hal",
        "outcome": {"result": "split", "goal_id": "g_w", "revision": 1, "parts": list(parts), **outcome}})


def test_only_what_has_the_shape_of_a_part_is_taken_for_one():
    good = {"part": "a", "goal_id": "g_1", "revision": 1, "to": "p_me", "did": "made"}
    kinds = [one.body["op"]["kind"] for one in G.of_a_split(event(good, {**good, "did": "changed"}, {**good, "did": "cancelled"}))]
    assert kinds == ["goal.revise", "goal.revise", "goal.cancel"]
    for bad in ({**good, "goal_id": "../x"}, {**good, "goal_id": 7}, {**good, "revision": "1"}, {**good, "did": "kept"},
                {**good, "did": "run this"}, {**good, "to": ""}, {**good, "to": 3}, "x", None):
        assert G.of_a_split(event(bad)) == [], bad
    assert G.of_a_split(event(good, result="conflict")) == [] and len(G.of_a_split(event(*[good] * 99))) == 64
    gone = event({**good, "did": "cancelled"}, good, result="cancelled")
    gone.body["op"]["kind"] = "goal.cancel"
    assert [(one.body["op"]["kind"], one.body["outcome"]["goal_id"]) for one in G.of_a_split(gone)] == [("goal.cancel", "g_1")]
    assert "split" not in op_line(gone.body)


def test_everybody_reads_how_many_parts_and_the_panel_how_many_are_verified():
    line = op_line(event({"did": "made"}, {"did": "kept"}, {"did": "cancelled"}).body)
    assert "goal.split g_w r1 · split into 2 parts" in line

    def drawn(parts):
        ctx = P.Context(snapshot={"goal": {"id": "g_w", "objective": "all", "parts": parts}}, events=[], me_id="p", me_name="x", now=0.0)
        return " | ".join(text for text, _ in P.render("goal", ctx, 200, 20))
    assert "3 of 5 parts verified" in drawn({"verified": 3, "of": 5})
    assert "parts verified" not in drawn(None) + drawn({"verified": "3", "of": 5}) + drawn([])


def test_a_part_is_asked_about_before_it_is_typed_though_it_waited_for_nothing_when_it_came(tmp_path, monkeypatch):
    """It lies here while its session is paused, and its whole is given other words."""
    box = G.Deliveries(tmp_path)
    common = dict(revision=1, handle="t", generation=1, seq=5, issuer="p", intake={"id": "in_1"}, objective="x", checks=["c"])
    box.note(goal_id="g_1", part={"of": "g_w", "did": "made"}, **common)
    box.note(goal_id="g_2", **common)
    asked, record = [], {"revision": 1, "waits_for": [{"goal": "g_w", "why": "parent_moved", "state": "active"}]}
    monkeypatch.setattr(G, "_record", lambda profile, goal_id: asked.append(goal_id) or (record if goal_id == "g_1" else {"revision": 1}))
    waits = G.Waits(SimpleNamespace(dir=tmp_path))
    assert "which it is a part of and which was changed" in waits.why(box.get("g_1", 1)) and waits.why(box.get("g_2", 1)) == ""
    assert asked == ["g_1", "g_2"], "every goal is asked about right before it is typed"
    record["waits_for"] = []
    waits.look_again()
    assert waits.why(box.get("g_1", 1)) == ""


def test_the_cancel_of_a_whole_is_one_of_each_part_it_names_and_of_the_whole(tmp_path):
    """A part waiting here goes with its whole, whatever this machine then hears of it (review R25-6)."""
    box, common = G.Deliveries(tmp_path), dict(revision=1, handle="t", generation=1, seq=5, issuer="p", intake={"id": "in_1"}, objective="x", checks=["c"])
    for one in ("g_w", "g_1", "g_2"):
        box.note(goal_id=one, **common)
    body = {"op": {"kind": "goal.cancel", "op_id": "op_1", "body": {"goal_id": "g_w"}}, "issuer": "p_hal", "outcome": {
        "result": "cancelled", "goal_id": "g_w", "revision": 2, "parts": [{"goal_id": "g_1", "revision": 2, "did": "cancelled"},
                                                                         {"goal_id": "g_2", "revision": 2, "did": "made", "to": "p_me"}]}}
    env = Envelope(kind=KIND_OP, sender="hal", sender_id="p_hal", seq=9, body=body)
    G.from_event(SimpleNamespace(dir=tmp_path, participant_id="p_me"), env)
    assert [box.get(g, 1)["state"] for g in ("g_w", "g_1", "g_2")] == ["cancelled", "cancelled", "pending"]
    assert "goal.cancel g_w r2 · cancelled, and with it its parts g_1, g_2" in op_line(body)


def test_a_part_that_was_changed_says_that_it_replaces_what_was_there():
    def line(did):
        return G.brief_line({"goal_id": "g_1", "revision": 2, "intake": '{"id": "in_1"}', "brief": json.dumps(
            {"objective": "x", "acceptance": ["c"], "reassigned": True, "part": {"of": "g_w", "did": did}})}, "hal")
    assert "It replaces any earlier revision" in line("changed") and "replaces" not in line("made")


@here_only
def test_the_panel_shows_the_whole_and_not_whichever_part_moved_last(team, monkeypatch, capsys):  # noqa: F811
    """By the snapshot the hub serves and the viewer's own drawing."""
    import httpx

    from collab.client import dashboard as D
    from test_the_dashboard_shows_private_intake import _viewer

    def life(daemons):
        whole = goal(team, "bob", "do it all")
        assert split(team, "bob", whole, PARTS, monkeypatch) == 0, said(capsys)
        finish(team, ids(team)["db"], "ann", "hal")
        with httpx.Client(base_url=team.live["base"], timeout=10) as client:
            person = {"id": team.people["bob"].id, "name": "bob", "token": "bob-token"}
            viewer = _viewer({"client": client, "base": team.live["base"], "people": {"bob": person}}, "bob")
            drawn = " | ".join(text for text, _ in P.render("goal", D.context(viewer), 200, 20))
        assert f"GOAL {whole}" in drawn and "1 of 3 parts verified" in drawn, drawn

    team.live_with(life, 200)


def test_a_part_is_never_put_in_the_users_voice():
    """Given on by the user's own orchestrator it is still in the words of whoever cut the goal."""
    row = {"goal_id": "g_1", "revision": 2, "intake": '{"id": "in_1"}', "brief": json.dumps(
        {"objective": "x", "acceptance": ["c"], "reassigned": True, "part": {"of": "g_w", "did": "given"}})}
    assert G.brief_line(row, "ann", 'your user through their orchestrator "ann"', "make it so") == G.brief_line(row, "ann")


@here_only
def test_an_agent_at_work_on_a_part_that_a_second_split_drops_is_told_to_stop_as_by_a_cancel(team, monkeypatch, capsys):  # noqa: F811
    """The part is cancelled all the same, and by whichever operation: its agent went on with work that nobody wants.
    One that was never typed the part, and one that dropped its own, are told nothing."""
    kept = {}

    def life(daemons):
        whole = goal(team, "bob", "do it all")
        parts = [{**PARTS[0], "to": "ann"}, {"part": "ui", "objective": "the page", "checks": ["it shows"], "to": "hal"},
                 {"part": "own", "objective": "the rest", "checks": ["ok"], "to": "bob"},
                 {"part": "late", "objective": "the end", "checks": ["ok"], "to": "ann", "after": ["ui"]}]
        assert split(team, "bob", whole, parts, monkeypatch) == 0, said(capsys)
        kept.update(ids(team))
        for who, name in (("ann", "db"), ("hal", "ui"), ("bob", "own")):
            team.until(lambda: team.handed(who, f"Collab goal {kept[name]}"), f"{name} before {who}")
        from collab.client import intake
        made = team.rows(f"SELECT intake_id FROM intake_goals WHERE goal_id='{whole}'")[0][0]
        intake.change(team.profiles["ann"], made, "please do it otherwise")
        intake.claim(team.profiles["hal"], made)
        intake.ready(team.profiles["hal"], made, "do it otherwise", ["c"])
        assert goal_cli.run(SimpleNamespace(goal_action="set", intake=made, to="", json=False), team.profiles["hal"]) == 0
        assert split(team, "bob", whole, [parts[1], {"part": "new", "objective": "more", "checks": ["ok"]}], monkeypatch) == 0, said(capsys)
        team.pass_time(daemons, 300, 20)
    team.live_with(life, 300)
    told = {who: [line for line in team.lines(who, "STOP WORK ON IT")] for who in ("ann", "hal", "bob")}
    assert [len(told[who]) for who in ("ann", "hal", "bob")] == [1, 0, 0], told
    assert f'goal {kept["db"]}, which you were given, was cancelled by "bob"' in told["ann"][0]
