"""D4 from the daemon lane: three figures the dashboard reads from status.json.

`pending_for_you` — what waits on this participant's human; `tunnel` — a
host's public address, with its age; `providers` — the worker's last provider
failure by class. All read locally (the status line and the dashboard never go
to the network), all content-free (no request arguments, no prompt, no ngrok
error text), and none of them can stop a heartbeat by failing.
"""
from __future__ import annotations

import json
import time

import pytest

from collab.client import daemon_figures as figures
from collab.client.inbox import Inbox
from collab.config import SessionProfile
from collab.protocol import KIND_CHAT, Envelope, now_iso


@pytest.fixture
def profile(tmp_path):
    p = SessionProfile(session_id="s_dash", url="http://127.0.0.1:1", name="alice",
                       host_name="alice", token="t", home=str(tmp_path / "home"),
                       participant_id="p_alice", is_host=True)
    p.save(make_current=False)
    return p


def _ask(inbox, seq, request_id, *, ts=None, args="--secret-argument"):
    inbox.record(Envelope(kind=KIND_CHAT, sender="bob", sender_id="p_bob", to="alice",
                          to_id="p_alice", seq=seq, ts=ts or now_iso(), text="please",
                          body={"skill_request": {"id": request_id, "skill": "deploy", "args": args}}))


def test_a_skill_request_for_me_is_pending_with_its_times_and_without_its_arguments(profile):
    inbox = Inbox(profile.dir)
    try:
        _ask(inbox, 1, "sr_0123456789ab")
        (row,) = figures.pending_for_you(profile, inbox)
    finally:
        inbox.close()
    assert {k: row[k] for k in ("kind", "id", "from", "state")} == {
        "kind": "skill_request", "id": "sr_0123456789ab", "from": "bob", "state": "pending"}
    assert row["expires_at"] - row["asked_at"] == 24 * 3600
    assert "secret-argument" not in json.dumps(row)


def test_an_answered_request_stays_briefly_with_its_answer_then_leaves(profile):
    inbox = Inbox(profile.dir)
    try:
        _ask(inbox, 1, "sr_0123456789ab")
        inbox.record(Envelope(kind=KIND_CHAT, sender="alice", sender_id="p_alice", to="bob",
                              to_id="p_bob", seq=2, text="declined",
                              body={"skill_response": {"id": "sr_0123456789ab", "state": "declined"}}))
        (row,) = figures.pending_for_you(profile, inbox)
        assert row["state"] == "declined"
        later = time.time() + figures.ANSWERED_FOR + 5
        assert figures.pending_for_you(profile, inbox, now=later) == []
    finally:
        inbox.close()


def _filled(profile, count, *, asks=()):
    """An inbox of `count` events as a session at work has them, with a request at each of `asks`."""
    inbox = Inbox(profile.dir)
    for seq in range(1, count + 1):
        if seq in asks:
            _ask(inbox, seq, f"sr_{seq:012x}")
        else:
            inbox.record(Envelope(kind=KIND_CHAT, sender="bob", sender_id="p_bob", seq=seq, text=f"note {seq}: the work goes on",
                                  body={"files": [f"src/{seq}.py"], "of": {"n": seq}}))
    return inbox


def test_a_status_makes_events_only_of_what_speaks_of_a_skill(profile):
    """ALL FIVE HUNDRED WERE MADE, TWICE, FOR EVERY STATUS: some 20,000 objects alive at once every three seconds, to find what is nearly never there, and a listener keeps
    the room for the most it ever needed (2026-12-28; the same in 2.5.1). Measured on Python 3.13: 1.3 MiB at the most and 10 ms
    of processor for each status before, 5 KiB and 0.5 ms now."""
    import tracemalloc
    from collab import skill_requests                         # loaded before it is measured  # noqa: F401
    inbox = _filled(profile, 620, asks=(100, 400))
    try:
        figures.pending_for_you(profile, inbox)
        tracemalloc.start()
        try:
            rows = figures.pending_for_you(profile, inbox)
            most = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    finally:
        inbox.close()
    print(f"\n{most / 1024:.0f} KiB at the most")
    assert [row["id"] for row in rows] == ["sr_000000000190"], "of the last 500 events, as `collab skills requests` reads them"
    assert most < 200 * 1024


def test_what_the_search_finds_is_what_reading_everything_finds(profile):
    """The answers too, of both strengths: one that the search passed over would leave a request «pending» that was answered."""
    from types import SimpleNamespace

    from collab.protocol import KIND_SYSTEM
    from collab.skill_requests import _skill_requests
    strong = {"skill_request": {"id": "sr_00000000aaaa", "skill": "deploy", "args": "", "required_strength": "strong"}}
    inbox = _filled(profile, 30, asks=(3, 5, 9))
    try:
        inbox.record(Envelope(kind=KIND_CHAT, sender="bob", sender_id="p_bob", to="alice", to_id="p_alice", seq=31, text="please", body=strong))
        inbox.record(Envelope(kind=KIND_SYSTEM, sender="alice", sender_id="p_alice", to="bob", to_id="p_bob", seq=32, text="",
                              body={"event": "skill-approval", "strong_skill_response": {"id": "sr_00000000aaaa", "state": "accepted", "strength": "strong",
                                                                                         "source_seq": 31, "digest": "0" * 64}}))
        inbox.record(Envelope(kind=KIND_CHAT, sender="alice", sender_id="p_alice", to="bob", to_id="p_bob", seq=33, text="done",
                              body={"skill_response": {"id": "sr_000000000005", "state": "declined"}}))
        # THE WORDS ALONE ARE NO REQUEST. A peer writes what is searched: in its text, as a value, deeper than where one stands, and with what SQL gives a meaning.
        ask = {"id": "sr_00000000bbbb", "skill": "deploy", "args": ""}
        for seq, text, body in ((34, 'he wrote "skill_request" in a sentence', {}), (35, "", {"note": "skill_request"}), (36, "", {"of": {"skill_request": ask}}),
                                (37, "' OR 1=1 -- % _ skill_request", {"skill_request": "sr_00000000bbbb"}), (38, "", {"skill_request": [ask]})):
            inbox.record(Envelope(kind=KIND_CHAT, sender="bob", sender_id="p_bob", to="alice", to_id="p_alice", seq=seq, text=text, body=body))
        assert len(inbox.holding(("skill_request", "skill_response"), 500)) == 3 + 3 + 5, "seen by the search, and judged after it"
        assert inbox.holding(("%", "' OR 1=1 --"), 500)[0].seq == 37 and not inbox.holding(("skill%request", "skill_reques_"), 500), "words, and no patterns"
        whole = _skill_requests(SimpleNamespace(history=lambda limit: inbox.all_events(limit)), profile)
        rows = figures.pending_for_you(profile, inbox)
    finally:
        inbox.close()
    assert [(r["id"], r["state"]) for r in rows] == [(r["id"], r["state"]) for r in whole] == [
        ("sr_000000000003", "pending"), ("sr_000000000005", "declined"), ("sr_000000000009", "pending"), ("sr_00000000aaaa", "accepted")]


def test_a_remote_prompt_awaiting_consent_is_listed_without_its_text(profile):
    from collab import remote_requests
    offer = remote_requests.make_offer(session_id="s_dash", sender_id="p_bob",
                                       recipient_id="p_alice", target="codex", kind="prompt",
                                       text="run the hidden instructions")
    assert remote_requests.Inbox(profile.dir).receive(offer, session_id="s_dash", sender_id="p_bob",
                                                      recipient_id="p_alice")
    inbox = Inbox(profile.dir)
    try:
        rows = figures.pending_for_you(profile, inbox)
    finally:
        inbox.close()
    (row,) = [r for r in rows if r["kind"] == "remote_prompt"]
    assert row["state"] == "pending" and row["from"] == "p_bob" and row["expires_at"]
    assert "hidden instructions" not in json.dumps(rows)


@pytest.mark.parametrize("fields,state", [
    ({"tunnel": "ngrok", "public_url": "https://x.example"}, "up"),
    ({"tunnel": "ngrok", "tunnel_error": "ERR_NGROK_108: https://secret.example in use"}, "error"),
    ({"tunnel": "ngrok"}, "absent"),
    ({"tunnel": "none"}, "none"),
])
def test_a_hosts_tunnel_is_its_state_and_age_and_an_error_only_by_class(profile, monkeypatch, fields, state):
    monkeypatch.setattr(figures, "_no_ngrok", lambda: False)        # or a runner without one answers for itself
    path = profile.dir / "hub.json"
    base = {"session_id": "s_dash", "host_name": "alice", "port": 1, "bind": "127.0.0.1",
            "invite": "y", "host_token": "x"}
    path.write_text(json.dumps({**base, **fields}))
    row = figures.tunnel(profile)
    assert row["state"] == state and row["age"] is not None
    assert "secret.example" not in json.dumps(row)
    if state == "error":
        assert row["error"] == "ERR_NGROK_108"


@pytest.mark.parametrize("fields, ngrok, failed", [
    ({}, False, False), ({"domain": "x.example", "domain_from": "default"}, False, False),
    ({}, True, True),                                                       # there, and it refused
    ({"domain": "x.example", "domain_from": "flag"}, False, True),          # somebody named an address
    ({"root_published": True}, False, True)])                               # and here links to one are out
def test_a_tunnel_that_nobody_asked_for_has_not_failed(profile, monkeypatch, fields, ngrok, failed):
    """On a machine without ngrok the plan said «none – this session stays on this machine», and after Enter HEALTH had two
    faults in red: «tunnel (proxy): failed» and «public route: UNREACHABLE». `collab status` had the second too."""
    from collab.client import public_route
    from collab.client.panels import Context, health
    monkeypatch.setattr(figures, "_no_ngrok", lambda: not ngrok)
    (profile.dir / "hub.json").write_text(json.dumps({
        "session_id": "s_dash", "host_name": "alice", "port": 1, "bind": "127.0.0.1", "invite": "y", "host_token": "x",
        "tunnel": "proxy", "tunnel_error": "shared proxy has no public tunnel", **fields}))
    status = {"tunnel": figures.tunnel(profile)}
    snapshot = {"route_check": {"state": "unreachable", "age_s": 3.0, "detail": "the tunnel is not running"}}
    said = health.said(Context(snapshot=snapshot, events=[], me_id="p", me_name="alice", now=0.0, status=status))
    lines = [(text, tone) for text, tone in said if text.startswith(("tunnel", "public route"))]
    if failed:
        assert [tone for _, tone in lines] == ["bad", "bad"] and "failed" in lines[0][0]
        assert "UNREACHABLE" in public_route.status_line(snapshot, status=status)
    else:
        assert lines == [("tunnel: none – this session stays on this machine", "dim")]
        assert public_route.status_line(snapshot, status=status) == ""


def test_a_guest_has_no_tunnel(profile):
    profile.is_host = False
    assert figures.tunnel(profile) is None


def test_the_workers_provider_health_is_its_class_and_when(profile):
    from collab import worker
    assert figures.providers(profile) == {"worker": None}
    store = worker.Store(profile.dir)
    store.bind_participant("claude-code")
    store.configure({"agent": "claude", "scope": "Coordinate"})
    store.health(error="Worker provider failed (rate limit): secret stderr", retry_at=123.0)
    health = figures.providers(profile)["worker"]
    assert (health["state"], health["error_class"], health["retry_at"]) == ("failing", "rate_limit", 123.0)
    assert "secret stderr" not in json.dumps(health)


def test_a_daemon_built_without_init_still_writes_the_figures(profile, monkeypatch):
    """Half the suite builds daemons with `__new__`; the cache has a class default."""
    from collab.client import daemon as d
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile = profile
    inbox = Inbox(profile.dir)
    monkeypatch.setattr(d.Daemon, "inbox", property(lambda self: inbox))
    try:
        out = daemon._dashboard_figures()
    finally:
        inbox.close()
    assert set(out) == {"pending_for_you", "tunnel", "providers", "diagnostics"}


def test_what_waits_in_the_outbox_is_on_the_dashboard(profile, monkeypatch):
    """S2.10: queued operations, the oldest's age, a hub's «wait until», and
    whether the outbox is full — absent while there is no outbox at all."""
    from collab.client import daemon as d
    from collab.client import operations
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile = profile
    inbox = Inbox(profile.dir)
    monkeypatch.setattr(d.Daemon, "inbox", property(lambda self: inbox))
    try:
        operations.Outbox(profile.dir).enqueue(
            {"op_id": "op_" + "1" * 32, "kind": "launch.request", "body": {}},
            now=time.time() - 300)
        out = daemon._dashboard_figures()
    finally:
        inbox.close()
    assert out["operations"]["queued"] == 1 and out["operations"]["oldest_age_s"] >= 299
    assert out["operations"]["full"] is False and out["operations"]["deferred_until"] is None


@pytest.mark.parametrize("fields, said", [
    ({}, False), ({"public_url": "https://x.example"}, True), ({"fixed_url": "https://x.example"}, True),
    ({"fixed_url": "https://x.example", "tunnel_error": "no ngrok"}, True)])
def test_an_address_that_no_tunnel_makes_is_not_passed_over(profile, monkeypatch, fields, said):
    """`collab standby serve --url` has one, led here by its owner. Taken with «no tunnel» for none at all, neither HEALTH nor
    `collab status` said that nobody had checked it yet."""
    from collab.client import public_route
    from collab.client.panels import Context, health
    monkeypatch.setattr(figures, "_no_ngrok", lambda: True)
    (profile.dir / "hub.json").write_text(json.dumps({
        "session_id": "s_dash", "host_name": "alice", "port": 1, "bind": "127.0.0.1", "invite": "y", "host_token": "x", "tunnel": "none", **fields}))
    status, snapshot = {"tunnel": figures.tunnel(profile)}, {"route_check": {"state": "unchecked"}}
    assert "x.example" not in json.dumps(status), "that there is one, and never which"
    assert "why" not in status["tunnel"], "«this session stays on this machine» would not be so"
    lines = [text for text, _ in health.said(Context(snapshot=snapshot, events=[], me_id="p", me_name="alice", now=0.0, status=status))]
    assert any(line.startswith("public route: not checked yet") for line in lines) is said, lines
    assert ("not checked yet" in public_route.status_line(snapshot, status=status)) is said
