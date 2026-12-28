"""A late arrival reads every capability once, and then only what moved.

S2.1. A guest joining a session that has run all morning must see every
participant's skills before it schedules anything — and must not re-read the
whole room on every change to stay current. The roster revision makes both
true; these tests hold it to that, including the case that matters most and
is easiest to miss: a skill that was WITHDRAWN is seen to have gone.
"""

from __future__ import annotations

from this_version import OUR_HEADERS, OUR_JOIN

import time

import pytest

from collab.orchestration_schema import MAX_CAPABILITIES_BYTES

CAPS = "/ext/collab/v1/capabilities"
SKILLS = "/ext/collab/v1/participant-skills"


def _headers(token: str) -> dict[str, str]:
    return {**OUR_HEADERS,
            "Authorization": f"Bearer {token}"}


def _join(client, session, name: str, *, orchestration: bool = True) -> dict:
    hello = {"orchestration": 1} if orchestration else {}
    r = client.post("/ext/collab/v1/join", json={
        **OUR_JOIN, "invite": session["invite"],
        "name": name, "hello": hello})
    assert r.status_code == 200, r.text
    return r.json()


def _doc(rev: int = 1, *, skills: bool = True, binding: bool = False) -> dict:
    doc = {"rev": rev, "cli": "codex", "orchestration": 1,
           "thread_ops": {"address": "native", "goal": "structured-instruction",
                          "resume": "unverified"}}
    if skills:
        doc["skills"] = {"count": 1, "rev": rev, "page_size": 20}
    if binding:
        doc["binding"] = {"handle": "th_9a", "generation": 2}
    return doc


def _put(client, token: str, doc) -> "object":
    return client.put(CAPS, headers=_headers(token), json=doc)


def _read_all(client, token: str, *, since: int = 0, limit: int = 2) -> tuple[dict, int]:
    """Page to the end, as a late arrival does. Returns {id: entry} and the
    highest revision seen."""
    seen: dict[str, dict] = {}
    top = since
    while True:
        r = client.get(CAPS, headers=_headers(token), params={"since": since, "limit": limit})
        assert r.status_code == 200, r.text
        page = r.json()
        for entry in page["participants"]:
            seen[entry["id"]] = entry
            top = max(top, entry["rev"])
        if page["next"] is None:
            return seen, top
        since = page["next"]


def test_a_late_guest_reads_every_capability_across_pages(client, session):
    """Five participants publish; a guest who arrives afterwards reads all
    five, two at a time, before it has done anything else."""
    people = [_join(client, session, f"p{i}") for i in range(5)]
    for i, person in enumerate(people):
        assert _put(client, person["token"], _doc(i + 1)).status_code == 200
    late = _join(client, session, "late")
    seen, top = _read_all(client, late["token"])
    assert {p["id"] for p in people} <= set(seen)
    assert all(seen[p["id"]]["state"] == "shared" for p in people)
    assert top == client.get(CAPS, headers=_headers(late["token"])).json()["roster_rev"]


def test_after_the_first_read_only_what_moved_is_read_again(client, session):
    a, b = _join(client, session, "a"), _join(client, session, "b")
    _put(client, a["token"], _doc(1))
    _put(client, b["token"], _doc(1))
    _, top = _read_all(client, a["token"])
    # Every reconnect re-sends the same document: no revision, nothing to read.
    same = _put(client, b["token"], _doc(1)).json()
    assert same["changed"] is False
    assert _read_all(client, a["token"], since=top)[0] == {}
    changed = _put(client, b["token"], _doc(2)).json()
    assert changed["changed"] is True and changed["rev"] > top
    moved, _ = _read_all(client, a["token"], since=top)
    assert set(moved) == {b["id"]}


def test_a_withdrawn_skill_is_seen_to_have_gone(client, session):
    """A participant drops a skill from its list. A reader paging by revision
    must see the shorter list — otherwise it schedules work on a skill nobody
    can run any more."""
    a, reader = _join(client, session, "a"), _join(client, session, "reader")
    _put(client, a["token"], _doc(1))
    client.post("/ext/collab/v1/stats", headers=_headers(a["token"]),
                json={"skills": [{"name": "review", "description": "reviews"},
                                 {"name": "deploy", "description": "deploys"}]})
    first = client.get(SKILLS, headers=_headers(reader["token"]),
                       params={"since": 0, "limit": 50}).json()
    top = max(e["rev"] for e in first["participants"])
    assert {s["name"] for s in next(e for e in first["participants"]
                                    if e["id"] == a["id"])["skills"]} == {"review", "deploy"}
    client.post("/ext/collab/v1/stats", headers=_headers(a["token"]),
                json={"skills": [{"name": "review", "description": "reviews"}]})
    moved = client.get(SKILLS, headers=_headers(reader["token"]),
                       params={"since": top, "limit": 50}).json()["participants"]
    assert [e["id"] for e in moved] == [a["id"]]
    assert [s["name"] for s in moved[0]["skills"]] == ["review"]


def test_a_removed_participant_is_seen_as_withdrawn(client, session, host_headers):
    a, reader = _join(client, session, "a"), _join(client, session, "reader")
    _put(client, a["token"], _doc(1))
    _, top = _read_all(client, reader["token"])
    r = client.post("/ext/collab/v1/revoke", headers=host_headers, json={"name": "a"})
    assert r.status_code == 200, r.text
    moved, _ = _read_all(client, reader["token"], since=top)
    assert moved[a["id"]]["state"] == "withdrawn"
    assert moved[a["id"]]["capabilities"] is None


def test_missing_is_unknown_skills_omitted_is_private_and_old_is_stale(
        client, session, monkeypatch):
    from collab.server import capabilities
    silent, private, shared = (_join(client, session, n) for n in ("silent", "private", "shared"))
    client.post("/ext/collab/v1/stats", headers=_headers(private["token"]),
                json={"skills": [{"name": "leftover", "description": "old post"}]})
    _put(client, private["token"], _doc(1, skills=False))     # share_skill_list off
    _put(client, shared["token"], _doc(1))
    roster = client.get(SKILLS, headers=_headers(shared["token"])).json()["participants"]
    states = {e["id"]: e for e in roster}
    assert states[silent["id"]]["state"] == "unknown"
    assert states[private["id"]]["state"] == "private"
    assert states[private["id"]]["skills"] == [], "a private list is not shown"
    assert states[shared["id"]]["state"] == "shared"
    real = time.time
    monkeypatch.setattr(capabilities.time, "time", lambda: real() + capabilities.FRESH_SECONDS + 5)
    later, _ = _read_all(client, shared["token"])
    assert later[shared["id"]]["state"] == "stale", "nobody connected vouches for it"


def test_the_roster_carries_each_revision_and_hides_a_private_count(client, session):
    a, b = _join(client, session, "a"), _join(client, session, "b")
    client.post("/ext/collab/v1/stats", headers=_headers(b["token"]),
                json={"skills": [{"name": "leftover", "description": "x"}]})
    _put(client, a["token"], _doc(1))
    _put(client, b["token"], _doc(1, skills=False))
    shot = client.get("/ext/collab/v1/snapshot", headers=_headers(a["token"])).json()
    people = {p["id"]: p for p in shot["participants"]}
    assert shot["roster_rev"] >= people[a["id"]]["cap_rev"] > 0
    assert people[b["id"]]["skills_state"] == "private"
    assert people[b["id"]]["skills_count"] == 0


def test_the_binding_reaches_only_readers_that_may_send_a_goal(client, session):
    """The participant itself and peers that read operations see the thread
    binding; an older client — which cannot send a goal — does not."""
    owner = _join(client, session, "owner")
    peer = _join(client, session, "peer")
    old = _join(client, session, "old", orchestration=False)
    _put(client, owner["token"], _doc(1, binding=True))
    for who, sees in ((owner, True), (peer, True), (old, False)):
        seen, _ = _read_all(client, who["token"])
        assert ("binding" in seen[owner["id"]]["capabilities"]) is sees, who["name"]


def test_whole_roster_readers_keep_the_shape_they_read_today(client, session):
    a = _join(client, session, "a")
    client.post("/ext/collab/v1/stats", headers=_headers(a["token"]),
                json={"skills": [{"name": "review", "description": "reviews"}]})
    body = client.get(SKILLS, headers=_headers(a["token"])).json()
    assert body["untrusted"] is True
    entry = next(e for e in body["participants"] if e["id"] == a["id"])
    assert {"id", "name", "skills"} <= set(entry)
    assert entry["skills"] == [{"name": "review", "description": "reviews"}]


def test_a_document_is_validated_capped_and_rate_limited(client, session):
    a = _join(client, session, "a")
    bad = _put(client, a["token"], {**_doc(1), "argv": ["sh", "-c", "x"]})
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "unknown_field"
    huge = client.put(CAPS, headers={**_headers(a["token"]), "Content-Type": "application/json"},
                      content=b'{"rev":1,"cli":"codex","cli_version":"' + b"x" * MAX_CAPABILITIES_BYTES + b'"}')
    assert huge.status_code == 413
    cursor = client.get(CAPS, headers=_headers(a["token"]), params={"since": 10 ** 6})
    assert cursor.status_code == 400 and cursor.json()["detail"]["code"] == "invalid_cursor"
    from collab.server.capabilities import PUTS_PER_MINUTE
    # Every put counts, the refused ones above included: the budget is
    # spent by asking, not by succeeding.
    codes = [_put(client, a["token"], _doc(i + 1)).status_code for i in range(PUTS_PER_MINUTE)]
    assert codes.count(200) == PUTS_PER_MINUTE - 2 and codes[-2:] == [429, 429]
    over = _put(client, a["token"], _doc(99))
    assert 0 < over.json()["detail"]["retry_after"] <= 60


def test_the_client_puts_and_pages_capabilities(live_server):
    import httpx
    from collab.client.hub_client import HubClient
    from collab.orchestration_schema import Invalid
    session = live_server
    with httpx.Client(base_url=session["base"]) as http:
        a = http.post("/ext/collab/v1/join", json={
            **OUR_JOIN, "invite": session["invite"],
            "name": "a", "hello": {"orchestration": 1}}).json()
    with HubClient(session["base"], a["token"]) as hub:
        put = hub.put_capabilities(_doc(1))
        assert put["changed"] is True and put["rev"] >= 1
        page = hub.capabilities(since=0)
        assert any(e["id"] == a["id"] for e in page["participants"])
        with pytest.raises(Invalid):
            hub.put_capabilities({"rev": 1})          # no `cli`: refused before it is sent
        paged = hub.participant_skills(since=0)
        assert paged["roster_rev"] >= put["rev"] and paged["next"] is None


def test_a_private_list_stays_private_when_its_owner_goes_stale(client, session, monkeypatch):
    """Privacy before age: «stale» is a visible state, and a leftover list
    from an older /stats post must not reappear because its owner went away
    for a quarter of an hour."""
    from collab.server import capabilities
    private, reader = _join(client, session, "private"), _join(client, session, "reader")
    client.post("/ext/collab/v1/stats", headers=_headers(private["token"]),
                json={"skills": [{"name": "leftover", "description": "old post"}]})
    _put(client, private["token"], _doc(1, skills=False))
    real = time.time
    monkeypatch.setattr(capabilities.time, "time", lambda: real() + capabilities.FRESH_SECONDS + 5)
    paged = client.get(SKILLS, headers=_headers(reader["token"]),
                       params={"since": 0, "limit": 50}).json()["participants"]
    entry = next(e for e in paged if e["id"] == private["id"])
    assert entry["state"] == "private" and entry["skills"] == []


def test_a_session_from_before_capabilities_is_whole_from_revision_zero(tmp_path):
    """Participants stored by an older hub have skills in meta and no roster
    rows. Opening the store gives each one a row, so a late arrival paging
    from 0 sees them all — not an empty room."""
    import sqlite3
    from collab.server.store import Store
    store = Store(tmp_path / "hub.db")
    old = store.add_participant("old", "t1", meta={"skills": [{"name": "review",
                                                                "description": "x"}]})
    store.close()
    con = sqlite3.connect(tmp_path / "hub.db")
    con.execute("DELETE FROM capabilities")           # as a pre-S2.1 hub left it
    con.commit()
    con.close()
    reopened = Store(tmp_path / "hub.db")
    try:
        rows = reopened.capabilities_since(0, 50)
        assert [r["participant_id"] for r in rows] == [old.id]
        assert reopened.roster_rev() >= 1
        again = Store(tmp_path / "hub.db")          # idempotent on a second open
        assert again.roster_rev() == reopened.roster_rev()
        again.close()
    finally:
        reopened.close()


def test_a_new_arrival_moves_the_roster_revision(client, session):
    first = _join(client, session, "first")
    _, top = _read_all(client, first["token"])
    second = _join(client, session, "second")
    moved, _ = _read_all(client, first["token"], since=top)
    assert second["id"] in moved and moved[second["id"]]["state"] == "unknown"



def test_a_capability_document_raises_the_operations_marker_and_never_lowers_it(client, session):
    """The daemon PUTs its capabilities on every connect, and only a build that
    reads operations sends one — so the document is the second lock behind
    create_session: a participant whose marker was lost (0) gets it back, and
    can then submit and receive operations. Never above the hub's own version,
    and never lowered here."""
    from collab import orchestration_schema as schema
    from collab.protocol import ORCHESTRATION_VERSIONS
    lost = _join(client, session, "lost", orchestration=False)
    other = _join(client, session, "other")
    for who in (lost, other):
        client.post("/ext/collab/v1/stats", headers=_headers(who["token"]),
                    json={"machine_id": "m_00000000000000aa"})
    wake = {"op_id": schema.new_op_id(), "kind": "wake.request", "session": "s_test",
            "target": {"participant": other["id"]}, "body": {"reason": "review"}}
    refused = client.post("/ext/collab/v1/ops", headers=_headers(lost["token"]), json=wake)
    assert refused.status_code == 403
    assert _put(client, lost["token"], {**_doc(1), "orchestration": 1}).status_code == 200
    assert client.post("/ext/collab/v1/ops", headers=_headers(lost["token"]), json=wake).status_code == 200
    feed = client.get("/ext/collab/v1/ops/feed", headers=_headers(lost["token"])).json()
    assert [i["event"]["body"]["op"]["op_id"] for i in feed["operations"]] == [wake["op_id"]]
    meta = lambda: session["store"].participant_by_id(lost["id"]).meta
    assert meta()["orchestration"] == max(ORCHESTRATION_VERSIONS)
    _put(client, lost["token"], {**_doc(2), "orchestration": 0})
    assert meta()["orchestration"] == max(ORCHESTRATION_VERSIONS), "a document lowered it"


def test_a_document_stating_a_newer_version_never_raises_past_the_hubs_own(client, session):
    """Two guards, both tested: the capability schema bounds `orchestration`
    at this build's contract version, so a larger number is refused outright;
    and the marker is set through `negotiate`, which never answers above the
    hub's own highest version."""
    from collab.protocol import ORCHESTRATION_VERSIONS, negotiate
    lost = _join(client, session, "lost", orchestration=False)
    newer = _put(client, lost["token"], {**_doc(1), "orchestration": max(ORCHESTRATION_VERSIONS) + 8})
    assert newer.status_code == 400
    assert session["store"].participant_by_id(lost["id"]).meta.get("orchestration") == 0
    assert negotiate(max(ORCHESTRATION_VERSIONS) + 8) == max(ORCHESTRATION_VERSIONS)


@pytest.mark.parametrize("when", ["after the rows were read", "before the rows were read"])
def test_what_is_published_while_a_page_is_read_is_on_it_or_on_the_next(live_server, tmp_path, monkeypatch, when):
    """The page named a revision that it had not shown. Its reader stood at that place from then on, with the old document of whoever had published, and nothing
    told it so: seen where a member stopped reviewing, and one of three went on as if it reviewed still."""
    from types import SimpleNamespace

    from collab.client import capabilities
    from collab.client.hub_client import HubClient
    store = live_server["store"]
    ann, bob = (store.add_participant(name, f"{name}-token", meta={"orchestration": 1}) for name in ("ann", "bob"))
    store.put_capabilities(bob.id, {**_doc(), "review": "periodic"})
    real, once = store.capabilities_since, []

    def since(after, limit):
        if once or when.startswith("before"):
            if not once:
                once.append(store.put_capabilities(bob.id, {**_doc(), "review": "off"}))
            return real(after, limit)
        rows = real(after, limit)
        once.append(store.put_capabilities(bob.id, {**_doc(), "review": "off"}))
        return rows
    monkeypatch.setattr(store, "capabilities_since", since)
    profile = SimpleNamespace(dir=tmp_path)
    with HubClient(live_server["base"], "ann-token") as hub:
        capabilities.read_all(profile, hub=hub)
        for _ in range(2):                                  # as a listener does: where the roster's revision has passed its own
            if store.roster_rev() > capabilities.cached(tmp_path)["roster_rev"]:
                capabilities.read_all(profile, hub=hub)
    held = capabilities.cached(tmp_path)
    assert held["participants"][bob.id]["capabilities"]["review"] == "off" and held["roster_rev"] == store.roster_rev(), held
