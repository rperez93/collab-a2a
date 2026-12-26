"""`collab dashboard --json` beside the roster: reviews, issues, disputes, requests, held goals (D4.8).

The faults looked for: a hub that did not answer read as «nothing is open»;
words that belong to somebody else in a script's output; the token sent to a
host that was refused.
"""
from __future__ import annotations

import json
import socket
import time
from types import SimpleNamespace

import pytest

from collab import remote_requests
from collab.client import light_http
from collab.client.dashboard_json import extra
from collab.client.goal_delivery import Deliveries
from test_a_thread_debate_becomes_a_dispute_somebody_decides import world  # noqa: F401 – fixture
from test_every_participant_has_one_reviewer import _op, team  # noqa: F401 – fixture
from test_the_dashboard_shows_who_reviews_whom import _finding, _through

HUB = ("reviews", "issues", "disputes")


def _profile(directory, **changed):
    directory.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(**{"dir": directory, "url": "http://hub.invalid", "token": "t", "session_id": "s_test",
                              "participant_id": "p_me", **changed})


def test_it_says_who_reviews_whom_and_what_is_open(team, tmp_path, monkeypatch):  # noqa: F811
    _through(monkeypatch, team.client, team.people["ann"]["token"])
    profile, bob = _profile(tmp_path), team.id("bob")
    nothing = extra(profile)
    assert nothing["reviews"] == {"available": True, "assignments": [], "more": False}
    assert nothing["issues"] == {"available": True, "rows": [], "more": False}
    assert team.assign(team.first).status_code == 200
    assert _finding(team, "far", bob).status_code == 200 and team.ask(team.first).status_code == 200
    assert _finding(team, "far", bob, "vanished", kind="recovery.attempt").status_code == 200
    found = extra(profile)
    assert found["reviews"]["assignments"] == [
        {"subject": bob, "reviewer": team.id(team.first), "coverage": "local", "counts": True}]
    assert sorted(found["issues"]["rows"], key=lambda r: r["condition"]) == [
        {"issue": "finding", "subject_kind": "participant", "subject": bob, "condition": "no_progress", "state": "asked"},
        {"issue": "recovery", "subject_kind": "participant", "subject": bob, "condition": "vanished", "state": "found"}]
    team.reviews(team.first, "off")
    assert extra(profile)["reviews"]["assignments"][0]["counts"] is False


def test_a_dispute_is_listed_for_whom_it_is_and_without_its_words(world, tmp_path, monkeypatch):  # noqa: F811
    dispute = world.open("ann").json()["operation"]["dispute"]
    judge = world.judge(dispute)
    for who in world.people:
        _through(monkeypatch, world.client, world.people[who]["token"])
        found = extra(_profile(tmp_path / who))["disputes"]
        if who not in ("ann", "bob", judge):
            assert found == {"available": True, "rows": [], "yours": []}
            continue
        (row,) = found["rows"]
        assert found["yours"] == ([dispute] if who == judge else [])
        assert row == {"id": dispute, "revision": 1, "yours": who == judge, "about": "thread", "goal": None,
                       "tie_breaker": world.id(judge), "parties": sorted([world.id("ann"), world.id("bob")])}
        assert "refunds" not in json.dumps(found)


def test_a_goals_dispute_gives_the_goals_id_and_not_what_it_says(tmp_path, monkeypatch):
    row = {"id": "p_1", "revision": 1, "yours": True, "about": "goal", "tie_breaker": "p_me", "parties": ["a", "b"],
           "proposed": {"objective": "SECRET"}, "goal": {"id": "g_1", "objective": "SECRET"}}
    monkeypatch.setattr(light_http, "get_json", lambda profile, path, **kw: {"disputes": [row]})
    found = extra(_profile(tmp_path))
    assert found["disputes"]["rows"][0]["goal"] == "g_1" and "SECRET" not in json.dumps(found)
    assert found["issues"]["available"] is False            # that answer is no list of issues


def test_what_waits_on_this_machine_is_listed_by_id(tmp_path):
    profile = _profile(tmp_path, url="")
    assert not list(tmp_path.iterdir()) and extra(profile)["remote_requests"] == {
        "available": True, "waiting": [], "more": 0}
    assert not list(tmp_path.iterdir()), "looking must not make a store"
    now = time.time()
    offer = remote_requests.make_offer(session_id="s_test", sender_id="p_codex", recipient_id="p_me", target="t",
                                       kind="goal", text="SECRET", now=now, ttl=600)
    remote_requests.Inbox(tmp_path).receive(offer, session_id="s_test", sender_id="p_codex", recipient_id="p_me",
                                            now=now, source_seq=1)
    box = Deliveries(tmp_path)
    with box._db() as db:
        columns = {r[1]: (r[2], r[3], r[4]) for r in db.execute("PRAGMA table_info(goals)")}
        row = {name: "" if kind == "TEXT" else 0 for name, (kind, needed, default) in columns.items()
               if needed and default is None}
        row |= {"goal_id": "g_1", "revision": 3, "state": "uncertain"}
        db.execute(f"INSERT INTO goals ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    found = extra(profile)
    (waiting,) = found["remote_requests"]["waiting"]
    assert set(waiting) == {"id", "sender_id", "kind", "expires_at"} and waiting["id"] == offer["id"]
    assert found["held_goals"] == {"available": True, "uncertain": [{"goal_id": "g_1", "revision": 3}],
                                   "unsupported": [], "held": [], "waiting": []}
    assert "SECRET" not in json.dumps(found)


# --- no answer is not «none» ------------------------------------------------------------------

@pytest.mark.parametrize("answer", [None, [], {}, {"assignments": [], "issues": "x", "disputes": [7]},
                                    {"assignments": [{}], "issues": [], "disputes": {}}])
def test_an_answer_of_the_wrong_shape_is_no_answer(answer, tmp_path, monkeypatch):
    monkeypatch.setattr(light_http, "get_json", lambda *a, **kw: answer)
    found = extra(_profile(tmp_path))
    for name in HUB:
        assert set(found[name]) == {"available", "error"} and found[name]["available"] is False, found[name]
    assert found["held_goals"]["available"] is True


def test_a_damaged_store_is_not_an_empty_one(tmp_path):
    (tmp_path / "goal-deliveries.db").write_bytes(b"not a database, " * 200)
    held = extra(_profile(tmp_path, url=""))["held_goals"]
    assert held == {"available": False, "error": "cannot read the held goals (DatabaseError)"}


def test_a_hub_without_the_lists_says_so_and_each_is_asked(tmp_path, monkeypatch):
    asked = []

    def get(profile, path, **kw):
        asked.append((path, kw["checked"]))
        raise light_http.LightError("failed (404)", 404)
    monkeypatch.setattr(light_http, "get_json", get)
    found = extra(_profile(tmp_path))
    assert {found[n]["error"] for n in HUB} == {"this hub has no such list"}
    assert asked == [("/ext/collab/v1/review", False), ("/ext/collab/v1/disputes", True)]


def test_a_real_hub_is_read_and_another_sessions_never_gets_the_token(live_server, tmp_path, monkeypatch):
    person = live_server["store"].add_participant("ann", "ann-token", meta={"orchestration": 1})
    live_server["store"].set_policy("shared", set_by="test")
    sent, real = [], light_http._get
    monkeypatch.setattr(light_http, "_get", lambda profile, path, **kw: (sent.append(kw["token"]),
                                                                       real(profile, path, **kw))[1])
    mine = {"url": live_server["base"], "token": "ann-token", "participant_id": person.id}
    found = extra(_profile(tmp_path / "a", **mine))
    assert all(found[n]["available"] for n in HUB), found
    assert sent.count("ann-token") == 2 and sent[0] is None
    sent.clear()
    found = extra(_profile(tmp_path / "b", **{**mine, "session_id": "s_other"}))
    assert not any(found[n]["available"] for n in HUB) and set(sent) == {None}, sent


def test_a_hub_that_accepts_and_never_answers_costs_one_deadline(tmp_path, monkeypatch):
    from collab.client import dashboard_json
    monkeypatch.setattr(dashboard_json, "DEADLINE", 0.6)
    with socket.create_server(("127.0.0.1", 0)) as silent:
        profile = _profile(tmp_path, url=f"http://127.0.0.1:{silent.getsockname()[1]}")
        began, cpu = time.monotonic(), time.process_time()
        found = extra(profile)
        took, spent = time.monotonic() - began, time.process_time() - cpu
    assert not any(found[n]["available"] for n in HUB) and found["disputes"]["error"] == found["issues"]["error"]
    assert took < 1.1 and spent < 0.5, (took, spent)         # one deadline and not two
