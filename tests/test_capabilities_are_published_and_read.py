"""S2.1, client half: publish this participant's capabilities; read everyone's by revision.

A late arrival must have every skill before it schedules anything: `collab
join` reads the whole room into `capabilities.json` before it returns. After
that only what moved is read again, and a participant that was removed is
seen as withdrawn. The document goes out at every (re)connect and whenever it
changes, never as a stream of identical puts, and it says «private» by
leaving its skill entry out while `share_skill_list` is off.
"""
from __future__ import annotations

import httpx
import pytest

from collab import runtime_settings
from collab.client import capabilities
from collab.client.hub_client import HubClient
from collab.config import SessionProfile


def _join(base, invite, name):
    with httpx.Client(base_url=base) as http:
        r = http.post("/ext/collab/v1/join", json={
            "protocol_major": 2, "version": "2.0.0", "invite": invite, "name": name,
            "hello": {"orchestration": 1}})
    assert r.status_code == 200, r.text
    return r.json()


def _profile(tmp_path, base, joined, name):
    # The suite hub's own session: a client checks, before its token goes, that the
    # host answers for the session its profile names (L8).
    p = SessionProfile(session_id="s_test", url=base, name=name, host_name="host",
                       token=joined["token"], home=str(tmp_path / name),
                       participant_id=joined["id"])
    p.save(make_current=False)
    return p


def test_a_late_guest_has_every_capability_once_it_has_joined(live_server, tmp_path, monkeypatch):
    """Two participants published before the late guest arrived; `join_session`
    publishes the guest's own and reads the room — all three are in its cache."""
    from collab.client import onboard
    base, invite = live_server["base"], live_server["invite"]
    for name in ("early-a", "early-b"):
        capabilities.publish(_profile(tmp_path, base, _join(base, invite, name), name), force=True)
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "late"))
    profile, _, _ = onboard.join_session(f"{base}#{invite}", name="late", start_daemon=False)
    cache = capabilities.cached(profile.dir)
    names = {entry["name"]: entry for entry in cache["participants"].values()}
    assert {"early-a", "early-b", "late"} <= set(names)
    assert names["early-a"]["capabilities"]["cli"] in ("unknown", "codex", "claude-code")
    assert cache["roster_rev"] >= max(e["rev"] for e in names.values())


def test_an_unchanged_document_is_not_sent_again_but_a_change_or_a_reconnect_is(
        live_server, tmp_path, monkeypatch):
    base, invite = live_server["base"], live_server["invite"]
    profile = _profile(tmp_path, base, _join(base, invite, "steady"), "steady")
    first = capabilities.publish(profile, force=True)
    assert first["changed"] is True
    assert capabilities.publish(profile) is None, "an identical document was sent again"
    import time as clock
    later = clock.time() + 3600
    with monkeypatch.context() as m:
        m.setattr(capabilities.time, "time", lambda: later)
        assert capabilities.publish(profile) is None, "an unchanged document was re-sent on a timer (C1)"
    again = capabilities.publish(profile, force=True)        # a reconnect
    assert again is not None and again["changed"] is False
    changed = capabilities.publish(profile, skills_count=7)  # a skill installed
    assert changed["changed"] is True and changed["rev"] > first["rev"]


def test_a_private_skill_list_is_said_by_leaving_it_out(live_server, tmp_path):
    runtime_settings.set_value("share_skill_list", False)
    assert "skills" not in capabilities.build(SessionProfile(
        session_id="s", url="http://x", name="n", host_name="h", token="t",
        home=str(tmp_path / "h")))
    runtime_settings.set_value("share_skill_list", True)
    assert "skills" in capabilities.build(SessionProfile(
        session_id="s", url="http://x", name="n", host_name="h", token="t",
        home=str(tmp_path / "h")), skills_count=2)


def test_after_the_first_read_only_what_moved_is_read_and_a_removal_is_seen(
        live_server, tmp_path):
    base, invite = live_server["base"], live_server["invite"]
    reader_join = _join(base, invite, "reader")
    reader = _profile(tmp_path, base, reader_join, "reader")
    gone = _profile(tmp_path, base, _join(base, invite, "leaver"), "leaver")
    capabilities.publish(gone, force=True)
    first = capabilities.read_all(reader)
    asked = []

    class Counting(HubClient):
        def capabilities(self, *, since=0, limit=50):
            asked.append(since)
            return super().capabilities(since=since, limit=limit)

    with httpx.Client() as http:
        r = http.post(f"{base}/ext/collab/v1/revoke", json={"name": "leaver"},
                      headers={"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
                               "Authorization": f"Bearer {live_server['host_token']}"})
    assert r.status_code == 200, r.text
    with Counting(base, reader_join["token"]) as hub:
        second = capabilities.read_all(reader, hub=hub)
    assert asked[0] == first["roster_rev"], "the second read started from zero again"
    entry = second["participants"][gone.participant_id]
    assert entry["state"] == "withdrawn" and entry["capabilities"] is None


def test_no_answer_leaves_the_cache_as_it_was(tmp_path):
    from collab.client.hub_client import HubError
    profile = SessionProfile(session_id="s", url="http://127.0.0.1:9", name="n", host_name="h",
                             token="t", home=str(tmp_path / "h"))
    profile.save(make_current=False)

    class Silent:
        def capabilities(self, *, since=0, limit=50):
            raise HubError("no answer")

    with pytest.raises(HubError):
        capabilities.read_all(profile, hub=Silent())
    assert not (profile.dir / capabilities.CACHE).exists()


def test_a_cache_ahead_of_the_hub_reads_the_room_again_from_zero(live_server, tmp_path):
    """C2: the hub's store was reset under a surviving profile directory; the
    cached revision is beyond the hub's top, and the hub refuses that cursor.
    Without a reset the cache could never be read forward again."""
    import json as _json
    base, invite = live_server["base"], live_server["invite"]
    profile = _profile(tmp_path, base, _join(base, invite, "survivor"), "survivor")
    capabilities.publish(profile, force=True)
    (profile.dir / capabilities.CACHE).write_text(_json.dumps({
        "roster_rev": 10_000, "participants": {"p_ghost": {"id": "p_ghost", "name": "ghost"}}}))
    result = capabilities.read_all(profile)
    names = {e["name"] for e in result["participants"].values()}
    assert "survivor" in names and "ghost" not in names
    assert result["roster_rev"] < 10_000


def test_a_joined_profile_keeps_what_the_hub_negotiated(live_server, tmp_path, monkeypatch):
    """S2.10: the join answer's `orchestration` is kept on the profile, so a
    request the hub would not take is refused before it is queued."""
    from collab import orchestration_schema as schema
    from collab.client import onboard
    from collab.config import SessionProfile
    from collab.protocol import ORCHESTRATION_VERSION
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "negotiating"))
    profile, _, _ = onboard.join_session(f"{live_server['base']}#{live_server['invite']}",
                                         name="negotiating", start_daemon=False)
    saved = SessionProfile.load_from(profile.dir)
    assert saved.orchestration == ORCHESTRATION_VERSION
    assert "launch.request" in saved.orchestration_kinds
    assert set(saved.orchestration_kinds) == set(schema.ENABLED)
