"""An answer that gives rows and a counter together, «as of 12», is asked again from 12. Read after its rows, the counter had what was written between the
two, and the rows had not: whoever was given it never asked for that again. Each test writes exactly between the two."""

from __future__ import annotations

from collab.compatibility import request_headers
from collab.server import hub as hubs

EXT = "/ext/collab/v1"


def _after(monkeypatch, store, name, write):
    """The store's `name` as it is, and `write` once, as soon as it has read."""
    real, once = getattr(store, name), []

    def reads(*a, **k):
        found = real(*a, **k)
        if not once:
            once.append(1)
            write()
        return found
    monkeypatch.setattr(store, name, reads)


def test_the_whole_list_of_skills_names_no_revision_that_it_has_not(client, session, monkeypatch):
    """A client is told to page on from the revision that stands beside the list."""
    store = session["store"]
    bob = store.add_participant("bob", "bob-token", meta={"skills": [{"name": "old"}]})
    inside = session["app"].state.hub
    _after(monkeypatch, store, "capability_rows", lambda: inside.update_identity(bob.id, {"skills": [{"name": "new", "description": "x"}]}))

    def ask(**params):
        return client.get(EXT + "/participant-skills", params=params, headers=request_headers("bob-token")).json()
    whole = ask()
    held = {p["id"]: [s["name"] for s in p["skills"]] for p in whole["participants"]}
    held.update({p["id"]: [s["name"] for s in p["skills"]] for p in ask(since=whole["roster_rev"], limit=50)["participants"]})
    assert store.participant_by_id(bob.id).meta["skills"][0]["name"] == "new" and held[bob.id] == ["new"], (whole, held)


def test_a_board_is_weighed_as_what_it_was_when_it_was_read(session, monkeypatch):
    """The tasks were read, one of them grew, and the weight of the old ones was kept under the number of the change: from then on, and until a task
    changed again, everybody was sent a board past its share by what had grown."""
    store, inside = session["store"], session["app"].state.hub
    monkeypatch.setattr(hubs, "TASKS_BYTES", 1_500)
    for n in range(5):
        store.upsert_task(f"T_{n}", title="t", state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="alice")
    _after(monkeypatch, store, "tasks", lambda: [store.upsert_task(f"T_{n}", title="t" * 190, state="TASK_STATE_SUBMITTED", owner=None, room="r" * 190,
                                                                   created_by="alice") for n in range(5)])
    inside.snapshot()
    shown = inside.snapshot()
    assert hubs._bytes(shown["tasks"]) <= 1_500 and shown["tasks_more"] > 0
