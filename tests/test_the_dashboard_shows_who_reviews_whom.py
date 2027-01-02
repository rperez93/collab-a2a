"""D4.8: who reviews whom, who is left out, the open issues, and the disputes one may see.

All of it is the hub's to say (`GET /review`, `GET /disputes`), read by the poll
that asks it for private intake. The first cases run that poll against the REAL
hub, step by step. The faults looked for: an issue that stays open after it
ended; a self-review drawn as a review; a reviewer that has stopped drawn as
cover; an empty screen where nobody is looking; a dispute, or its words, shown to
somebody it is not for.
"""
from __future__ import annotations

import json
import time

import pytest

from collab.client import dashboard as D
from collab.client import light_http
from collab.client import panels as P
from collab.client import tui as T
from collab.client.panels import work
from test_a_conversation_is_what_was_said_and_done import GOAL, ROSTER, ctx_of, op
from test_a_thread_debate_becomes_a_dispute_somebody_decides import world  # noqa: F401 – fixture
from test_every_participant_has_one_reviewer import _h, _op, team  # noqa: F401 – fixture
from test_the_dashboard_answers_the_five_questions import HERE, FakeModel, _settle


def _through(monkeypatch, client, token):
    """The dashboard's own reader, over the test's hub, as one participant."""
    def get(profile, path, **kw):
        answer = client.get(path, headers=_h(token))
        if answer.status_code != 200:
            raise light_http.LightError(answer.text, answer.status_code)
        return answer.json()
    monkeypatch.setattr(light_http, "get_json", get)


def _poll(viewer):
    viewer.dash.intakes_at = float("-inf")
    D.poll_intakes(viewer)
    _settle(viewer)
    viewer.dash.intakes_at = time.monotonic() + 3600
    return viewer.dash


def _finding(team, who, subject, condition="no_progress", evidence=1, kind="review.finding", **extra):
    return team.send(who, _op(kind, {"subject": subject, "condition": condition, "evidence_revision": evidence, **extra}))


def test_the_poll_follows_the_hub_step_by_step(team, tmp_path, monkeypatch):  # noqa: F811
    viewer = _viewer(tmp_path)
    _through(monkeypatch, team.client, team.people["ann"]["token"])
    bob, far = team.id("bob"), team.id("far")
    assert _poll(viewer).reviews == {"none": True}
    for named, subject in ((team.first, bob), ("far", far)):
        assert team.assign(named, subject=subject).status_code == 200
    seen = _poll(viewer).reviews
    assert seen["assigned"] == {bob: {"reviewer": team.id(team.first), "coverage": "local", "counts": True},
                                far: {"reviewer": far, "coverage": "self-review", "counts": True}} and "open" not in seen
    assert _finding(team, "far", bob).status_code == 200
    assert _finding(team, "far", bob, "vanished", kind="recovery.attempt").status_code == 200
    assert _poll(viewer).reviews["open"] == 2
    assert team.ask(team.first).status_code == 200
    seen = {(r["issue"], r["condition"]): r["state"] for r in _poll(viewer).reviews["issues"]}
    assert seen == {("finding", "no_progress"): "asked", ("recovery", "vanished"): "found"}
    for issue, condition in (("finding", "no_progress"), ("recovery", "vanished")):
        assert _finding(team, team.first, bob, condition, kind="review.resolve", issue=issue).status_code == 200
    # A goal that is cancelled ends every issue about it, with no word of the issues.
    assert team.send("bob", _op("goal.set", {"goal_id": "g_1", "objective": "x"},
                                target={"participant": bob})).status_code == 200
    goal = team.client.get("/ext/collab/v1/goals/g_1", headers=_h(team.people["far"]["token"])).json()["goal"]
    assert _finding(team, team.first, "g_1", evidence=goal["evidence_seq"]).status_code == 200
    seen = _poll(viewer).reviews
    assert seen["open"] == 1 and seen["issues"][0]["subject_kind"] == "goal"
    assert any(line.startswith("  goal g_1 no_progress") for line in _panel(viewer, "health"))
    done = team.send("bob", _op("goal.cancel", {"goal_id": "g_1", "reason": "over"}, expected_revision=1))
    assert done.status_code == 200, done.text
    last = _poll(viewer).reviews
    assert "open" not in last and _poll(viewer).reviews is last, "the same answer must not repaint the frame"


def test_a_reviewer_that_turns_its_reviews_off_is_no_longer_cover(team, tmp_path, monkeypatch):  # noqa: F811
    """The assignment stands in the hub until another is confirmed. Drawn as it was, a subject
    nobody looks at any more read as looked after."""
    viewer = _viewer(tmp_path, [{"id": team.id(n), "name": n, "connected": True} for n in ("bob", team.first)])
    _through(monkeypatch, team.client, team.people["ann"]["token"])
    _holding(monkeypatch, team.id("bob"))
    assert team.assign(team.first).status_code == 200
    _poll(viewer)
    assert f"reviewed by {team.first}" in "\n".join(_panel(viewer, "team"))
    team.reviews(team.first, "off")
    _poll(viewer)
    lines = _panel(viewer, "team")
    assert lines[0].startswith("nobody reviews: bob") and f"reviewed by {team.first} (not reviewing now)" in "\n".join(lines)


def _holding(monkeypatch, *who):
    monkeypatch.setattr(work, "goals", lambda ctx: {f"g_{one}": work.Goal(f"g_{one}", holder=one) for one in who})


def _viewer(tmp_path, people=None):
    model = FakeModel(tmp_path / "me")
    if people is not None:
        model.snapshot["participants"] = people
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.local_machine = HERE
    viewer.dash.station_at = viewer.dash.intakes_at = viewer.dash.goals_at = time.monotonic() + 3600
    return viewer


def _panel(viewer, name, width=300, height=30) -> list[str]:
    return [text for text, _ in P.render(name, D.context(viewer), width, height)]


def _assigned(**rows):
    return {"assigned": {s: {"reviewer": r, "coverage": c, "counts": r != "p_dana"} for s, (r, c) in rows.items()}}


def test_the_team_panel_says_who_reviews_each_and_whom_nobody_does(tmp_path, monkeypatch):
    viewer = _viewer(tmp_path)
    _holding(monkeypatch, "p_codex", "p_me", "p_dana", "p_friday")
    viewer.dash.reviews = _assigned(p_codex=("p_me", "local"), p_me=("p_me", "self-review"),
                                    p_dana=("p_friday", "cross-machine"))
    lines = _panel(viewer, "team")
    assert lines[0] == "nobody reviews: friday"
    text = "\n".join(lines)
    assert "reviewed by claude-1" in text and "reviewed by friday (from another machine)" in text
    assert "watches itself, nobody else does" in text and "reviewed by claude-1 (you)" not in text
    assert "    reviewed by claude-1" in lines, "at its usual width the end of the figures is cut off"
    for height in (3, 5, 9, 11):
        small = _panel(viewer, "team", height=height)
        assert len(small) <= height and small[0] == lines[0], small
    narrow = _panel(viewer, "team", width=24, height=16)        # the panel at 80x24
    assert "    reviewed by claude-1" in narrow and narrow[0] == "nobody reviews: friday", narrow


def test_only_whoever_holds_a_goal_that_is_not_over_is_named_as_reviewed_by_nobody():
    """A person had started a team a minute ago, and their own name stood there in yellow: a review looks at goals, and they held none."""
    given = op("goal.set", {"objective": "ship it"}, target="p_cod", outcome={**GOAL, "result": "committed"}, seq=1)
    ended = op("goal.verify", GOAL, outcome={**GOAL, "result": "verified"}, seq=2)

    def first(*events, counts=False):
        ctx = ctx_of(*events, roster=[{**person, "connected": True} for person in ROSTER])
        ctx.reviews = {"assigned": {"p_cla": {"reviewer": "p_me", "coverage": "local", "counts": True},
                                    "p_cod": {"reviewer": "p_cla", "coverage": "local", "counts": counts}}}
        return P.render("team", ctx, 60, 20)[0]
    assert first(given) == ("nobody reviews: codex-1", "warn"), "and ann, who has no reviewer and holds nothing, is not"
    for quiet in (first(), first(given, ended), first(given, counts=True)):
        assert "nobody reviews" not in quiet[0], quiet


def test_an_assignment_whose_reviewer_is_away_or_gone_is_not_drawn_as_cover(tmp_path, monkeypatch):
    viewer = _viewer(tmp_path)
    _holding(monkeypatch, "p_codex", "p_me", "p_friday", "p_dana")
    viewer.dash.reviews = _assigned(p_codex=("p_dana", "local"), p_me=("p_removed", "local"))
    text = "\n".join(_panel(viewer, "team"))
    assert "reviewed by dana (OFFLINE)" in text                     # dana is not connected
    assert text.splitlines()[0] == "nobody reviews: claude-1, codex-1, friday" and "p_removed" not in text, "and not dana, who is away"
    # A list the hub cut cannot say who is missing from it.
    viewer.dash.reviews = {**viewer.dash.reviews, "more_assigned": True}
    assert "nobody reviews" not in "\n".join(_panel(viewer, "team"))


def test_a_session_that_does_not_review_is_not_drawn_as_one_full_of_gaps(tmp_path):
    viewer = _viewer(tmp_path)
    for panel in ("team", "health", "needs_you"):
        said = "\n".join(_panel(viewer, panel))
        assert "review" not in said and "open issues" not in said and "dispute" not in said, said


def test_the_panel_says_when_nobody_is_assigned_instead_of_drawing_nothing(tmp_path):
    """No reviewer and no issue drawn reads as «all is well» where nobody is looking."""
    viewer = _viewer(tmp_path)
    viewer.dash.reviews = {"none": True}
    assert "reviews: nobody is assigned any" in _panel(viewer, "health", width=38)
    viewer.dash.reviews = _assigned(p_codex=("p_me", "local"))
    assert not any("nobody is assigned" in line for line in _panel(viewer, "health"))


def _reviewing(viewer, **said):
    viewer.model.status = {**(viewer.model.status or {}), "review": {
        "every": 60.0, "began_at": time.time() - 20, "reviewed_at": None, "complete": True, "due_at": time.time() + 40,
        "reviewing": {}, "found": 0, "waiting": 0, **said}}
    return [line for line in _panel(viewer, "health", width=38) if line.startswith("reviews")]


def test_health_says_when_this_machine_last_looked_and_how_often(tmp_path):
    """The plan's «review timing» (D4.8) was in `collab status` alone: the dashboard drew who reviews
    whom, and a loop that had stopped looked like one that found nothing."""
    viewer = _viewer(tmp_path)
    last = time.time() - 20
    at = time.strftime("%H:%M:%S", time.localtime(last))
    assert _reviewing(viewer, began_at=last) == [f"reviews: looked {at}, every 60 s"]
    assert _reviewing(viewer, began_at=None, complete=None) == ["reviews: no look yet, every 60 s"]
    assert _reviewing(viewer, every=0) == ["reviews: off on this machine"]
    assert _reviewing(viewer, began_at=time.time() - 140)[0].startswith("reviews: looked"), "one look missed is not late"
    assert _reviewing(viewer, began_at=time.time() - 160)[0].startswith("reviews LATE: looked")
    _reviewing(viewer, complete=False)
    assert "did not see everything" in "\n".join(_panel(viewer, "health"))
    # Every one of these is a file's word: a wrong shape draws nothing false and ends no frame.
    for wrong in ({"every": "60"}, {"every": True}, {"began_at": "x"}, {"began_at": float("inf")}, {"began_at": -1}):
        assert not any("looked" in line for line in _reviewing(viewer, **wrong)), wrong
    assert _reviewing(viewer, every=10 ** 400) == [] == _reviewing(viewer, every=float("inf"))
    assert _reviewing(viewer), "the daemon runs, or the next line proves nothing"
    viewer.model.state = lambda: "stopped"
    assert _reviewing(viewer) == [], "a daemon that does not run reviews nobody, however fresh its file"


def test_a_new_look_is_drawn_and_the_same_one_written_again_builds_no_frame():
    """`due_at` is worked out at each write, every three seconds, and never comes out the same."""
    said = {"every": 60.0, "began_at": 1000.0, "complete": True, "due_at": 1060.0}
    key = D._status_key({"review": said})
    assert D._status_key({"review": {**said, "due_at": 1060.002, "waiting": 1}}) == key
    assert D._status_key({"review": {**said, "began_at": 1060.0}}) != key


def test_health_names_the_newest_issues_and_counts_the_rest(tmp_path):
    viewer = _viewer(tmp_path)
    viewer.dash.reviews = {"issues": [
        {"issue": "finding", "subject_kind": "participant", "subject": "p_codex", "condition": "no_progress",
         "state": "asked"},
        {"issue": "recovery", "subject_kind": "goal", "subject": "g_1\x1b[2J", "condition": "vanished", "state": "found"}],
        "open": 5}
    lines = _panel(viewer, "health")
    at = lines.index("open issues: 5, the newest:")
    assert lines[at + 1] == "  codex-1 no_progress (asked)", lines
    assert lines[at + 2].startswith("  goal g_1") and lines[at + 2].endswith("vanished (unreachable)"), lines
    assert "\x1b" not in "".join(lines)
    viewer.dash.reviews["more_open"] = True
    assert "open issues: 5+, the newest:" in _panel(viewer, "health")


# --- disputes: the hub's list, for whom it serves it ------------------------------------------

def test_a_dispute_is_asked_of_the_one_who_decides_and_its_words_are_not_kept(world, tmp_path, monkeypatch):  # noqa: F811
    """The hub answers each reader with what that reader may see: the parties, the one to decide,
    and nobody else. What the poll keeps has no word of the question, the options or the goal."""
    opened = world.open("ann")
    assert opened.status_code == 200, opened.text
    dispute = opened.json()["operation"]["dispute"]
    judge = world.judge(dispute)
    other = "dan" if judge == "cal" else "cal"
    seen = {}
    for who in ("ann", judge, other):
        viewer = _viewer(tmp_path / who, [{"id": world.id(n), "name": n, "connected": True} for n in world.people])
        _through(monkeypatch, world.client, world.people[who]["token"])
        _poll(viewer)
        seen[who] = ("\n".join(_panel(viewer, "needs_you")), "\n".join(_panel(viewer, "health")))
        if who == judge:
            narrow = "\n".join(_panel(viewer, "needs_you", width=80))
        assert "refunds" not in json.dumps(viewer.dash.disputes) + "".join(seen[who]), who
    needs, health = seen[judge]
    # The commands that settle it, whole and not cut off at this width: they are copied from the line.
    assert f"yours to decide · collab decide {dispute} · collab dispute list" in narrow, narrow
    assert "about a chat thread, between " in needs, needs
    assert "ann" in needs and "bob" in needs and "1 yours to decide" in health
    needs, health = seen["ann"]
    assert "dispute" not in needs and "disputes: 1 you may see" in health and "yours" not in health
    assert "dispute" not in seen[other][0] + seen[other][1], "neither a party nor the one to decide"


@pytest.mark.parametrize("status, kept", [(404, False), (503, True), (0, True)])
def test_a_hub_without_the_lists_draws_none_and_one_that_fails_keeps_the_last(tmp_path, monkeypatch, status, kept):
    viewer = _viewer(tmp_path)
    viewer.dash.reviews = _assigned(p_codex=("p_me", "local"))
    viewer.dash.disputes = {"rows": [{"id": "dp_1", "yours": True, "parties": []}], "open": 1}

    def answer(profile, path, **kw):
        if path.endswith(("/disputes", "/review")):
            raise light_http.LightError("no", status)
        return {"intakes": []}
    monkeypatch.setattr(light_http, "get_json", answer)
    _poll(viewer)
    assert bool(viewer.dash.disputes) is kept and bool(viewer.dash.reviews) is kept


@pytest.mark.parametrize("junk", [None, 7, "x", [], {"assignments": 5, "issues": {}, "more": []},
                                  {"assignments": [None, {"subject": 3}], "issues": ["x", {}]}])
def test_a_malformed_list_draws_nothing_and_ends_no_poll(tmp_path, monkeypatch, junk):
    viewer = _viewer(tmp_path)
    monkeypatch.setattr(light_http, "get_json", lambda profile, path, **kw: junk if path.endswith("/review") else {
        "intakes": [], "disputes": [{"id": "dp_1", "yours": True}]})
    _poll(viewer)
    assert not viewer.dash.reviews.get("assigned") and not viewer.dash.reviews.get("open")
    assert viewer.dash.disputes["open"] == 1, "the next list was still read"
    _panel(viewer, "team"), _panel(viewer, "health")


def test_an_offer_of_help_about_a_stall_is_not_counted_as_another_one(monkeypatch):
    from types import SimpleNamespace
    from collab.client import dashboard, light_http
    stall = {"issue": "finding", "subject_kind": "goal", "subject": "g_1", "condition": "no_evidence", "state": "asked"}
    monkeypatch.setattr(light_http, "get_json", lambda *a, **kw: {"assignments": [], "issues": [{**stall, "condition": "help.no_evidence"}, stall], "more": {}})
    found = dashboard._listed_reviews(SimpleNamespace())
    assert found["open"] == 1 and [row["condition"] for row in found["issues"]] == ["no_evidence"]
