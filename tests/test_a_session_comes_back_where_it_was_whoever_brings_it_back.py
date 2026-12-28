"""A session whose hub has ended comes back on the port and the TLS port that it had, by whichever command.

Only `collab resume` handed the port on. A bare `collab` and `collab host` took one of chance: seen on 2026-12-27, twice of
two, 41266 -> 43950 -> 41992. The guest from elsewhere stayed «reconnecting» for good, and with the new link it was refused
its own name until the host kicked it. The TLS entrance moved every time, with `collab resume` too. ON 127.0.0.2: a guest who
comes by an address of the host's network is not on 127.0.0.1, where a plain `collab host` put a session back.
"""
from __future__ import annotations

import json
import logging
import os
import re
import signal
import socket
import subprocess
import sys
from types import SimpleNamespace

import pytest

from test_a_hosts_listener_brings_its_hub_back import _hub_of, _live, _until
from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import Person

#: What Enter at the plan of a bare `collab` does, up to the dashboard, which wants a terminal.
BARE = """
import sys
from collab import launch_cli as launch
launch.open_dashboard = lambda profile: 0
sys.exit(launch.run_bare(lambda: None, terminal="none", prompt=lambda text: "", out=print))
"""


HERE = "127.0.0.2"


def _back(ann, way, session):
    if way == "bare":
        return subprocess.run([sys.executable, "-c", BARE], cwd=ann.repo, env=ann.env, capture_output=True, text=True, timeout=90,
                              stdin=subprocess.DEVNULL)
    return ann(*{"host": ("host", "--no-update-check"), "resume": ("resume", session)}[way])


def _printed(done, at=HERE):
    """The port in the link that the host is told to share."""
    assert done.returncode == 0, done.stdout + done.stderr
    return int(re.search(rf"collab join http://{re.escape(at)}:(\d+)", done.stdout)[1])


def _up(ann):
    return _until(lambda: (hub := _hub_of(ann)) and hub["secure_port"] and hub, "the hub, with its TLS entrance")


def _ends(person, hub):
    """On purpose, by its pid, which `_hub_of` has seen to be that hub's: its listener does not bring it back."""
    os.kill(hub["pid"], signal.SIGTERM)
    _until(lambda: not os.path.exists(f"/proc/{hub['pid']}"), "the hub ended")


def _over(*people):
    for person in people:
        person("daemon", "stop")                            # FIRST: a listener brings back the hub that is ended
    for person in people:
        person("kill", "--all", "--yes")
    for person in people:
        person("daemon", "stop")


def _with_a_team(tmp_path):
    ann = Person(tmp_path, "ann")
    team = ann("config", "team", '[{"slot": "codex-1", "agent": "codex", "launch": "on_demand"}]')
    assert team.returncode == 0, team.stdout + team.stderr
    return ann


@pytest.fixture
def two(tmp_path):
    """ann's session with a team, its hub ended on purpose, and bob in it, who finds nothing of hers on a disk of his."""
    ann, bob = _with_a_team(tmp_path), Person(tmp_path, "bob")
    bob.env["COLLAB_PEERS_DIR"] = str(bob.home / "peers")
    try:
        done = ann("host", "--name", "ann", "--bind", HERE, "--no-tunnel", "--keep", "--no-update-check")
        assert done.returncode == 0, done.stdout + done.stderr
        first = _up(ann)
        done = bob("join", f"http://{HERE}:{first['port']}/#{first['invite']}", "--name", "bob", "--no-update-check")
        assert done.returncode == 0, done.stdout + done.stderr
        _until(lambda: _live(ann) and _live(bob), "both live")
        _ends(ann, first)
        _until(lambda: not _live(bob), "bob knows")
        yield ann, bob, first
    finally:
        _over(bob, ann)


@pytest.fixture
def ann(tmp_path):
    ann = _with_a_team(tmp_path)
    yield ann
    _over(ann)


pytestmark = pytest.mark.skipif(not os.path.exists("/proc/self/cmdline"), reason="a process is known by /proc here")
HOST = ("host", "--no-update-check", "--no-daemon", "--keep", "--no-tunnel")


@pytest.mark.parametrize("way", ["bare", "host", "resume"])
def test_the_guest_is_back_by_itself_on_the_address_and_ports_that_it_knows(two, way):
    ann, bob, first = two
    done = _back(ann, way, first["session_id"])
    assert _printed(done) == first["port"], done.stdout
    assert "is taken" not in done.stdout + done.stderr
    hub = _up(ann)
    assert [hub[k] for k in ("session_id", "bind", "port", "secure_port", "port_was")] == \
        [*(first[k] for k in ("session_id", "bind", "port", "secure_port")), 0]
    _until(lambda: _live(bob), "bob is back, with no command of his")
    assert bob("send", "here again").returncode == 0


def test_ports_that_others_have_by_now_are_left_to_them_said_and_taken_again_once_free(two):
    """Once moved it stayed moved, and `collab status` said no word of it any more; nobody was on the old port, and bob looked there."""
    ann, bob, first = two
    with socket.create_server((HERE, first["port"])), socket.create_server((HERE, first["secure_port"])):
        done = _back(ann, "bare", first["session_id"])
        port, said = _printed(done), done.stdout + done.stderr
        hub = _up(ann)
        assert port == hub["port"] != first["port"] and hub["secure_port"] != first["secure_port"]
        assert f"port {first['port']} is taken; this session is on port {port}" in said
        assert f"port {first['secure_port']}, on which members came in encrypted, is taken; it is {hub['secure_port']} now" in said, said
        words = f"the hub is on port {port} now; its guests look for {first['port']}, which each start tries first"
        assert words in ann("status").stdout
        _ends(ann, hub)
        done = _back(ann, "host", first["session_id"])
        assert _printed(done) == port and words in ann("status").stdout, "taken still: the one it was on last, and said as before"
        _ends(ann, _up(ann))
    done = _back(ann, "bare", first["session_id"])
    assert _printed(done) == first["port"] and "is taken" not in done.stdout and "look for" not in ann("status").stdout
    _until(lambda: _live(bob), "bob is back, who never heard of the other port")


def test_what_is_typed_and_what_is_begun_anew_is_not_taken_from_the_record(ann):
    """`--port 0` is «any free one»; it was taken for nothing typed."""
    assert ann(*HOST, "--name", "ann").returncode == 0
    first = _up(ann)
    _ends(ann, first)
    assert _printed(ann(*HOST, "--port", "0"), "127.0.0.1") != first["port"]
    now = _up(ann)
    assert (now["session_id"], now["port_was"]) == (first["session_id"], 0), "asked for: nobody is waited for at the old one"
    _ends(ann, now)
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        typed = free.getsockname()[1]
    assert _printed(ann(*HOST, "--port", str(typed)), "127.0.0.1") == typed
    _ends(ann, _up(ann))
    done = ann(*HOST, "--fresh")
    assert _printed(done, "127.0.0.1") not in (typed, first["port"]) and "is taken" not in done.stdout


@pytest.mark.parametrize("record, tls", [({"secure_port_was": 0}, True), ({"secure_port_was": 70000}, True), ({"secure_port_was": 0, "secure_port": 0, "entrance_port": "first"}, True), ({"secure_port_was": None, "secure_port": "x"}, False),
                                         ({"port_was": 70000, "port": -4}, True)])
def test_a_record_is_read_as_a_guess(ann, record, tls):
    """One from before `secure_port_was`, whose hub was killed, has the TLS port in `secure_port` alone; and 70000 there ended the hub."""
    assert ann(*HOST, "--name", "ann").returncode == 0
    first = _up(ann)
    _ends(ann, first)
    path = next(ann.home.rglob("sessions/*/hub.json"))
    if "entrance_port" in record:                       # what a build of 3.0 from before its release wrote
        record = {**record, "entrance_port": first["secure_port"]}
    path.write_text(json.dumps({**json.loads(path.read_text()), "secure_port": first["secure_port"], **record}))
    done = ann(*HOST)
    assert done.returncode == 0, done.stdout + done.stderr
    now = _up(ann)
    assert "entrance_port" not in now and (now["secure_port"] == first["secure_port"] or not tls)
    assert now["port"] == first["port"] or "port" in record


def test_after_a_restart_of_the_machine_enter_brings_back_the_session_on_the_screen(ann):
    """What the restart left is put right as `collab host` begins, which makes another session the most recent. Enter brought back
    that one, kept to this machine, on the address of the one shown, and under its host's name."""
    from collab.client import exclusive
    pids = {}
    for n in range(2):
        assert ann(*HOST, "--fresh", "--name", f"ann{n}").returncode == 0
        hub = _until(lambda: next((h for h in _hubs(ann).values() if h["session_id"] not in pids and h["ready_pid"]), None), "the hub")
        pids[hub["session_id"]] = hub["pid"]
        _ends(ann, hub)
    shown, other = sorted(pids)                             # they are put right in this order: the other one last, and so the most recent
    assert ann(*HOST, "--resume", shown, "--bind", HERE, "--name", "open-host").returncode == 0
    hub = _hubs(ann)[shown]
    pids[shown] = hub["pid"]
    _ends(ann, hub)
    for path in ann.home.rglob("sessions/*/hub.json"):      # both hubs ran as the machine went down
        at = path.stat()
        stamp = exclusive.Stamp(pid=pids[path.parent.name], boot="11111111-1111-1111-1111-111111111111").encode()
        path.write_text(json.dumps({**json.loads(path.read_text()), "pid": pids[path.parent.name], "pid_stamp": stamp}))
        os.utime(path, ns=(at.st_atime_ns, at.st_mtime_ns))
    done = _back(ann, "bare", "")
    assert f"session {shown} is saved, not running" in done.stdout and f"resumed {shown}" in done.stdout, done.stdout
    now = _hubs(ann)
    assert (now[shown]["bind"], now[other]["bind"]) == (HERE, "127.0.0.1")
    assert not os.path.exists(f"/proc/{now[other]['pid']}") or not now[other]["pid"]


def _hubs(person):
    return {path.parent.name: json.loads(path.read_text()) for path in person.home.rglob("sessions/*/hub.json")}


def test_of_two_starts_at_once_neither_calls_a_free_port_taken(ann):
    """The one that waited uses the other's hub, which went by what was typed there: «port X is taken», with X free, five times of five."""
    assert ann(*HOST, "--name", "ann").returncode == 0
    cli = "import sys; from collab.cli import main; sys.exit(main(sys.argv[1:]))"
    adopted = 0
    for n in range(4):
        hub = _up(ann)
        _ends(ann, hub)
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            typed = str(free.getsockname()[1])
        starts = [subprocess.Popen([sys.executable, "-c", cli, *HOST, *more], cwd=ann.repo, env=ann.env, text=True, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT) for more in (("--port", typed), ())]
        said = [one.communicate(timeout=90)[0] for one in starts]
        adopted += any("another command" in one for one in said)
        assert not any("is taken" in one for one in said), said
        assert _up(ann)["port_was"] == 0
    assert adopted, "or this looked at nothing"


@pytest.mark.parametrize("more, on", [({}, None), ({"no_tunnel": False, "public_url": "https://x.example"}, "127.0.0.1"), ({"no_tunnel": False, "proxy_seen": True}, "127.0.0.1"),
                                      ({"fixed_url": "https://x.example"}, "127.0.0.1"), ({"public_url": "https://x.example"}, None)])
def test_an_address_that_is_gone_refuses_only_a_session_whose_guests_come_by_it(monkeypatch, capsys, more, on):
    """A laptop's address changes from one network to the next, and its guests come by the tunnel: they lost nothing by that."""
    from collab import cli
    from collab.server import tunnel
    monkeypatch.setattr(tunnel, "ngrok_path", lambda: None)
    cfg = SimpleNamespace(**{"session_id": "s_1", "bind": "192.0.2.7", "fixed_url": "", "public_url": "", "proxy_seen": False, "tunnel": "none", "no_tunnel": True, **more})
    assert cli.where_it_was(cfg, no_tunnel=cfg.no_tunnel) == on
    said = "".join(capsys.readouterr())
    assert "192.0.2.7, which is not this machine's any more" in said
    assert ("nothing was started" in said and "--bind 127.0.0.1`" in said) if on is None else "public address as before" in said


def test_a_tls_port_that_the_hub_before_is_still_letting_go_of_is_waited_for(tmp_path, caplog):
    """Asked for once, it was lost to the session's own hub of a moment ago, and a firewall that was opened for it kept everybody out."""
    import threading

    from fastapi.testclient import TestClient

    from collab.server.app import create_app
    from collab.server.session import HubConfig
    from collab.server.store import Store
    theirs = socket.create_server(("127.0.0.1", 0))
    was = theirs.getsockname()[1]
    cfg = HubConfig(session_id="s", host_name="h", port=12345, bind="127.0.0.1", invite="i", host_token="t", home=str(tmp_path), secure_port_was=was)
    cfg.save()
    store = Store(cfg.db_path)
    app = create_app(store=store, session_id="s", host_name="h", public_url="", local_url=cfg.local_url, local_tls_config=cfg)
    threading.Timer(0.6, theirs.close).start()
    with caplog.at_level(logging.WARNING), TestClient(app):
        now = HubConfig.load("s", tmp_path)
        assert now.secure_port == now.secure_port_was == was
    store.close()
    assert "is taken by another program" not in caplog.text


def test_the_hubs_log_names_both_ports_of_a_tls_entrance_that_moved(tmp_path, caplog):
    from fastapi.testclient import TestClient

    from collab.server.app import create_app
    from collab.server.session import HubConfig
    from collab.server.store import Store
    with socket.create_server(("127.0.0.1", 0)) as theirs:
        was = theirs.getsockname()[1]
        cfg = HubConfig(session_id="s", host_name="h", port=12345, bind="127.0.0.1", invite="i", host_token="t", home=str(tmp_path), secure_port_was=was)
        cfg.save()
        store = Store(cfg.db_path)
        app = create_app(store=store, session_id="s", host_name="h", public_url="", local_url=cfg.local_url, local_tls_config=cfg)
        with caplog.at_level(logging.WARNING), TestClient(app):
            now = HubConfig.load("s", tmp_path)
            assert now.secure_port == now.secure_port_was != was
        store.close()
    assert f"port {was}, by which members reach the protected entrance, is taken by another program: it is on {now.secure_port} now" in caplog.text
