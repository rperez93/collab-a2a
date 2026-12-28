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


def _as_the_handoff(profile, hosts, url, **name):
    """Role and address in one write, as `takeover` does on the new host and
    `host_role` on the old one; only the first writes the name."""
    record = json.loads(_file(profile).read_text())
    (tmp := _file(profile).with_suffix(".new")).write_text(json.dumps({**record, "is_host": hosts, "url": url, **name}))
    tmp.replace(_file(profile))


@pytest.mark.parametrize("hosts", [True, False], ids=["the new host", "the old host"])
def test_a_running_daemon_goes_to_the_new_hosts_address_and_never_writes_the_old_one_back(
        live_server, tmp_path, monkeypatch, hosts):
    """One hub under two addresses: which the daemon dials is what is asked.
    Which of several it would CHOOSE is `routes.select`'s, held by its own tests."""
    from collab import routes
    monkeypatch.setattr(d, "STATUS_HEARTBEAT", 0.1)
    world = World(live_server, tmp_path / "cal")
    world.profile.is_host = not hosts
    world.profile.save(make_current=False)
    monkeypatch.setattr(d.Daemon, "_revive_hub_if_host", lambda self: None)
    monkeypatch.setattr(d.Daemon, "_follow_url_change", lambda self: None)
    old, new, dialled = live_server["base"], live_server["base"].replace("127.0.0.1", "localhost"), []

    async def select(profile):
        dialled.append(profile.url)
        return profile.url

    monkeypatch.setattr(routes, "select", select)

    def meanwhile(daemon):
        assert daemon.profile.url == old
        _as_the_handoff(world.profile, hosts, new)
        until(lambda: dialled[-1] == new and daemon.state == "live", "the feed of the new host", 20)
        for name in ("one", "two"):                     # two saves, by way of the roster
            daemon.profile.name = name
            until(lambda: daemon.profile.name == "cal", "the profile saved", 20)
        written = json.loads(_file(world.profile).read_text())
        assert (written["url"], written["is_host"]) == (new, hosts)
        assert dialled.count(new) == 1, "it went on reconnecting"

    world.run(meanwhile)


def test_an_address_chosen_for_the_former_host_is_not_saved_over_the_new_one(host, monkeypatch):
    """The role is followed on a beat, while the feed's loop waits for an answer
    from the old address."""
    import asyncio
    from collab import routes
    calls = []

    async def select(profile):
        calls.append(profile.url)
        if len(calls) == 1:
            _as_the_handoff(host.profile, False, "http://127.0.0.1:2", host_name="bea")
            host._follow_role()
            return "http://127.0.0.1:1"
        host._stop.set()
        return ""

    async def once():
        host._stop, host.failures, host.state = asyncio.Event(), 0, "live"
        for name in ("_follow_url_change", "_revive_hub_if_host", "write_status"):
            monkeypatch.setattr(d.Daemon, name, lambda self: None)
        monkeypatch.setattr(routes, "select", select)
        await asyncio.wait_for(host._connect_forever(), 20)

    asyncio.run(once())
    host._save_profile()
    written = json.loads(_file(host.profile).read_text())
    assert calls == ["http://127.0.0.1:1", "http://127.0.0.1:2"]
    assert (written["url"], written["host_name"], written["is_host"]) == ("http://127.0.0.1:2", "bea", False)


@pytest.mark.parametrize("url", ["", None, 3, "file:///etc/passwd", "not an address"])
def test_an_address_that_is_none_is_not_taken_with_the_role(host, url):
    _as_the_handoff(host.profile, False, url)
    host._follow_role()
    assert host.profile.is_host is False and host.profile.url == "http://127.0.0.1:1"


def test_an_address_in_the_file_is_not_taken_without_a_change_of_role(host):
    """A command's older copy, saved over ours: the daemon knows better."""
    _as_the_handoff(host.profile, True, "http://127.0.0.1:9")
    host._follow_role()
    assert host.profile.url == "http://127.0.0.1:1"


@pytest.fixture
def host(tmp_path):
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile = SessionProfile(session_id="s_h", url="http://127.0.0.1:1", name="ann", host_name="ann", token="t",
                                    is_host=True, home=str(tmp_path / "ann"), participant_id="p_ann")
    daemon.profile.save(make_current=False)
    return daemon


def test_a_save_for_a_new_address_does_not_make_a_former_host_one_again(host, monkeypatch):
    """The handoff's address stands over the one just found, which is older news;
    after that, one that is found is saved as ever."""
    _as_the_handoff(host.profile, False, "http://127.0.0.1:3")
    monkeypatch.setattr(d.Daemon, "_hub_address", lambda self: "http://127.0.0.1:2")
    for url in ("http://127.0.0.1:3", "http://127.0.0.1:2"):
        host._follow_url_change()
        saved = json.loads(_file(host.profile).read_text())
        assert (saved["url"], saved["is_host"]) == (url, False)


def test_a_drop_after_the_handoff_starts_no_hub(host, monkeypatch):
    """The feed drops BECAUSE the host moved, before any beat has seen the file."""
    import asyncio
    from collab import routes
    asked = []
    monkeypatch.setattr(HubConfig, "load", lambda *a, **kw: asked.append(a))
    _hand_over(host.profile, False)

    async def drop(profile):
        raise RuntimeError("the hub is gone")

    async def once():
        host._stop, host.failures, host.state = asyncio.Event(), 0, "live"
        monkeypatch.setattr(routes, "select", drop)
        monkeypatch.setattr(d.Daemon, "_follow_url_change", lambda self: None)
        # STOPPED ONLY AFTER IT HAS LOOKED: one that is leaving already asks nothing any more, and starts no hub.
        monkeypatch.setattr(d.Daemon, "write_status", lambda self: host._stop.set())
        await host._connect_forever()

    asyncio.run(once())
    assert asked == [], "it looked for its own hub to start it again"
    host.profile.is_host = True
    _hand_over(host.profile, True)
    asyncio.run(once())
    assert asked, "and a host still does"
    asked.clear()

    async def drop_as_it_leaves(profile):
        host._stop.set()
        raise RuntimeError("the hub is gone")
    drop = drop_as_it_leaves
    asyncio.run(once())
    assert asked == [], "but not on its way out: that hub would be started by a listener that goes, from files that may be the next version's"


@pytest.mark.parametrize("written", ["", "[]", "{}", '{"is_host": "no"}', '{"is_host": 0}', None])
def test_a_file_that_does_not_say_changes_nothing(host, written):
    if written is None:
        _file(host.profile).unlink()
    else:
        _file(host.profile).write_text(written)
    host._follow_role()
    assert host.profile.is_host is True
