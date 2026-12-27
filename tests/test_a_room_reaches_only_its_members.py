"""A private room reaches its members, and nobody else learns what is in it (S2.8).

The test plants one unmistakable token — the CANARY — in everything a private
room can hold: a message, a task title, a comment, a file name. Then it reads
every GET route the hub has, raw, as an outsider, a removed member, a member
who joined late (for what came before them) and an older client, and requires
the canary to be absent from every byte. It checks live delivery the same way.

Rooms without privacy — every room before this build — stay everyone's, which
is the last group: today's behaviour is not reinterpreted.
"""

from __future__ import annotations

import io

import pytest

CANARY = "zq7canaryx41"


def _headers(token: str) -> dict[str, str]:
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
            "Authorization": f"Bearer {token}"}


def _join(client, session, name: str, hello=None) -> dict:
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": name, "hello": {"orchestration": 1} if hello is None else hello})
    assert r.status_code == 200, r.text
    return r.json()


def _post(client, who, path, body):
    r = client.post(path, headers=_headers(who["token"]), json=body)
    assert r.status_code == 200, (path, r.text)
    return r.json()


@pytest.fixture()
def room(client, session):
    """bob and carol in private #secret, with the canary in everything it can hold."""
    bob, carol = _join(client, session, "bob"), _join(client, session, "carol")
    outsider = _join(client, session, "dave")
    older = _join(client, session, "olde", hello={})
    _post(client, bob, "/ext/collab/v1/rooms",
          {"name": "secret", "private": True, "members": ["carol"]})
    _post(client, bob, "/ext/collab/v1/messages",
          {"text": f"the plan is {CANARY}", "room": "secret"})
    project = _post(client, bob, "/ext/collab/v1/projects", {"action": "propose", "title": "everybody's"})["project"]["id"]
    task = _post(client, bob, "/ext/collab/v1/tasks",
                 {"action": "propose", "title": f"build {CANARY}", "room": "secret", "project": project})["task"]
    _post(client, carol, "/ext/collab/v1/tasks", {"action": "claim", "id": task["id"]})
    # A handoff is a timeline row (M5.1): its title carries the canary into
    # the memory routes, which must keep it as private as the room.
    _post(client, carol, "/ext/collab/v1/tasks", {"action": "handoff", "id": task["id"], "to": "bob"})
    _post(client, carol, "/ext/collab/v1/comments",
          {"subject": "task", "id": task["id"], "text": f"note {CANARY}"})
    up = client.post("/ext/collab/v1/files", headers=_headers(bob["token"]),
                     params={"room": "secret"},
                     files={"file": (f"{CANARY}.txt", io.BytesIO(b"x"), "text/plain")})
    assert up.status_code == 200, up.text
    return {"bob": bob, "carol": carol, "dave": outsider, "olde": older, "task": task,
            "file": up.json(), "session": session, "project": project}


GET_ROUTES = ["/ext/collab/v1/history", "/ext/collab/v1/replay?after=0", "/ext/collab/v1/rooms",
              "/ext/collab/v1/participants", "/ext/collab/v1/snapshot", "/ext/collab/v1/tasks",
              "/ext/collab/v1/projects", "/ext/collab/v1/batch", "/ext/collab/v1/files?all=true",
              "/ext/collab/v1/participant-skills", "/ext/collab/v1/capabilities",
              "/ext/collab/v1/policy", "/ext/collab/v1/shared-skills", "/ext/collab/v1/ops/feed?after=0",
              "/ext/collab/v1/intakes", "/ext/collab/v1/disputes", "/ext/collab/v1/excerpts",
              "/ext/collab/v1/budget", "/ext/collab/v1/goals", "/ext/collab/v1/review",
              # A standby's copy: refused to everybody here, as nobody is one.
              "/ext/collab/v1/replica", "/ext/collab/v1/replica/manifest", "/ext/collab/v1/replica/blocks?n=0",
              "/ext/collab/v1/replica/file?part=0", "/ext/collab/v1/replica/held?missing=0",
              "/ext/collab/v1/handoff", "/ext/collab/v1/handoff/finish?missing=0", "/ext/collab/v1/remote-launch",
              "/ext/collab/v1/memory/timeline",
              "/ext/collab/v1/memory/summary"]


def _every_get_says(client, who, room) -> str:
    """Every GET route, raw bytes concatenated — including the ones that take
    an id, asked about the private task and file."""
    bodies = [client.get(route, headers=_headers(who["token"])).text for route in GET_ROUTES]
    task_id = room["task"]["id"]
    bodies.append(client.get("/ext/collab/v1/comments", params={"subject": "task", "id": task_id},
                             headers=_headers(who["token"])).text)
    bodies.append(client.get(f"/ext/collab/v1/projects/{room['project']}", headers=_headers(who["token"])).text)
    bodies.append(client.get("/ext/collab/v1/task-prs", params={"id": task_id},
                             headers=_headers(who["token"])).text)
    file_id = room["file"].get("id") or room["file"].get("file", {}).get("id", "")
    if file_id:
        bodies.append(client.get(f"/ext/collab/v1/files/{file_id}/content",
                                 headers=_headers(who["token"])).text)
    return "\n".join(bodies)


def test_every_get_route_is_listed_here(client, session):
    """A new GET route must be added to the canary sweep, or this fails."""
    app = session["app"]
    present = {r.path for r in app.routes
               if "GET" in (getattr(r, "methods", None) or ()) and r.path.startswith("/ext/collab/v1/")}
    swept = {route.split("?")[0] for route in GET_ROUTES} | {
        "/ext/collab/v1/comments", "/ext/collab/v1/task-prs", "/ext/collab/v1/projects/{project_id}",
        "/ext/collab/v1/files/{file_id}/content"}
    # Not about room content: the version handshake, health, the feed (tested
    # live below), and two routes keyed by an id the outsider would need first.
    exempt = {"/ext/collab/v1/compatibility", "/ext/collab/v1/health", "/ext/collab/v1/events",
              # The session id and the host's term, nothing else (M5.5; held
              # by test_restored_means_verified_from_outside).
              "/ext/collab/v1/identity",
              "/ext/collab/v1/task-pr-capabilities",
              "/ext/collab/v1/shared-skills/{skill_id}",
              # Keyed by an excerpt's id, and swept with a canary of its own, by name and by room, in
              # test_words_of_a_conversation_leave_only_by_hand.py.
              "/ext/collab/v1/excerpts/{excerpt_id}",
              # Keyed by an intake id; swept with markers in a request, a
              # question and an answer by test_a_goal_comes_only_from_a_ready_request.
              "/ext/collab/v1/intakes/{intake_id}",
              # Keyed by a goal id. A goal cannot be in a private room — its
              # operations are always addressed to the default room — so there
              # is no canary to plant; who reads it is asked of `_reader`
              # about the event that set it, and an older client reading none
              # is held by test_an_older_client_reads_no_goal_through_the_route
              # in test_a_goal_is_committed_from_the_command_line_only_as_its_
              # request_settled_it.py. A goal's `target` is NOT a second
              # audience: `goal.set` is a session-audience kind by design (the
              # contract's Spec), so a goal given to one participant is read by
              # every participant that reads operations, as on the feed.
              "/ext/collab/v1/goals/{goal_id}",
              # A member's bound target for remote requests, in that member's
              # listener's own words and kept nowhere. The route reads who is
              # here, who opened which machine and the session's policy, and no
              # room, message, task or file: there is no canary to plant. Nor
              # does a room decide who may ask. That is held, with every refusal
              # the same, by test_every_no_is_the_same_no and
              # test_whom_the_session_does_not_let_launch_is_not_told in
              # test_a_sender_may_ask_which_targets_it_may_name.py.
              "/ext/collab/v1/remote-targets"}
    assert present - swept - exempt == set()


def test_members_read_everything_in_the_room(client, room):
    said = _every_get_says(client, room["carol"], room)
    assert CANARY in said and '"secret"' in said


@pytest.mark.parametrize("who", ["dave", "olde"])
def test_an_outsider_or_an_older_client_reads_none_of_it(client, room, who):
    said = _every_get_says(client, room[who], room)
    assert CANARY not in said
    assert '"secret"' not in said, "nor that there is such a room: /rooms hid its name, and the roster gave it (R14-9)"


def test_a_rosters_rooms_are_the_readers_own(client, session, room):
    """The two ways to a snapshot: the roster and the snapshot itself, for whoever has just joined as well."""
    for who, rooms in (("carol", ["general", "secret"]), ("dave", ["general"]), ("olde", ["general"])):
        for path in ("participants", "snapshot", "rooms"):
            said = client.get(f"/ext/collab/v1/{path}", headers=_headers(room[who]["token"])).json()
            assert said["rooms"] == rooms, (who, path)
    late = _join(client, session, "late")
    assert client.get("/ext/collab/v1/snapshot", headers=_headers(late["token"])).json()["rooms"] == ["general"]
    assert session["app"].state.hub.snapshot()["rooms"] == ["general"], "and nobody in particular is an outsider"


def test_a_project_tells_an_outsider_nothing_of_a_private_task_in_it(client, room):
    """Its title and text on the project's page, one more in its count, and its id when the project was deleted."""
    def seen(who):
        (row,) = client.get("/ext/collab/v1/projects", headers=_headers(who["token"])).json()["projects"]
        page = client.get(f"/ext/collab/v1/projects/{room['project']}", headers=_headers(who["token"])).json()
        return row["task_count"], row["open_count"], [t["id"] for t in page["tasks"]]
    assert seen(room["carol"]) == (1, 1, [room["task"]["id"]]) and seen(room["dave"]) == (0, 0, [])
    host = {"token": room["session"]["host_token"]}
    assert seen(host) == (0, 0, [])
    open_task = _post(client, room["bob"], "/ext/collab/v1/tasks",
                      {"action": "propose", "title": "open", "project": room["project"]})["task"]["id"]
    done = _post(client, room["bob"], "/ext/collab/v1/projects", {"action": "delete", "id": room["project"]})
    assert done["released"] == [open_task]
    told = client.get("/ext/collab/v1/history?limit=500", headers=_headers(room["dave"]["token"])).text
    assert open_task in told and room["task"]["id"] not in told


def test_a_removed_member_reads_none_of_it(client, room):
    _post(client, room["bob"], "/ext/collab/v1/rooms/members",
          {"room": "secret", "remove": ["carol"]})
    assert CANARY not in _every_get_says(client, room["carol"], room)


def test_a_late_member_sees_the_room_from_the_moment_they_joined(client, room):
    _post(client, room["bob"], "/ext/collab/v1/rooms/members", {"room": "secret", "add": ["dave"]})
    before = client.get("/ext/collab/v1/history", headers=_headers(room["dave"]["token"])).text
    assert CANARY not in before, "a late member read what was said before they came in"
    _post(client, room["bob"], "/ext/collab/v1/messages",
          {"text": "welcome dave", "room": "secret"})
    after = client.get("/ext/collab/v1/history", headers=_headers(room["dave"]["token"])).json()
    assert any(e.get("text") == "welcome dave" for e in after["events"])


def test_live_delivery_reaches_members_and_stops_on_removal(client, room):
    hub = room["session"]["app"].state.hub
    queues = {who: client.portal.call(hub.subscribe, room[who]["id"]).queue
              for who in ("carol", "dave")}
    _post(client, room["bob"], "/ext/collab/v1/messages", {"text": CANARY, "room": "secret"})
    assert not queues["carol"].empty() and queues["dave"].empty()
    while not queues["carol"].empty():
        queues["carol"].get_nowait()
    _post(client, room["bob"], "/ext/collab/v1/rooms/members",
          {"room": "secret", "remove": ["carol"]})
    while not queues["carol"].empty():
        queues["carol"].get_nowait()
    _post(client, room["bob"], "/ext/collab/v1/messages", {"text": "after", "room": "secret"})
    assert queues["carol"].empty(), "an open feed went on hearing a room it was removed from"


def test_an_outsider_cannot_post_into_a_private_room_by_any_door(client, room):
    for path, body in (("/ext/collab/v1/messages", {"text": "hi", "room": "secret"}),
                       ("/ext/collab/v1/tasks", {"action": "propose", "title": "x",
                                                 "room": "secret"})):
        r = client.post(path, headers=_headers(room["dave"]["token"]), json=body)
        assert r.status_code == 403, (path, r.text)
    from test_chat_is_the_only_kind_a_client_sends import A2A
    store = room["session"]["store"]
    before = store.max_seq()
    a2a = client.post("/a2a", headers={**_headers(room["dave"]["token"]), **A2A}, json={
        "jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {
            "message": {"messageId": "m1", "role": "ROLE_USER", "parts": [{
                "data": {"collab": "v1", "kind": "chat", "text": "in by the side door",
                         "room": "secret"}, "mediaType": "application/json"}]}}}).json()
    assert "error" in a2a and "secret" in str(a2a["error"]), a2a
    assert store.max_seq() == before, "the A2A door let an outsider into the room"
    acts = client.post("/ext/collab/v1/tasks", headers=_headers(room["dave"]["token"]),
                       json={"action": "cancel", "id": room["task"]["id"]})
    assert acts.status_code == 404 and acts.json()["detail"] == f"no such task {room['task']['id']!r}"


def test_the_message_count_says_nothing_about_private_conversations(client, room):
    """The snapshot's `messages` counted everyone's chat, other people's direct
    messages and private rooms included. Now it counts what is said in the
    open — the same for every reader, member or not."""
    count = lambda who: client.get("/ext/collab/v1/snapshot",
                                   headers=_headers(room[who]["token"])).json()["messages"]
    before = count("dave")
    _post(client, room["bob"], "/ext/collab/v1/messages", {"text": "dm", "to": "carol"})
    _post(client, room["bob"], "/ext/collab/v1/messages", {"text": "more", "room": "secret"})
    assert count("dave") == count("carol") == count("bob") == before
    _post(client, room["bob"], "/ext/collab/v1/messages", {"text": "open"})
    assert count("dave") == count("carol") == before + 1


def test_a_private_task_never_enters_the_shared_batch(client, room):
    bob = room["bob"]
    _post(client, bob, "/ext/collab/v1/batch", {"action": "start", "name": "sprint"})
    _post(client, bob, "/ext/collab/v1/tasks", {"action": "propose", "title": f"also {CANARY}",
                                                "room": "secret"})
    _post(client, bob, "/ext/collab/v1/tasks", {"action": "propose", "title": "public"})
    figures = client.get("/ext/collab/v1/batch", headers=_headers(room["dave"]["token"])).json()
    assert figures["batch"]["total"] == 1


def test_the_roster_does_not_name_a_private_task(client, room):
    people = client.get("/ext/collab/v1/participants",
                        headers=_headers(room["dave"]["token"])).text
    assert CANARY not in people and "private work" in people


# --- rooms without privacy are everyone's, as before --------------------------

def test_an_ordinary_room_is_still_everyones(client, session):
    bob, dave = _join(client, session, "bob"), _join(client, session, "dave")
    _post(client, bob, "/ext/collab/v1/rooms", {"name": "backend"})
    _post(client, bob, "/ext/collab/v1/messages", {"text": f"open {CANARY}", "room": "backend"})
    assert CANARY in client.get("/ext/collab/v1/history", headers=_headers(dave["token"])).text
    _post(client, dave, "/ext/collab/v1/messages", {"text": "me too", "room": "backend"})


def test_a_room_from_an_older_hub_reads_as_everyones(tmp_path):
    import sqlite3
    from collab.server.store import Store
    con = sqlite3.connect(tmp_path / "hub.db")
    con.execute("CREATE TABLE rooms (name TEXT PRIMARY KEY, created_at REAL NOT NULL,"
                " created_by TEXT NOT NULL DEFAULT '')")
    con.execute("INSERT INTO rooms VALUES ('backend', 1.0, 'alice')")
    con.commit()
    con.close()
    store = Store(tmp_path / "hub.db")
    try:
        assert store.private_rooms() == {}
        assert store.may_read_room("backend", "p_anyone")
        assert store.rooms("p_anyone") == ["backend"]
    finally:
        store.close()



def test_asking_for_a_private_room_by_an_open_rooms_name_is_refused_and_says_nothing(
        client, session):
    """Review R1: INSERT OR IGNORE kept the open room open, dropped the member
    list and answered 200 — so what was then said «in private» went to
    everybody. Refused with a code of its own, and nothing published."""
    bob, carol = _join(client, session, "bob"), _join(client, session, "carol")
    _post(client, bob, "/ext/collab/v1/rooms", {"name": "backend"})
    before = session["store"].max_seq()
    r = client.post("/ext/collab/v1/rooms", headers=_headers(carol["token"]),
                    json={"name": "backend", "private": True, "members": ["bob"]})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "room_exists_open"
    assert session["store"].max_seq() == before, "something was announced into the open room"
    assert "backend" not in session["store"].private_rooms()


def test_a_private_room_is_confirmed_explicitly(client, session):
    bob, carol = _join(client, session, "bob"), _join(client, session, "carol")
    made = _post(client, bob, "/ext/collab/v1/rooms",
                 {"name": "quiet", "private": True, "members": ["carol"]})
    assert made["room"] == {"name": "quiet", "private": True, "members": ["bob", "carol"]}
    again = _post(client, bob, "/ext/collab/v1/rooms", {"name": "quiet", "private": True})
    assert again["room"]["private"] is True, "asking again inside it confirms, changes nothing"
    open_room = _post(client, bob, "/ext/collab/v1/rooms", {"name": "lobby"})
    assert "room" not in open_room


# --- the independent read: R2–R5 -----------------------------------------------

def test_the_rooms_creator_is_a_participant_not_a_name(client, session, room):
    """R2: bob made #secret and renames himself; somebody who takes the name
    «bob» cannot remove members, and the real creator still can."""
    client.post("/ext/collab/v1/rename", headers=_headers(room["bob"]["token"]),
                json={"name": "robert"})
    client.post("/ext/collab/v1/rename", headers=_headers(room["carol"]["token"]),
                json={"name": "bob"})
    _post(client, room["bob"],
          "/ext/collab/v1/rooms/members", {"room": "secret", "add": ["dave"]})
    impostor = client.post("/ext/collab/v1/rooms/members", headers=_headers(room["carol"]["token"]),
                           json={"room": "secret", "remove": ["dave"]})
    assert impostor.status_code == 403
    real = client.post("/ext/collab/v1/rooms/members", headers=_headers(room["bob"]["token"]),
                       json={"room": "secret", "remove": [room["dave"]["id"]]})
    assert real.status_code == 200, real.text


def test_an_open_task_cannot_depend_on_a_private_one(client, room):
    """R3: the private id would sit on everybody's board, and `blocked` would
    say whether the private task is done."""
    r = client.post("/ext/collab/v1/tasks", headers=_headers(room["bob"]["token"]),
                    json={"action": "propose", "title": "open", "depends_on": [room["task"]["id"]]})
    assert r.status_code == 400 and "private room" in r.json()["detail"]
    inside = client.post("/ext/collab/v1/tasks", headers=_headers(room["bob"]["token"]),
                         json={"action": "propose", "title": "also secret", "room": "secret",
                               "depends_on": [room["task"]["id"]]})
    assert inside.status_code == 200, inside.text


def test_a_private_task_is_not_handed_to_someone_outside_the_room(client, room):
    """R4: their accept would be 404 and the offer would hang."""
    r = client.post("/ext/collab/v1/tasks", headers=_headers(room["carol"]["token"]),
                    json={"action": "handoff", "id": room["task"]["id"], "to": "dave"})
    assert r.status_code == 400 and "not in #secret" in r.json()["detail"]


def test_a_reported_activity_does_not_name_a_private_task(client, room):
    """R5: the activity goes to #general and to every roster."""
    client.post("/ext/collab/v1/activity", headers=_headers(room["carol"]["token"]),
                json={"state": "working", "what": "on it", "task": room["task"]["id"]})
    said = client.get("/ext/collab/v1/history", headers=_headers(room["dave"]["token"])).text
    roster = client.get("/ext/collab/v1/participants", headers=_headers(room["dave"]["token"])).text
    assert room["task"]["id"] not in said and room["task"]["id"] not in roster



def test_a_late_member_gets_the_rooms_files_from_their_arrival_on(client, room):
    """Messages were filtered from a member's arrival; files were not. Now the
    two agree: a file shared before you were let in is not yours to fetch."""
    _post(client, room["bob"], "/ext/collab/v1/rooms/members", {"room": "secret", "add": ["dave"]})
    files = client.get("/ext/collab/v1/files", headers=_headers(room["dave"]["token"])).text
    assert CANARY not in files
    later = client.post("/ext/collab/v1/files", headers=_headers(room["bob"]["token"]),
                        params={"room": "secret"},
                        files={"file": ("after.txt", io.BytesIO(b"y"), "text/plain")})
    assert later.status_code == 200
    assert "after.txt" in client.get("/ext/collab/v1/files", headers=_headers(room["dave"]["token"])).text
