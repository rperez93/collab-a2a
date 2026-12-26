"""A participant removed while its feed is being opened hears nothing more (review V1).

The events route authenticates, hops to a thread to touch the participant,
and only then subscribes. A kick landing in that hop found no subscription to
close; the one made a moment later was never closed, and the removed
participant's open stream went on receiving the room — probed on a live
server: «removed» answered 200, and a public line posted afterwards arrived.
"""

from __future__ import annotations

import json
import threading
import time

import httpx


def _headers(token: str) -> dict[str, str]:
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
            "Authorization": f"Bearer {token}"}


def test_a_kick_inside_the_subscribe_hop_closes_the_feed(live_server, monkeypatch):
    base, store = live_server["base"], live_server["store"]
    host = _headers(live_server["host_token"])
    with httpx.Client(base_url=base) as http:
        bob = http.post("/ext/collab/v1/join", json={
            "protocol_major": 2, "version": "2.0.0", "invite": live_server["invite"],
            "name": "bob", "hello": {}}).json()
    real_touch = store.touch

    def touch_then_kicked(participant_id):
        # The window the probe widened: authenticated, not yet subscribed,
        # and removed right now.
        real_touch(participant_id)
        if participant_id == bob["id"]:
            store.revoke(participant_id)
    monkeypatch.setattr(store, "touch", touch_then_kicked)

    frames: list[str] = []
    done = threading.Event()

    def listen():
        try:
            with httpx.stream("GET", base + "/ext/collab/v1/events?since=0",
                              headers=_headers(bob["token"]), timeout=10) as stream:
                for line in stream.iter_lines():      # the hub ends the stream after «closed»
                    frames.append(line)
        except httpx.HTTPError:
            pass
        finally:
            done.set()

    threading.Thread(target=listen, daemon=True).start()
    time.sleep(1.0)
    httpx.post(base + "/ext/collab/v1/messages", headers=host,
               json={"text": "zqAFTERkick said to the room"})
    assert done.wait(10), "the removed participant's feed stayed open"
    said = "\n".join(frames)
    assert "zqAFTERkick" not in said
    assert "event: closed" in said and "revoked" in said


def test_a_feed_closed_mid_replay_stops_replaying(tmp_path):
    """The replay loop checks the subscription before each page and event."""
    import asyncio
    from collab.server.hub import Hub
    from collab.server.store import Store
    store = Store(tmp_path / "hub.db")
    try:
        bob = store.add_participant("bob", "t")
        hub = Hub(store, session_id="s", host_name="bob")
        store.revoke(bob.id)
        sub = asyncio.run(hub.subscribe(bob.id))
        assert sub.close_reason == "revoked" and sub.queue.get_nowait() is None
        assert bob.id not in hub.connected()
    finally:
        store.close()


def test_live_replay_and_history_hand_each_reader_the_same_events(client, session, monkeypatch):
    """Review V2: one predicate for every reader. For a mix of events — an open
    line, a direct message, a private room's line, a wake naming a
    participant, a goal acknowledgement for two parties — what each reader
    receives LIVE is exactly what replay and history give it."""
    from collab import orchestration_schema as schema
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    session["store"].set_policy("shared", set_by="test")

    def join(name, orchestration=True):
        hello = {"machine_id": "m_00000000000000aa"}
        if orchestration:
            hello["orchestration"] = 1
        return client.post("/ext/collab/v1/join", json={
            "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
            "name": name, "hello": hello}).json()
    people = {n: join(n) for n in ("ann", "bob", "cal")}
    people["old"] = join("old", orchestration=False)
    hub = session["app"].state.hub
    queues = {n: client.portal.call(hub.subscribe, p["id"]).queue for n, p in people.items()}
    start = session["store"].max_seq()
    h = lambda n: _headers(people[n]["token"])

    client.post("/ext/collab/v1/messages", headers=h("ann"), json={"text": "open"})
    client.post("/ext/collab/v1/messages", headers=h("ann"), json={"text": "dm", "to": "bob"})
    client.post("/ext/collab/v1/rooms", headers=h("ann"),
                json={"name": "inner", "private": True, "members": ["bob"]})
    client.post("/ext/collab/v1/messages", headers=h("ann"), json={"text": "inner", "room": "inner"})
    client.post("/ext/collab/v1/ops", headers=h("ann"), json={
        "op_id": schema.new_op_id(), "kind": "wake.request", "session": "s_test",
        "target": {"participant": people["bob"]["id"]}, "body": {"reason": "review"}})
    goal = client.post("/ext/collab/v1/ops", headers=h("ann"), json={
        "op_id": schema.new_op_id(), "kind": "goal.set", "session": "s_test",
        "body": {"objective": "x"}, "target": {"participant": people["bob"]["id"]}}).json()
    client.post("/ext/collab/v1/ops", headers=h("bob"), json={
        "op_id": schema.new_op_id(), "kind": "goal.ack", "session": "s_test",
        "body": {"goal_id": goal["operation"]["goal_id"], "revision": 1, "stage": "stored"}})
    client.post("/ext/collab/v1/ops", headers=h("ann"), json={
        "op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_test",
        "target": {"participant": people["bob"]["id"]},
        "body": {"agent_kind": "codex", "brief": "review"}})
    made = client.post("/ext/collab/v1/ops", headers=h("ann"), json={
        "op_id": schema.new_op_id(), "kind": "intake.create", "session": "s_test",
        "body": {"text": "a private request"}, "target": {"participant": people["bob"]["id"]}}).json()
    client.post("/ext/collab/v1/ops", headers=h("bob"), json={
        "op_id": schema.new_op_id(), "kind": "intake.claim", "session": "s_test",
        "body": {"intake": {"id": made["operation"]["intake_id"], "revision": 1}}})

    seen: dict[str, set] = {}
    for name in people:
        live = set()
        while not queues[name].empty():
            item = queues[name].get_nowait()
            if item is not None and (item.seq or 0) > start:
                live.add(item.seq)
        replay = {e["seq"] for e in client.get(f"/ext/collab/v1/replay?after={start}",
                                               headers=h(name)).json()["events"]}
        history = {e["seq"] for e in client.get("/ext/collab/v1/history?limit=500",
                                                headers=h(name)).json()["events"] if e["seq"] > start}
        assert live == replay == history, (name, live, replay, history)
        seen[name] = live
    # And the shapes really differ by reader, or the agreement proves nothing:
    # the intake events reach ann and bob only, the operations no older client.
    assert seen["ann"] - seen["cal"] and seen["cal"] - seen["old"]
