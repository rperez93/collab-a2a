"""An edit of a task's words that lost to another change is kept, as a goal's is (S2.3).

«Versioned goals with client-supplied revisions; proposals on conflict; same
for tasks.» For a task only the first third was true: a stale change was
refused, whatever it was, and whoever now did the work never learned that
somebody had written down what it was about. Held here, through the real
routes: the words are kept and seen by the two they concern and only while
those are in the task's room; one of the two takes them, once; everything that
is not the words is refused as before; and the bound and the older client are
the goals' own.
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from collab.protocol import KIND_TASK

TASKS = "/ext/collab/v1/tasks"
LATE = "carols late words zq9"


def _headers(who) -> dict[str, str]:
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
            "Authorization": f"Bearer {who['token']}"}


def _join(client, session, name: str, hello=None) -> dict:
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": name, "hello": {"orchestration": 1} if hello is None else hello})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture()
def team(client, session):
    session["store"].set_policy("shared", set_by="test")
    return {**{name: _join(client, session, name) for name in ("bob", "carol", "dave")},
            "olde": _join(client, session, "olde", hello={}), "store": session["store"],
            "hub": session["app"].state.hub}


def _act(client, who, action, **body):
    return client.post(TASKS, headers=_headers(who), json={"action": action, **body})


def _done(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()["task"]


def _claimed(client, team, by="bob", holder="dave", **body) -> tuple[str, float]:
    """A task `by` proposed and `holder` claimed: its id, and the revision before the claim."""
    task = _done(_act(client, team[by], "propose", title="ship it", detail="as agreed", **body))
    _done(_act(client, team[holder], "claim", id=task["id"]))
    return task["id"], task["updated_at"]


def _late(client, who, task_id, revision, **said):
    return _act(client, who, "update", id=task_id, revision=revision, **(said or {"detail": LATE}))


def _kept(response) -> str:
    assert response.status_code == 409 and "stale_revision" in response.json()["detail"], response.text
    return response.json()["proposal_id"]


def _board(client, who, task_id) -> dict:
    return next((t for t in client.get(TASKS, headers=_headers(who)).json()["tasks"] if t["id"] == task_id), {})


def _rows(team) -> int:
    return team["store"]._db.execute("SELECT COUNT(*) FROM proposals").fetchone()[0]


def _everything(client, who) -> str:
    """What this one can read by the routes that carry tasks, events or proposals."""
    return "".join(client.get(f"/ext/collab/v1/{path}", headers=_headers(who)).text for path in (
        "tasks", "snapshot", "participants", "history?limit=500", "replay?after=0", "ops/feed?after=0",
        "memory/timeline", "memory/summary", "projects", "review", "disputes"))


# --- 1: the words are kept, and who sees them -----------------------------------

def test_a_stale_edit_of_the_words_is_kept_and_not_applied(client, team):
    """The usual collision: bob writes what his task is about while dave claims it."""
    task_id, before = _claimed(client, team)
    kept = _kept(_late(client, team["bob"], task_id, before, title="ship it well", detail=LATE))
    for who, takes in (("bob", False), ("dave", True)):
        task = _board(client, team[who], task_id)
        assert (task["title"], task["detail"]) == ("ship it", "as agreed"), "the late words were applied"
        (one,) = task["proposals"]
        assert one["id"] == kept and one["words"] == {"title": "ship it well", "detail": LATE}
        assert one["by"] == "bob" and one["based_on"] == before and one["yours_to_take"] is takes, who
        shot = client.get("/ext/collab/v1/snapshot", headers=_headers(team[who])).json()
        assert [p["id"] for p in shot["proposals"]] == [kept], who


def test_it_is_shown_to_its_two_parties_and_not_to_the_rest_of_the_room(client, team):
    """As a goal's: a third member reads the task, and nothing of the words that lost."""
    task_id, before = _claimed(client, team)
    kept = _kept(_late(client, team["bob"], task_id, before))
    assert LATE in _everything(client, team["bob"]) and LATE in _everything(client, team["dave"])
    for who in ("carol", "olde"):
        said = _everything(client, team[who])
        assert task_id in said and LATE not in said and kept not in said, who


def test_the_other_party_is_told_once_and_by_ids_alone(client, team):
    """The notice goes to one participant and stays in their history for good:
    with the words in it, it would outlive a removal from the task's room."""
    task_id, before = _claimed(client, team)
    queues = {who: client.portal.call(team["hub"].subscribe, team[who]["id"]).queue
              for who in ("carol", "dave", "olde")}
    kept = _kept(_late(client, team["bob"], task_id, before))
    assert _kept(_late(client, team["bob"], task_id, before)) == kept, "one edit sent twice was kept twice"
    assert queues["carol"].empty() and queues["olde"].empty()
    (told,) = [queues["dave"].get_nowait() for _ in range(queues["dave"].qsize())]
    assert told.kind == KIND_TASK and told.to_id == team["dave"]["id"]
    assert told.body["action"] == "proposal" and told.body["proposal"] == kept
    assert LATE not in str(told.to_dict()) and kept in told.render_line() and task_id in told.render_line()
    assert _rows(team) == 1


def test_a_private_rooms_edit_leaves_with_the_membership(client, team):
    """The room's edge: outsiders read none of it, and a party taken out of the
    room can neither read the words, nor take them, nor end them."""
    client.post("/ext/collab/v1/rooms", headers=_headers(team["bob"]),
                json={"name": "secret", "private": True, "members": ["dave"]})
    task_id, before = _claimed(client, team, room="secret")
    kept = _kept(_late(client, team["bob"], task_id, before))
    assert LATE in _everything(client, team["dave"])
    for who in ("carol", "olde"):
        said = _everything(client, team[who])
        assert LATE not in said and kept not in said and task_id not in said, who
        assert _late(client, team[who], task_id, before).status_code == 404
    out = client.post("/ext/collab/v1/rooms/members", headers=_headers(team["bob"]),
                      json={"room": "secret", "remove": ["dave"]})
    assert out.status_code == 200, out.text
    assert LATE not in _everything(client, team["dave"])
    shot = client.get("/ext/collab/v1/snapshot", headers=_headers(team["dave"])).json()
    assert shot["proposals"] == []
    assert _act(client, team["dave"], "update", id=task_id, proposal=kept).status_code == 404
    assert client.delete(f"/ext/collab/v1/proposals/{kept}", headers=_headers(team["dave"])).status_code == 404
    assert _board(client, team["bob"], task_id)["proposals"][0]["id"] == kept, "it ended all the same"


def test_an_edit_that_loses_between_the_hubs_read_and_its_write_is_kept_too(client, team, monkeypatch):
    """It named no revision, and it is no less stale for that."""
    task = _done(_act(client, team["bob"], "propose", title="ship it"))
    write, store = team["store"].upsert_task, team["store"]

    def overtaken(task_id, **kw):
        monkeypatch.setattr(store, "upsert_task", write)
        _done(_act(client, team["dave"], "claim", id=task_id))
        return write(task_id, **kw)
    monkeypatch.setattr(store, "upsert_task", overtaken)
    lost = _act(client, team["bob"], "update", id=task["id"], detail=LATE)
    assert lost.status_code == 409, lost.text
    (one,) = _board(client, team["dave"], task["id"])["proposals"]
    assert one["id"] == lost.json()["proposal_id"] and one["words"] == {"detail": LATE}


def test_only_who_could_have_changed_the_words_has_an_edit_kept(client, team):
    """Anybody else's was never going to be applied, late or not."""
    task_id, before = _claimed(client, team)
    refused = _late(client, team["carol"], task_id, before)
    assert refused.status_code == 409 and "proposal_id" not in refused.json()
    assert _rows(team) == 0


# --- 2: who decides, and once -----------------------------------------------------

def test_a_party_who_may_change_the_words_takes_it_once(client, team):
    """The words and not the state; and the room hears of it as of any edit."""
    task_id, before = _claimed(client, team)
    _done(_act(client, team["dave"], "fail", id=task_id))
    kept = _kept(_late(client, team["bob"], task_id, before))
    taken = _done(_act(client, team["dave"], "update", id=task_id, proposal=kept))
    assert (taken["title"], taken["detail"]) == ("ship it", LATE)
    assert taken["state"] == "TASK_STATE_FAILED", "taking words up began the work again"
    at = team["store"].max_seq()
    for _ in range(2):
        again = _act(client, team["dave"], "update", id=task_id, proposal=kept)
        assert again.status_code == 404 and "unknown_proposal" in again.json()["detail"]
    replayed = _late(client, team["bob"], task_id, before)
    assert replayed.status_code == 409 and "proposal_id" not in replayed.json(), "words that stand were kept"
    assert _board(client, team["bob"], task_id)["updated_at"] == taken["updated_at"]
    assert team["store"].max_seq() == at and _rows(team) == 0


def test_eight_who_take_it_at_once_apply_it_once(client, team):
    task_id, before = _claimed(client, team)
    kept = _kept(_late(client, team["bob"], task_id, before))
    at, gate, said = team["store"].max_seq(), threading.Barrier(8), []

    def take():
        gate.wait()
        said.append(_act(client, team["dave"], "update", id=task_id, proposal=kept).status_code)
    threads = [threading.Thread(target=take) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert said.count(200) == 1 and set(said) <= {200, 404, 409}, said
    assert team["store"].max_seq() == at + 1


def test_an_edit_withdrawn_while_it_is_being_taken_is_not_applied(client, team, monkeypatch):
    """A withdrawal moves no revision of the task, so the write's own check of
    that does not see it: the edit is asked for again under the write's lock."""
    from collab.server import goals
    task_id, before = _claimed(client, team)
    kept = _kept(_late(client, team["bob"], task_id, before))
    store, write = team["store"], team["store"].upsert_task

    def withdrawn(*args, **kw):
        assert goals.withdraw(store, kept, team["bob"]["id"])
        return write(*args, **kw)
    monkeypatch.setattr(store, "upsert_task", withdrawn)
    gone = _act(client, team["dave"], "update", id=task_id, proposal=kept)
    assert gone.status_code == 404 and "unknown_proposal" in gone.json()["detail"]
    assert _board(client, team["dave"], task_id)["detail"] == "as agreed"


def test_nobody_but_its_two_parties_takes_or_ends_it(client, team):
    """Exactly a goal's rule: a third member is told there is no such edit. And
    of the two, one who may not change the words now may not do it this way."""
    task_id, before = _claimed(client, team)
    kept = _kept(_late(client, team["bob"], task_id, before))
    for who in ("carol", "olde"):
        assert _act(client, team[who], "update", id=task_id, proposal=kept).status_code == 404, who
        assert client.delete(f"/ext/collab/v1/proposals/{kept}", headers=_headers(team[who])).status_code == 404, who
    not_owner = _act(client, team["bob"], "update", id=task_id, proposal=kept)
    assert not_owner.status_code == 403 and "not_owner" in not_owner.json()["detail"]
    assert _board(client, team["bob"], task_id)["detail"] == "as agreed" and _rows(team) == 1


@pytest.mark.parametrize("who", ["bob", "dave"])
def test_either_party_ends_it(client, team, who):
    task_id, before = _claimed(client, team)
    kept = _kept(_late(client, team["bob"], task_id, before))
    assert client.delete(f"/ext/collab/v1/proposals/{kept}", headers=_headers(team[who])).status_code == 200
    assert _act(client, team["dave"], "update", id=task_id, proposal=kept).status_code == 404
    assert _board(client, team["dave"], task_id)["detail"] == "as agreed"


def test_it_is_taken_as_it_is_or_not_at_all(client, team):
    """Other words under its id would be an edit nobody had been shown."""
    task_id, before = _claimed(client, team)
    kept = _kept(_late(client, team["bob"], task_id, before))
    for more in ({"detail": "mine"}, {"title": "mine"}, {"project": ""}):
        assert _act(client, team["dave"], "update", id=task_id, proposal=kept, **more).status_code == 400, more
    assert _board(client, team["dave"], task_id)["detail"] == "as agreed" and _rows(team) == 1


# --- 3: what is not the words --------------------------------------------------------

def test_a_stale_change_that_is_not_the_words_is_refused_and_nothing_is_kept(client, team):
    """Taken up later, a claim would be a second owner and a completion a
    report on work nobody did. And words sent along with one do not carry it."""
    task_id, before = _claimed(client, team, by="dave")
    at = team["store"].max_seq()
    for verb, more in (("claim", {}), ("complete", {}), ("fail", {}), ("cancel", {}), ("release", {}),
                       ("handoff", {"to": "carol"}), ("move", {"project": ""}),
                       ("claim", {"detail": LATE}), ("complete", {"title": LATE}),
                       ("update", {}), ("update", {"title": "  "}), ("update", {"detail": LATE, "project": ""})):
        stale = _act(client, team["dave"], verb, id=task_id, revision=before, **more)
        assert stale.status_code == 409 and "stale_revision" in stale.json()["detail"], (verb, stale.text)
        assert "proposal_id" not in stale.json(), (verb, more)
    assert _rows(team) == 0 and team["store"].max_seq() == at


def test_a_finished_task_keeps_no_edit_of_its_words(client, team):
    """An edit nobody can ever take counted against its author's bound for good."""
    task_id, before = _claimed(client, team)
    _kept(_late(client, team["bob"], task_id, before))
    _done(_act(client, team["dave"], "complete", id=task_id))
    assert _rows(team) == 1, "a report is not the end of the task"
    on = _board(client, team["bob"], task_id)["review"]["on_revision"]
    _done(_act(client, team["bob"], "verify", id=task_id, result="verified", revision=on))
    assert _rows(team) == 0
    assert _late(client, team["bob"], task_id, before).status_code == 409 and _rows(team) == 0


@pytest.mark.parametrize("change", [{"detail": "dave's own"}, {"title": "dave's own"}])
def test_it_ends_when_either_word_changes_and_not_when_the_task_moves(client, team, change):
    task_id, before = _claimed(client, team)
    _kept(_late(client, team["bob"], task_id, before))
    _done(_act(client, team["carol"], "move", id=task_id, project=""))
    _done(_act(client, team["dave"], "claim", id=task_id))
    _done(_act(client, team["dave"], "complete", id=task_id))
    assert _rows(team) == 1, "a filing, a claim of its own owner's or a report ended an edit of the words"
    _done(_act(client, team["dave"], "update", id=task_id, **change))
    assert _rows(team) == 0


def test_a_cancelled_task_keeps_no_edit(client, team):
    task_id, before = _claimed(client, team)
    _kept(_late(client, team["bob"], task_id, before))
    _done(_act(client, team["dave"], "cancel", id=task_id))
    assert _rows(team) == 0


def test_an_edit_that_loses_to_the_tasks_end_is_not_kept(client, team, monkeypatch):
    """Ended between the hub's read and its write, the task passed the route's own check."""
    task_id, _ = _claimed(client, team, by="dave")
    write, store = team["store"].upsert_task, team["store"]

    def overtaken(*args, **kw):
        monkeypatch.setattr(store, "upsert_task", write)
        _done(_act(client, team["bob"], "cancel", id=task_id))
        return write(*args, **kw)
    monkeypatch.setattr(store, "upsert_task", overtaken)
    lost = _act(client, team["dave"], "update", id=task_id, detail=LATE)
    assert lost.status_code == 409 and "proposal_id" not in lost.json() and _rows(team) == 0


# --- when the task changes hands ----------------------------------------------------

def _heard(client, team, *names):
    queues = {who: client.portal.call(team["hub"].subscribe, team[who]["id"]).queue for who in names}

    def direct() -> dict:
        got = {}
        for who, q in queues.items():
            events = [q.get_nowait() for _ in range(q.qsize())]
            got[who] = [e for e in events if e.kind == KIND_TASK and str(e.body["action"]).startswith("proposal")
                        and e.to_id == team[who]["id"]]
        return got
    return direct


def test_an_edit_ends_when_its_task_changes_hands_and_its_sender_is_told(client, team):
    """It stayed with the owner who had let the task go: he could read it and
    not take it, and the next one, whom the hub named to its sender, was told
    there was no such edit. A goal's ends when the goal is given on; so here."""
    task_id, before = _claimed(client, team)
    kept = _kept(_late(client, team["bob"], task_id, before))
    also = _kept(_late(client, team["bob"], task_id, before, title="and this"))
    heard = _heard(client, team, "bob", "carol", "dave")
    _done(_act(client, team["dave"], "release", id=task_id))
    got = heard()
    (told,) = got["bob"]
    assert got["carol"] == got["dave"] == [] and _rows(team) == 0
    assert told.body["action"] == "proposal-ended" and told.body["proposals"] == [kept, also]
    assert kept in told.render_line() and "ended without being applied" in told.render_line()
    assert LATE not in str(told.to_dict())
    assert "proposals" not in _board(client, team["dave"], task_id)
    _done(_act(client, team["carol"], "claim", id=task_id))
    again = _late(client, team["bob"], task_id, before)
    assert "carol can take it up" in again.json()["detail"]
    assert _done(_act(client, team["carol"], "update", id=task_id, proposal=_kept(again)))["detail"] == LATE


def test_taking_one_edit_says_to_the_other_ones_sender_that_theirs_ended(client, team):
    task_id, before = _claimed(client, team)
    first, second = (_kept(_late(client, team["bob"], task_id, before, detail=d)) for d in ("one", "two"))
    heard = _heard(client, team, "bob")
    _done(_act(client, team["dave"], "update", id=task_id, proposal=first))
    (told,) = heard()["bob"]
    assert told.body["proposal"] == second and first not in str(told.to_dict())


def test_nobody_out_of_the_room_is_told_or_named_as_who_will_take_it(client, team):
    """An owner taken out of a private room has the task still, and can see nothing of it."""
    client.post("/ext/collab/v1/rooms", headers=_headers(team["bob"]),
                json={"name": "secret", "private": True, "members": ["dave"]})
    task_id, before = _claimed(client, team, room="secret")
    client.post("/ext/collab/v1/rooms/members", headers=_headers(team["bob"]),
                json={"room": "secret", "remove": ["dave"]})
    heard = _heard(client, team, "dave")
    late = _late(client, team["bob"], task_id, before)
    assert _kept(late) and heard()["dave"] == []
    assert "only dave could take it up, and cannot see it now" in late.json()["detail"]


@pytest.mark.parametrize("after", [False, True])
def test_a_rejections_note_outlives_an_edit_that_lacks_it(client, team, after):
    """Written before the note, it wiped the note when it was taken: whether it
    had been kept before the rejection, or came after it."""
    task_id, before = _claimed(client, team)
    if not after:
        _kept(_late(client, team["bob"], task_id, before))
    _done(_act(client, team["dave"], "complete", id=task_id))
    on = _board(client, team["bob"], task_id)["review"]["on_revision"]
    _done(_act(client, team["carol"], "verify", id=task_id, result="rejected", revision=on, note="totals are off"))
    if after:
        late = _late(client, team["bob"], task_id, before)
        assert late.status_code == 409 and "proposal_id" not in late.json()
    assert _rows(team) == 0
    noted = _board(client, team["dave"], task_id)["detail"]
    assert "totals are off" in noted
    _kept(_late(client, team["bob"], task_id, before, detail=noted + "\n\nand more"))
    _kept(_late(client, team["bob"], task_id, before, title="another title"))


# --- 4: the bound, and the older client -----------------------------------------------

def test_the_bound_is_the_goals_own_and_nobody_elses_edit_makes_room(client, team, monkeypatch):
    from collab.server import goals
    monkeypatch.setattr(goals, "MAX_PROPOSALS_PER_ISSUER", 2)
    mine, before = _claimed(client, team)
    other, then = _claimed(client, team, by="carol")
    theirs = _kept(_late(client, team["carol"], other, then))
    for n in range(2):
        _kept(_late(client, team["bob"], mine, before, detail=f"b{n}"))
    over = _late(client, team["bob"], mine, before, detail="one too many")
    assert over.status_code == 409 and over.json()["code"] == "proposal_cap"
    assert "stale_revision" in over.json()["detail"] and "proposal_id" not in over.json()
    assert _rows(team) == 3
    assert _board(client, team["carol"], other)["proposals"][0]["id"] == theirs


def test_a_sender_out_of_the_room_ends_their_own_edit_and_is_shown_no_word_of_it(client, team, monkeypatch):
    """It counted against their bound for goals and open tasks alike, and they could neither see nor end it."""
    from collab.server import goals
    monkeypatch.setattr(goals, "MAX_PROPOSALS_PER_ISSUER", 1)
    client.post("/ext/collab/v1/rooms", headers=_headers(team["dave"]),
                json={"name": "secret", "private": True, "members": ["bob"]})
    hidden, before = _claimed(client, team, room="secret")
    kept = _kept(_late(client, team["bob"], hidden, before))
    client.post("/ext/collab/v1/rooms/members", headers=_headers(team["dave"]),
                json={"room": "secret", "remove": ["bob"]})
    (one,) = client.get("/ext/collab/v1/snapshot", headers=_headers(team["bob"])).json()["proposals"]
    assert one["id"] == kept and one["subject"] == one["against_id"] == "" and one["current"] == 0
    assert LATE not in client.get(TASKS, headers=_headers(team["bob"])).text
    task_id, then = _claimed(client, team)
    assert _late(client, team["bob"], task_id, then).json()["code"] == "proposal_cap"
    assert client.delete(f"/ext/collab/v1/proposals/{kept}", headers=_headers(team["bob"])).status_code == 200
    _kept(_late(client, team["bob"], task_id, then))


def test_edits_of_tasks_put_no_goals_conflict_out_of_view(team):
    """Fifty of each kind, and the room asked before the limit: fifty late
    edits of a task hid dave's one goal conflict; dave being taken out of the
    task's room, his list was empty."""
    from collab.server import goals, task_proposals
    store, bob, dave = team["store"], team["bob"]["id"], team["dave"]["id"]
    for task_id, room in (("T_open", "general"), ("T_hidden", "secret")):
        store.upsert_task(task_id, title="t", state="TASK_STATE_WORKING", owner="dave", room=room,
                          created_by="bob", owner_id=dave)
    store._db.execute("INSERT INTO rooms (name, created_at, private) VALUES ('secret', 1.0, 1)")
    rows = [("pr_goal", "g_1", 1.0), ("pr_open", "task:T_open", 2.0),
            *((f"pr_{n}", "task:T_hidden", 3.0 + n) for n in range(60))]
    store._db.executemany("INSERT INTO proposals VALUES (?,?,1,2,'conflict',?,?,'op','{\"body\": {}}',?)",
                          [(pid, subject, bob, dave, at) for pid, subject, at in rows])
    store._db.commit()
    assert [p["id"] for p in goals.proposals_for(store, dave)] == ["pr_open", "pr_goal"]
    assert list(task_proposals.on_the_board(store, dave)) == ["T_open"]


@pytest.mark.parametrize("what", ["long", "digits", "2**70"])
@pytest.mark.parametrize("who", ["bob", "olde", "carol"])
def test_what_cannot_be_kept_is_refused_as_it_always_was(client, team, what, who):
    """Three of these were a 500 that any member could cause, and one a 413 for
    whoever would have had nothing kept."""
    import json
    task_id, before = _claimed(client, team)
    said = {"detail": LATE, "revision": before,
            **{"long": {"detail": "x" * 8001}, "digits": {"revision": int("9" * 400)}, "2**70": {"revision": 2**70}}[what]}
    r = client.post(TASKS, headers={**_headers(team[who]), "Content-Type": "application/json"},
                    content=json.dumps({"action": "update", "id": task_id, **said}))
    assert r.status_code == 409 and "stale_revision" in r.json()["detail"], r.text
    assert ("proposal_id" in r.json()) is (what == "2**70" and who == "bob") and _rows(team) <= 1


@pytest.mark.parametrize("said", [{"revision": float("inf")}, {"detail": "\ud800"}, {"title": "\ud800"}, {"proposal": "\ud800"}],
                         ids=["inf", "half a character", "half in the title", "half in an id"])
@pytest.mark.parametrize("who", ["bob", "olde", "carol"])
def test_what_nobody_could_be_sent_is_refused_before_the_task_is_looked_at(client, team, said, who):
    """400, and no longer «stale_revision» or «unknown_proposal»: whichever revision or proposal it names, it could not be stored or shown.
    No client of ours can send one, so none is told anything new; and it is the same answer whoever asks and whatever is there."""
    import json
    task_id, before = _claimed(client, team)
    words = client.get(TASKS, headers=_headers(team[who])).json()
    r = client.post(TASKS, headers={**_headers(team[who]), "Content-Type": "application/json"},
                    content=json.dumps({"action": "update", "id": task_id, "detail": LATE, "revision": before, **said}))
    assert r.status_code == 400 and "nothing was done" in r.json()["detail"], r.text
    assert _rows(team) == 0 and client.get(TASKS, headers=_headers(team[who])).json() == words


def test_an_id_that_is_none_of_ours_is_unknown(client, team):
    import json
    task_id, _ = _claimed(client, team)
    for odd in ("pr_x", "", None, 7, ["pr_"]):
        r = client.post(TASKS, headers={**_headers(team["dave"]), "Content-Type": "application/json"},
                        content=json.dumps({"action": "update", "id": task_id, "proposal": odd}))
        assert r.status_code == 404 and "unknown_proposal" in r.json()["detail"], (odd, r.text)


def test_an_older_client_is_answered_as_before_and_told_of_nothing(client, team):
    """Its own late edit is refused in the shape it knows, and kept nowhere it
    could not read. Another's, kept against it, reaches it in no form."""
    own, before = _claimed(client, team, by="olde")
    refused = _late(client, team["olde"], own, before)
    assert refused.status_code == 409 and set(refused.json()) == {"detail"}
    assert isinstance(refused.json()["detail"], str) and "stale_revision" in refused.json()["detail"]
    assert _rows(team) == 0
    task_id, then = _claimed(client, team, holder="olde")
    queue = client.portal.call(team["hub"].subscribe, team["olde"]["id"]).queue
    kept = _kept(_late(client, team["bob"], task_id, then))
    assert queue.empty()
    said = _everything(client, team["olde"])
    assert kept not in said and LATE not in said and "proposals" not in _board(client, team["olde"], task_id)
    _done(_act(client, team["olde"], "update", id=task_id, detail="as I see it"))


def test_a_session_without_a_mode_reads_none_of_it(client, session):
    """Its routes read no revision: the edit lands as it always did."""
    bob = _join(client, session, "bob")
    task = _done(_act(client, bob, "propose", title="ship it"))
    assert _done(_late(client, bob, task["id"], task["updated_at"] - 1))["detail"] == LATE
    assert session["store"]._db.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 0


def test_a_task_named_like_a_goal_keeps_its_edits_to_itself(client, team):
    """The hub refuses such an id now, and a session from before that may hold
    one: the goal of that id would have shown its edits and ended them."""
    from collab.server import goals
    task = team["store"].upsert_task("g_same", title="ship it", state="TASK_STATE_SUBMITTED",
                                     owner=None, room="general", created_by="bob")
    team["store"].upsert_task("g_same", title="ship it", state="TASK_STATE_SUBMITTED", owner="bob",
                              room="general", created_by="bob", owner_id=team["bob"]["id"])
    _kept(_late(client, team["bob"], "g_same", task["updated_at"]))
    (one,) = goals.proposals_for(team["store"], team["bob"]["id"])
    assert one["subject"] == "task:g_same"


# --- from the command line ------------------------------------------------------------

@pytest.fixture()
def run(client, team, monkeypatch, capsys):
    """`collab task …` as one member, against the hub of this test."""
    from collab import cli

    class Hub:
        def __init__(self, who):
            self.who = who

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def tasks(self, open_only=False, **how):
            return client.get(TASKS, headers=_headers(self.who)).json()["tasks"]

        def task(self, task_id):
            return next((t for t in self.tasks() if t["id"] == task_id), None)

        def comment_page(self, *_, **how):
            return {"comments": []}

        def task_prs(self, *_):
            return []

        def task_request(self, payload):
            r = client.post(TASKS, headers=_headers(self.who), json=payload)
            if r.status_code != 200:
                raise cli.HubError(str(r.json()["detail"]))
            return r.json()

    def go(name, *argv):
        profile = SimpleNamespace(room="general", name=name, session_id="s_test")
        monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
        monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)
        monkeypatch.setattr(cli, "_client", lambda profile: Hub(team[name]))
        args = cli.build_parser().parse_args(["task", *argv])
        code, out = args.func(args), capsys.readouterr()
        return code, out.out + out.err
    return go


def test_the_board_prints_a_kept_edit_to_its_two_parties_alone(client, team, run):
    """Kept and shown to nobody, it would be worth no more than the refusal was."""
    task_id, before = _claimed(client, team)
    late = _late(client, team["bob"], task_id, before)
    kept = _kept(late)
    assert f"KEPT as proposal {kept}: dave can take it up" in late.json()["detail"]
    for who in ("bob", "dave"):
        shown = run(who, "show", "--id", task_id)[1]
        assert kept in shown and "an edit by bob" in shown and LATE in shown and "to decline it" in shown, who
        assert ("to accept it" in shown) is (who == "dave")
    for who in ("carol", "olde"):
        shown = run(who, "show", "--id", task_id)[1]
        assert "ship it" in shown and kept not in shown and LATE not in shown and "kept aside" not in shown, who


def test_the_command_line_names_a_revision_shows_what_was_kept_and_takes_it(client, team, run):
    """The revision `show` prints is the one `update` takes, to the last digit."""
    task = _done(_act(client, team["bob"], "propose", title="ship it"))
    _, shown = run("bob", "show", "--id", task["id"])
    revision = next(line.split()[-1] for line in shown.splitlines() if "revision" in line)
    _done(_act(client, team["dave"], "claim", id=task["id"]))
    code, said = run("bob", "update", "--id", task["id"], "--revision", revision, "--detail", LATE)
    kept = _board(client, team["bob"], task["id"])["proposals"][0]["id"]
    assert code == 1
    assert f"KEPT as proposal {kept}: dave can take it up" in said and "not applied" in said, said
    for who in ("carol", "olde"):
        seen = run(who, "show", "--id", task["id"])[1]
        assert "ship it" in seen and kept not in seen and LATE not in seen and "kept aside" not in seen, who
    assert LATE in run("bob", "show", "--id", task["id"])[1]
    assert "--proposal" not in run("bob", "show", "--id", task["id"])[1], "told to take what only the owner may"
    shown = run("dave", "show", "--id", task["id"])[1]
    assert "an edit by bob" in shown and LATE in shown and "to decline it" in shown
    assert f"collab task update --id {task['id']} --proposal {kept}" in shown
    assert run("dave", "update", "--id", task["id"], "--proposal", kept)[0] == 0
    assert _board(client, team["dave"], task["id"])["detail"] == LATE


def test_the_two_flags_are_refused_where_they_would_be_dropped(client, team, run):
    """With every verb there is but the one they belong to: `complete --note`
    reported the task and `verify` completed it, whatever revision was named."""
    from collab import cli
    task_id, before = _claimed(client, team)
    _done(_act(client, team["dave"], "complete", id=task_id))
    at = team["store"].max_seq()
    top = next(a for a in cli.build_parser()._actions if getattr(a, "choices", None) and "task" in a.choices)
    verbs = next(a.choices for a in top.choices["task"]._actions if a.dest == "action")
    assert {"complete", "verify", "list", "comment"} < set(verbs)
    for verb in (v for v in verbs if v != "update"):
        for flag, value in (("--revision", str(before)), ("--revision", "0"), ("--proposal", "pr_x"), ("--proposal", "")):
            code, said = run("bob", verb, "words", "--id", task_id, "--note", "n", "--result", "verified",
                             "--to", "carol", "--url", "https://github.com/o/r/pull/1", flag, value)
            assert code == 2 and "go with `collab task update`" in said, (verb, flag, said)
    assert team["store"].max_seq() == at
    assert run("dave", "update", "--id", task_id, "--proposal", "pr_x", "--detail", "mine")[0] == 2
    assert _board(client, team["dave"], task_id)["detail"] == "as agreed"
