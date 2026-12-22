"""Who hosts is `profile.json`'s to say, and a handoff changes it under a running daemon.

Read once at start, it outlived the handoff: the daemon of the machine that gave
the session up still called itself the host, saved that back over the file, and
at the next drop would have started that machine's hub again.
"""
from __future__ import annotations

import json

import pytest

from collab import peers
from collab.client import daemon as d
from collab.config import SessionProfile
from collab.server.session import HubConfig
from whole_daemon import World, until


def _file(profile):
    return profile.dir / "profile.json"


def _hand_over(profile, hosts):
    record = json.loads(_file(profile).read_text())
    _file(profile).write_text(json.dumps({**record, "is_host": hosts}))


def test_a_running_daemon_follows_a_handoff_both_ways_and_never_writes_it_back(live_server, tmp_path, monkeypatch):
    monkeypatch.setattr(d, "STATUS_HEARTBEAT", 0.1)
    announced = []
    monkeypatch.setattr(peers, "announce", lambda **kw: announced.append(kw["role"]))
    world = World(live_server, tmp_path / "cal")

    def status():
        return json.loads((d.DaemonPaths(world.profile.dir).root / "status.json").read_text())

    def meanwhile(daemon):
        until(lambda: "guest" in announced, "a first beat")
        _hand_over(world.profile, True)
        until(lambda: status().get("is_host") is True, "it to say that it hosts")
        assert daemon.waker.is_host is True
        _hand_over(world.profile, False)
        daemon.profile.name = "an older name"           # so that the next roster read saves the profile
        until(lambda: json.loads(_file(world.profile).read_text())["name"] == "cal"
              and daemon.profile.name == "cal", "the profile saved")
        until(lambda: status().get("is_host") is False, "it to say that it does not")
        assert json.loads(_file(world.profile).read_text())["is_host"] is False
        announced.clear()
        until(lambda: len(announced) > 2, "more beats")
        assert set(announced) == {"guest"}

    world.run(meanwhile)


@pytest.fixture
def host(tmp_path):
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile = SessionProfile(session_id="s_h", url="http://127.0.0.1:1", name="ann", host_name="ann", token="t",
                                    is_host=True, home=str(tmp_path / "ann"), participant_id="p_ann")
    daemon.profile.save(make_current=False)
    return daemon


def test_a_save_for_a_new_address_does_not_make_a_former_host_one_again(host, monkeypatch):
    _hand_over(host.profile, False)
    monkeypatch.setattr(d.Daemon, "_hub_address", lambda self: "http://127.0.0.1:2")
    host._follow_url_change()
    saved = json.loads(_file(host.profile).read_text())
    assert saved["url"] == "http://127.0.0.1:2" and saved["is_host"] is False


def test_a_drop_after_the_handoff_starts_no_hub(host, monkeypatch):
    """The feed drops BECAUSE the host moved, before any beat has seen the file."""
    import asyncio
    from collab import routes
    asked = []
    monkeypatch.setattr(HubConfig, "load", lambda *a, **kw: asked.append(a))
    _hand_over(host.profile, False)

    async def drop(profile):
        host._stop.set()
        raise RuntimeError("the hub is gone")

    async def once():
        host._stop, host.failures, host.state = asyncio.Event(), 0, "live"
        monkeypatch.setattr(routes, "select", drop)
        monkeypatch.setattr(d.Daemon, "_follow_url_change", lambda self: None)
        monkeypatch.setattr(d.Daemon, "write_status", lambda self: None)
        await host._connect_forever()

    asyncio.run(once())
    assert asked == [], "it looked for its own hub to start it again"
    host.profile.is_host = True
    _hand_over(host.profile, True)
    asyncio.run(once())
    assert asked, "and a host still does"


@pytest.mark.parametrize("written", ["", "[]", "{}", '{"is_host": "no"}', '{"is_host": 0}', None])
def test_a_file_that_does_not_say_changes_nothing(host, written):
    if written is None:
        _file(host.profile).unlink()
    else:
        _file(host.profile).write_text(written)
    host._follow_role()
    assert host.profile.is_host is True
