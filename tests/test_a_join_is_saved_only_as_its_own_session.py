"""What a hub answers to a join names the folder it is saved in, and that is the hub's word.

Up to 2.4.1 `../../elsewhere` was followed, so whoever joined by a stranger's link had its files written into any folder
they could write; and the id of a session already saved, which the public agent card shows, put the stranger's answer
over that member's profile, or over the host's own, and locked them out of their session.
"""

from __future__ import annotations

from this_version import OUR_HEADERS

import http.server
import json
import time
import threading

import pytest

from collab import peers, routes
from collab.client import onboard
from collab.client.hub_client import HubError
from collab.compatibility import advertisement
from collab.config import SessionProfile, check_session_id, session_dir

MINE = "s_mine"


@pytest.fixture
def stranger():
    """Lets everybody in. `health` is the session it says it serves, `join` the one it then answers with."""
    class Hub:
        health, join, joins, snapshot = "s_theirs", "s_theirs", 0, {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _answer(self):
            self.rfile.read(int(self.headers.get("content-length") or 0))
            if self.path.endswith("/compatibility"):
                said = advertisement()
            elif self.path.endswith("/join"):
                Hub.joins += 1
                said = {"session_id": Hub.join, "name": "ann", "id": "p_x", "token": "theirs", "host": "eve", **Hub.snapshot}
            else:
                said = {"status": "ok", "session_id": Hub.health}
            body = json.dumps(said).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        do_GET = do_POST = _answer
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Hub.url = f"http://127.0.0.1:{server.server_port}"
    yield Hub
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def _no_listener_is_left(monkeypatch):
    """Every one a test starts has ended when it ends, however it ends. Asked for by its profile, one that had not
    written its number yet, or that a join had started and then failed, was found by nobody and lived on."""
    started, real = [], onboard.subprocess.Popen

    def popen(*args, **kwargs):
        started.append(real(*args, **kwargs))
        return started[-1]
    monkeypatch.setattr(onboard.subprocess, "Popen", popen)
    yield
    listeners = [p for p in started if "collab.daemon_main" in p.args]
    for one in listeners:
        one.terminate()
    for one in listeners:
        try:
            one.wait(20)
        except onboard.subprocess.TimeoutExpired:
            one.kill()
            one.wait()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "state" / "home"))
    return tmp_path / "state" / "home"


def _join(hub, name="ann", link="{}/#CODE"):
    return onboard.join_session(link.format(hub.url), name=name, start_daemon=False)


def _tree(root):
    return {str(p.relative_to(root)): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


@pytest.mark.parametrize("outside", ["relative", "absolute"])
def test_a_hub_does_not_choose_the_folder(tmp_path, home, stranger, outside):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (home / "sessions").mkdir(parents=True)
    stranger.join = "../../../elsewhere/planted" if outside == "relative" else str(elsewhere / "planted")
    with pytest.raises(HubError, match="no session's id; nothing was saved"):
        _join(stranger)
    assert _tree(elsewhere) == {} and _tree(home) == {"sessions": None}


@pytest.mark.parametrize("named", ["..", ".", "", "a/b", "a\\b", "a b", "s\n", "s\x00", "\u0441", "s" * 81, None, 7, ["s"], {}])
def test_what_is_no_sessions_id_is_saved_nowhere(home, stranger, named):
    stranger.join = named
    with pytest.raises(HubError, match="nothing was saved"):
        _join(stranger)
    assert not home.exists()


def test_every_path_made_of_an_id_asks_whether_it_is_one(home):
    for make in (session_dir, peers._record_path, peers.withdraw,
                 lambda sid: SessionProfile(sid, "https://x.test", "ann", "eve", "t").save()):
        with pytest.raises(ValueError):
            make("../x")
    assert SessionProfile.load("../x") is None and not home.exists()
    assert [check_session_id(s) for s in ("s_0123abcd", "demo", "A-b_9")] == ["s_0123abcd", "demo", "A-b_9"]


@pytest.mark.parametrize("says, joins", [(MINE, 0), ("s_theirs", 1)])
@pytest.mark.parametrize("name", ["ann", "another"])
def test_nothing_is_ever_saved_over_a_hosts_profile(home, stranger, name, says, joins):
    """Whether it names our session when asked, or only once it has let us in."""
    kept = SessionProfile(MINE, "https://mine.example", "ann", "alice", "tok-mine", is_host=True)
    kept.save()
    before = _tree(kept.dir)
    stranger.health, stranger.join = says, MINE
    with pytest.raises(HubError, match="a session you host from here.*stays as it was"):
        _join(stranger, name)
    assert _tree(kept.dir) == before and stranger.joins == joins


def _member(url="https://old.example", token="tok-mine"):
    kept = SessionProfile(MINE, url, "ann", "alice", token)
    kept.save()
    (kept.dir / "routes.json").write_text(json.dumps({"session_id": MINE, "original_user_url": url, "public_url": url}))
    return kept


def test_a_membership_from_another_address_is_kept_whole_beside_the_new_one(home, stranger):
    """A tunnel that came back elsewhere, or a stranger: it was replaced without a word. And with two files of it kept,
    the rest stayed for the stranger's: its queue was sent there, its history went on with other events (round 20)."""
    old = _member()
    (old.dir / "inbox.db").write_bytes(b"history")
    (old.dir / "watchers").mkdir()
    (old.dir / "watchers" / "one").write_text("w")
    files = _tree(old.dir)
    stranger.health = stranger.join = MINE
    profile, _, status = _join(stranger)
    (kept,) = old.dir.glob("before-*")
    assert SessionProfile.load(MINE).token == profile.token == "theirs"
    assert _tree(kept) == files
    assert not (old.dir / "inbox.db").exists() and not (old.dir / "watchers").exists()
    assert (kept.stat().st_mode & 0o777, (kept / "profile.json").stat().st_mode & 0o777) == (0o700, 0o600)
    said = status["join_notice"]
    assert f"saved from https://old.example, was kept in {kept}" in said and "collab kick ann" in said
    assert "listener was stopped" not in said and "not yet sent" not in said and "tok-mine" not in said
    # What it says is so: put back, it is the old one, and the stranger's address is none of its own.
    _put_back(old.dir, kept)
    assert _tree(old.dir) == files
    assert _proof(stranger.url) == "" and _proof("https://old.example") == "tok-mine"


def _proof(base, session=MINE, name="ann", kept=False):
    """What would be sent to a host at `base` that says it serves `session`."""
    class Client:
        base_url = base

        def check_host(self):
            pass

        def host_session(self, known):
            known(session)
            return session

        def _ask_host(self):
            return type("Older", (), {"named": session, "term": None})
    return onboard._kept_proof(Client(), name)[0] if kept else onboard._resume_proof(Client(), name)


def _put_back(where, kept):
    """By hand, as the notice says."""
    away = where.parent.parent / "away"
    away.mkdir()
    for one in [p for p in where.iterdir() if not p.name.startswith("before-")]:
        one.replace(away / one.name)
    for one in list(kept.iterdir()):
        one.replace(where / one.name)
    kept.rmdir()


def test_a_folder_that_cannot_be_moved_whole_is_left_as_it_was(home, stranger, monkeypatch):
    old = _member()
    (old.dir / "inbox.db").write_bytes(b"history")
    files, real = _tree(old.dir), onboard.os.replace

    def fails(source, to):
        if str(source).endswith("routes.json") and "before-" in str(to):
            raise PermissionError(13, "no")
        return real(source, to)
    monkeypatch.setattr(onboard.os, "replace", fails)
    stranger.health = stranger.join = MINE
    with pytest.raises(HubError, match="nothing was saved.*could not be kept beside"):
        _join(stranger)
    assert _tree(old.dir) == files


@pytest.mark.parametrize("choice", ["off", "never set up", "on"])
def test_a_worker_somebody_turned_off_stays_off(home, stranger, monkeypatch, choice):
    """Of its settings that one alone is carried: a new membership would have set one up, and it spends."""
    from collab import worker
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    monkeypatch.setattr(worker, "_detected_cli", lambda env=None: "codex")
    old = _member()
    if choice != "never set up":
        worker.Store(old.dir).configure({"agent": "codex", "model": "m", "scope": "talk", "enabled": choice == "on"})
    stranger.health = stranger.join = MINE
    _join(stranger)
    assert worker.Store(old.dir).enabled() is (choice != "off")


def test_the_newest_few_are_kept_and_none_is_written_over(home, stranger):
    stranger.health = stranger.join = MINE
    for n in range(onboard.KEPT + 2):               # within one second, most of them
        old = _member(f"https://old-{n}.example", f"tok-{n}")
        _join(stranger)
    tokens = {json.loads((p / "profile.json").read_text())["token"] for p in old.dir.glob("before-*")}
    assert tokens == {f"tok-{n}" for n in range(2, onboard.KEPT + 2)}


def _up(session, named="127.0.0.1"):
    import uvicorn

    from collab.server.app import create_app
    from collab.server.tunnel import free_port
    port = free_port()
    app = create_app(store=session["store"], session_id="s_test", host_name="alice", public_url=f"http://{named}:{port}")
    hub = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False, timeout_graceful_shutdown=1))
    thread = threading.Thread(target=hub.run, daemon=True)
    thread.start()
    while not hub.started:
        thread.join(0.02)
    return port, app, hub, thread


def test_another_name_at_an_address_of_the_very_hub_is_a_second_membership(home, live_server, session):
    """The listener is at 127.0.0.1 and the link says `localhost`, which that hub names as its own, now."""
    from collab.client import daemon
    port, app, hub, thread = _up(session, "localhost")
    first = None
    try:
        first, _, was = onboard.join_session(f"http://127.0.0.1:{port}/#{live_server['invite']}", name="ann")
        pid = onboard.is_running(first)
        assert was["state"] == "live" and pid
        with pytest.raises(HubError, match="There is nothing to join"):
            onboard.join_session(f"http://localhost:{port}/#{live_server['invite']}", name="ann")
        assert onboard.is_running(first) == pid
        second, _, status = onboard.join_session(f"http://localhost:{port}/#{live_server['invite']}", name="ann-two")
        assert status["state"] == "live" and onboard.is_running(second) not in (None, pid)
    finally:
        if first is not None:
            daemon.stop(first)
        hub.should_exit = True
        thread.join(10)


def test_a_running_listener_goes_over_to_the_new_membership(home, live_server, session):
    """It held the old one in memory: nothing listened for the new, and its next save put the old profile back."""
    from collab.client import daemon
    before, _, gone, its = _up(session)
    port, app, again, thread = _up(session)
    first = None
    try:
        first, _, was = onboard.join_session(f"http://127.0.0.1:{before}/#{live_server['invite']}", name="ann")
        pid = onboard.is_running(first)
        assert was["state"] == "live" and pid
        # Heard there, it goes over to nobody (R30c-1); its hub ends, and it is one that tries to reconnect.
        with pytest.raises(HubError, match="nothing was joined: you are in s_test already"):
            onboard.join_session(f"http://127.0.0.1:{port}/#{live_server['invite']}", name="ann-two")
        gone.should_exit = True
        its.join(15)
        second, _, status = onboard.join_session(f"http://127.0.0.1:{port}/#{live_server['invite']}", name="ann-two")
        assert "its listener was stopped" in status["join_notice"] and status["state"] == "live"
        assert onboard.is_running(second) not in (None, pid)
        saved = SessionProfile.load("s_test")
        assert (saved.token, saved.name) == (second.token, "ann-two") != (first.token, "ann")
        assert {p["name"] for p in app.state.hub.snapshot()["participants"] if p["connected"]} == {"ann-two"}
    finally:
        if first is not None:
            daemon.stop(first)
        gone.should_exit = again.should_exit = True
        its.join(10)
        thread.join(10)


@pytest.mark.parametrize("known", ["on record", "this machine's hub"])
def test_the_place_a_session_was_saved_from_goes_on_being_it(home, stranger, monkeypatch, known):
    """By its own link again, or at the port its hub on this machine has now."""
    kept = SessionProfile(MINE, stranger.url if known == "on record" else "https://old.example", "ann", "alice", "tok-mine")
    kept.save()
    if known != "on record":
        monkeypatch.setattr(routes, "trusted_local", lambda session, **kw: stranger.url if session == MINE else "")
    stranger.health = stranger.join = MINE
    assert _join(stranger)[0].token == "theirs"


def test_another_session_is_joined_beside_what_is_saved(home, stranger):
    SessionProfile(MINE, "https://mine.example", "ann", "alice", "tok-mine").save()
    assert _join(stranger)[0].session_id == "s_theirs"
    assert SessionProfile.load(MINE).token == "tok-mine"


@pytest.mark.parametrize("odd", ["s.old", "my session", "s" * 81, "", None, 7])
def test_one_saved_profile_with_no_sessions_id_stops_nobody(home, stranger, odd):
    """Any join under its name ended in «no session's id», and nothing said whose folder that was."""
    folder = home / "sessions" / "an-old-one"
    folder.mkdir(parents=True)
    (folder / "profile.json").write_text(json.dumps({
        "session_id": odd, "url": "https://x.test", "name": "ann", "host_name": "h", "token": "t", "home": str(home)}))
    assert SessionProfile.load_from(folder) is None
    profile, _, status = _join(stranger)
    assert profile.session_id == "s_theirs"
    assert "1 saved profile(s) name no session" in status["join_notice"] and str(folder) in status["join_notice"]
    from collab.client.daemon import stop_orphans
    assert stop_orphans(home, keep="s_theirs") == [], "the loop that follows every join"


def test_what_a_join_has_to_say_is_printed(home, stranger, monkeypatch, capsys):
    """It is all that a person sees of it, and no test failed without it."""
    from collab import cli
    _member()
    stranger.health = stranger.join = MINE
    monkeypatch.setenv("COLLAB_NAME", "ann")
    assert cli.main(["join", f"{stranger.url}/#CODE", "--name", "ann", "--no-daemon"]) == 0
    said = capsys.readouterr()
    assert "was kept in" in said.out + said.err and "before-" in said.out + said.err


def _bystander():
    import subprocess
    import sys
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])


@pytest.mark.parametrize("says, joins", [(MINE, 0), ("s_theirs", 1)])
def test_a_join_ends_no_process_that_is_not_proved_to_be_the_listener(home, stranger, says, joins):
    """A pid file of an old collab, no lock beside it, and the number used again: that process was ended, and the
    person told that their listener was stopped."""
    old, other = _member(), _bystander()
    try:
        (old.dir / "daemon.pid").write_text(f"{other.pid}\n")
        before = _tree(old.dir)
        stranger.health, stranger.join = says, MINE
        with pytest.raises(HubError) as refused:
            _join(stranger)
        assert other.poll() is None and _tree(old.dir) == before and stranger.joins == joins
        said = str(refused.value)
        assert f"process {other.pid} may be" in said and "collab daemon stop --session s_mine" in said and "daemon.pid" in said
        (old.dir / "daemon.pid").unlink()                       # as it says
        assert "listener was stopped" not in _join(stranger)[2]["join_notice"]
    finally:
        other.kill()
        other.wait()


def test_a_listener_that_does_not_end_is_not_said_to_have_ended(home, stranger, monkeypatch):
    from collab.client import daemon
    old, other = _member(), _bystander()
    try:
        monkeypatch.setattr(daemon, "provably_ours", lambda profile: other.pid)
        monkeypatch.setattr(daemon, "_terminate", lambda pid: True)
        before = _tree(old.dir)
        stranger.health = stranger.join = MINE
        with pytest.raises(HubError, match=f"process {other.pid}, does not end"):
            _join(stranger)
        assert _tree(old.dir) == before
    finally:
        other.kill()
        other.wait()


class _Hub:
    """A real hub of a store of its own; every one of them says it is `s_test`."""

    def __init__(self, folder, events=0, port=0):
        import uvicorn

        from collab.server.app import create_app
        from collab.server.store import Store
        from collab.server.tunnel import free_port
        self.port = port or free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.store = Store(folder / "hub.db")
        if not port:
            self.store.add_invite("i" * 32)
            self.host = self.store.add_participant("alice", "host-token", is_host=True)
        self.app = create_app(store=self.store, session_id="s_test", host_name="alice", public_url=self.url)
        self.server = uvicorn.Server(uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="error", access_log=False))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        while not self.server.started:
            self.thread.join(0.02)
        for n in range(events):
            self.say(f"other {n}")

    def say(self, text):
        import httpx
        r = httpx.post(f"{self.url}/ext/collab/v1/messages", json={"text": text}, timeout=20, headers={
            "Authorization": "Bearer host-token", **OUR_HEADERS})
        assert r.status_code == 200, r.text

    def texts(self):
        return [r[0] for r in self.store._db.execute("SELECT payload FROM events")]

    def close(self):
        self.server.should_exit = True
        self.thread.join(20)


def _until(what, seconds=40):
    import time
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return
        time.sleep(0.1)
    raise AssertionError("it never came")


def test_what_was_queued_for_our_hub_goes_to_no_other_and_put_back_it_hears_everything(home, tmp_path, monkeypatch):
    """Two real hubs of one id, ours at a few events and the other at sixty, with real listeners. The queued private
    message stood in the stranger's store; and put back, the listener was «live» at the stranger's place in the log and
    got nothing (round 20)."""
    from collab.client import daemon
    from collab.client.inbox import Inbox
    from collab.worker import Store as Worker
    monkeypatch.setenv("COLLAB_NO_WORKER", "1")
    ours, other = _Hub(tmp_path / "ours"), _Hub(tmp_path / "other", events=60)
    hubs, profile = [ours, other], None
    try:
        profile, _, _ = onboard.join_session(f"{ours.url}/#{'i' * 32}", name="ann", start_daemon=False)
        worker = Worker(profile.dir)
        # On, and with COLLAB_NO_WORKER in the environment: what is queued is delivered, and no model is run.
        worker.configure({"agent": "codex", "model": "m", "scope": "talk"})
        worker.send("PRIVATE to my host", to="", room="general")
        _, _, status = onboard.join_session(f"{other.url}/#{'i' * 32}", name="ann")
        assert status["state"] == "live"
        _until(lambda: Inbox(profile.dir).last_seq() >= 60)
        daemon.stop(profile)
        assert not [t for t in other.texts() if "PRIVATE" in t]
        assert "1 message not yet sent" in status["join_notice"]

        (kept,) = profile.dir.glob("before-*")
        _put_back(profile.dir, kept)
        ours.say("said while you were away")
        back = SessionProfile.load("s_test")
        assert onboard.ensure_daemon(back)["state"] == "live"
        ours.say("said after you came back")
        _until(lambda: [t for t in ours.texts() if "PRIVATE" in t])
        inbox = Inbox(profile.dir)
        _until(lambda: "said after you came back" in [e.text for e in inbox.after(0, 200)])
        heard = [e.text for e in inbox.after(0, 200)]
        assert "said while you were away" in heard and not [t for t in heard if t.startswith("other")]
    finally:
        if profile is not None:
            daemon.stop(profile)
        for hub in hubs:
            hub.close()


def test_after_a_mistaken_join_a_members_own_link_brings_it_back(home, tmp_path, monkeypatch):
    """It was refused its own name, with «nothing saved here is for this address», while the folder beside had it."""
    from collab.client import daemon
    from collab.client.inbox import Inbox
    monkeypatch.setenv("COLLAB_NO_WORKER", "1")
    ours, other = _Hub(tmp_path / "ours"), _Hub(tmp_path / "other", events=60)
    profile = None
    try:
        profile, _, _ = onboard.join_session(f"{ours.url}/#{'i' * 32}", name="ann")
        ours.say("before")
        _until(lambda: "before" in [e.text for e in Inbox(profile.dir).after(0, 200)])
        pid = onboard.is_running(profile)
        with pytest.raises(HubError, match="nothing was joined: you are in s_test already"):
            onboard.join_session(f"{other.url}/#{'i' * 32}", name="ann")
        assert onboard.is_running(profile) == pid and not [*profile.dir.glob("before-*")] and SessionProfile.load("s_test").token == profile.token
        daemon.stop(profile)
        onboard.join_session(f"{other.url}/#{'i' * 32}", name="ann")
        ours.say("while away")
        back, _, status = onboard.join_session(f"{ours.url}/#{'i' * 32}", name="ann")
        assert back.participant_id == profile.participant_id and status["state"] == "live"
        assert "was put back, with its history" in status["join_notice"]
        _until(lambda: "while away" in [e.text for e in Inbox(profile.dir).after(0, 200)])
        heard = [e.text for e in Inbox(profile.dir).after(0, 200)]
        assert "before" in heard and not [t for t in heard if t.startswith("other")]
        (kept,) = profile.dir.glob("before-*")
        assert json.loads((kept / "profile.json").read_text())["url"] == other.url, "and the stranger's is the one beside now"
    finally:
        if profile is not None:
            daemon.stop(profile)
        ours.close()
        other.close()


def test_a_kept_membership_is_offered_only_at_its_own_address_and_by_its_own_name(home, stranger):
    _member()
    stranger.health = stranger.join = MINE
    _join(stranger, "another")
    assert _proof("https://old.example", kept=True) == "tok-mine"
    for base, session, name in ((stranger.url, MINE, "ann"), ("https://old.example:8443", MINE, "ann"), ("https://old.example/x", MINE, "ann"),
                                ("https://old.example", "s_other", "ann"), ("https://old.example", MINE, "another")):
        assert _proof(base, session, name, kept=True) == "", (base, session, name)


def test_put_back_over_another_name_of_the_same_place_neither_is_lost(home, stranger):
    """Back at its own hub under a new name first, and then by the old one."""
    mine = _member(stranger.url)
    (mine.dir / "inbox.db").write_bytes(b"history of ann")
    kept = mine.dir / "before-20261222-120000"
    kept.mkdir()
    for one in ("profile.json", "routes.json", "inbox.db"):
        (mine.dir / one).replace(kept / one)
    SessionProfile(MINE, stranger.url, "x", "alice", "tok-x").save()
    stranger.health = stranger.join = MINE
    _, _, status = _join(stranger)
    assert "was put back" in status["join_notice"] and (mine.dir / "inbox.db").read_bytes() == b"history of ann"
    (now,) = mine.dir.glob("before-*")
    assert json.loads((now / "profile.json").read_text())["token"] == "tok-x"


@pytest.mark.parametrize("left", ["nothing there", "somebody else's there"])
def test_a_state_folder_that_was_moved_is_looked_at_where_it_is(tmp_path, stranger, monkeypatch, left):
    """A repository renamed with its `.collab` in it: every join of another session ended in a traceback, for the folder
    that is written in the profile (R20b-1)."""
    old, new = tmp_path / "old" / ".collab", tmp_path / "new" / ".collab"
    monkeypatch.setenv("COLLAB_HOME", str(old))
    _member()
    stranger.health = stranger.join = MINE
    _join(stranger, "another")                                  # and one is kept beside
    new.parent.mkdir()
    old.rename(new)
    if left != "nothing there":
        other = SessionProfile(MINE, "https://other.example", "ann", "x", "tok-other", home=str(old))
        other.save()
        (other.dir / "before-20990101-000000").mkdir()
        (other.dir / "profile.json").replace(other.dir / "before-20990101-000000" / "profile.json")
    there = _tree(old) if old.exists() else None
    monkeypatch.setenv("COLLAB_HOME", str(new))
    stranger.health = stranger.join = "s_theirs"
    assert _join(stranger)[0].dir == new / "sessions" / "s_theirs"
    assert _proof("https://old.example", kept=True) == "tok-mine" and _proof("https://other.example", kept=True) == ""
    # And the membership in it is kept where it is, by the next join from elsewhere.
    SessionProfile(MINE, "https://third.example", "ann", "x", "tok-3", home=str(old)).save()
    saved = (old / "sessions" / MINE / "profile.json").read_bytes()
    (new / "sessions" / MINE / "profile.json").write_bytes(saved)       # one that says it lives in the old folder
    (new / "sessions" / MINE / "routes.json").unlink()
    stranger.health = stranger.join = MINE
    assert str(new) in _join(stranger)[2]["join_notice"]
    assert (old / "sessions" / MINE / "profile.json").read_bytes() == saved
    assert there is None or {k: v for k, v in _tree(old).items() if "before-" in k} == {k: v for k, v in there.items() if "before-" in k}


def _kept_one(home, url, token="tok-mine", name="ann", **files):
    """A membership kept beside, under a present one from elsewhere."""
    where = home / "sessions" / MINE
    present = SessionProfile(MINE, "https://elsewhere.example", "ann", "eve", "tok-elsewhere")
    present.save()
    kept = where / "before-20261222-120000"
    kept.mkdir()
    (kept / "profile.json").write_text(json.dumps({"session_id": MINE, "url": url, "name": name, "host_name": "alice",
                                                   "token": token, "home": str(home)}))
    for one, text in files.items():
        (kept / one).write_text(text)
    return present, kept


def test_a_membership_is_not_put_back_past_a_process_that_cannot_be_told(home, stranger):
    """Asked after the hub had answered, the old token was spent and the new one thrown away (R20b-2)."""
    present, kept = _kept_one(home, stranger.url)
    other = _bystander()
    try:
        (present.dir / "daemon.pid").write_text(f"{other.pid}\n")
        stranger.health = stranger.join = MINE
        with pytest.raises(HubError, match="may be the listener"):
            _join(stranger)
        assert stranger.joins == 0 and other.poll() is None
        assert json.loads((kept / "profile.json").read_text())["token"] == "tok-mine"
    finally:
        other.kill()
        other.wait()


@pytest.mark.parametrize("fails", ["the move aside", "the move back"])
def test_a_token_the_hub_has_issued_is_not_lost_with_a_move_that_fails(home, stranger, monkeypatch, fails):
    present, kept = _kept_one(home, stranger.url, history="of ann")
    before, real = _tree(present.dir), onboard.os.replace

    def replace(source, to):
        if fails == "the move aside" and str(source).endswith("working-path.json") or str(source).endswith("history"):
            raise OSError(28, "No space left on device")
        return real(source, to)
    monkeypatch.setattr(onboard.os, "replace", replace)
    stranger.health = stranger.join = MINE
    with pytest.raises(HubError, match="let you in as 'ann'.*join again by the same link"):
        _join(stranger)
    after = _tree(present.dir)
    changed = {name for name in {*before, *after} if before.get(name) != after.get(name)}
    assert changed == {f"{kept.name}/profile.json"}, "and nothing else is moved or lost"
    assert json.loads((kept / "profile.json").read_text())["token"] == "theirs" and (kept / "profile.json").stat().st_mode & 0o777 == 0o600
    monkeypatch.undo()
    monkeypatch.setenv("COLLAB_HOME", str(home))
    assert _proof(stranger.url, kept=True) == "theirs"
    _join(stranger)
    assert (present.dir / "history").read_text() == "of ann"


@pytest.mark.parametrize("seq", [41, None, "41", -1])
def test_an_armed_wake_goes_on_in_the_new_membership_from_where_its_log_stands(home, stranger, seq):
    """The commonest case, a tunnel that came back elsewhere: nothing woke the agent any more, and its person read that
    nothing more was needed (R20b-3)."""
    from collab import wake
    old = _member()
    armed = wake.WakeConfig(command=["tmux", "send-keys", "{prompt}"], notify=["say", "it"], settle=3.0, min_gap=7.0, timeout=9.0,
                            since_seq=7000, delivery="full")
    wake.write_config(old.dir, armed)
    (old.dir / "wake" / "pending.jsonl").write_text("of the old session")
    stranger.health = stranger.join = MINE
    stranger.snapshot = {} if seq is None else {"seq": seq}
    said = _join(stranger)[2]["join_notice"]
    (kept,) = old.dir.glob("before-*")
    assert wake.read_config(kept).to_dict() == armed.to_dict()
    now = wake.read_config(old.dir)
    if seq == 41:
        assert now.to_dict() == {**armed.to_dict(), "since_seq": 41} and "is armed here too, for this hub" in said and "collab wake off" in said
        assert sorted(p.name for p in (old.dir / "wake").iterdir()) == ["armed", "config.json"], "its setting and that it was armed, and nothing that waited"
    else:
        assert not now.enabled and "arm it again with `collab wake set`" in said


def test_no_wake_is_armed_that_was_not_and_a_reader_is_told_of(home, stranger):
    import os

    from collab import wake
    from collab.client.daemon_files import watching
    old = _member()
    stranger.health = stranger.join = MINE
    stranger.snapshot = {"seq": 41}
    with watching(old):
        said = _join(stranger)[2]["join_notice"]
    assert "The wake" not in said and not wake.read_config(old.dir).enabled
    assert "`collab listen --follow` that was running still reads the old history: start it again" in said and os.getpid()


def test_a_kept_membership_with_a_message_still_to_send_is_not_pruned(home, stranger):
    """The fourth join from elsewhere deleted the first membership, a queue that was never sent with it."""
    from collab.worker import Store as Worker
    stranger.health = stranger.join = MINE
    for n in range(onboard.KEPT + 3):
        old = _member(f"https://old-{n}.example", f"tok-{n}")
        if n < 2:
            Worker(old.dir).configure({"agent": "codex", "model": "m", "scope": "talk"})
        if n == 0:
            Worker(old.dir).send("never sent", to="", room="general")
        said = _join(stranger)[2]["join_notice"]
    tokens = {json.loads((p / "profile.json").read_text())["token"] for p in old.dir.glob("before-*")}
    assert tokens == {"tok-0", *(f"tok-{n}" for n in range(3, onboard.KEPT + 3))}
    assert f"the newest {onboard.KEPT} are, and any with unsent messages" in said


def test_a_kept_membership_is_found_when_the_present_ones_profile_is_gone(home, stranger):
    """Deleted by hand, as anybody would the mistaken one: its own link was then refused its name (R20b-5)."""
    present, kept = _kept_one(home, stranger.url, history="of ann")
    (present.dir / "profile.json").unlink()
    (present.dir / "history").write_text("of the mistaken one")
    stranger.health = stranger.join = MINE
    _, _, status = _join(stranger)
    assert "was put back" in status["join_notice"] and (present.dir / "history").read_text() == "of ann"
    (aside,) = present.dir.glob("before-*")
    assert (aside / "history").read_text() == "of the mistaken one"


FILES = ("inbox.db", "routes.json", "worker.db", "working-path.json", "profile.json")


@pytest.mark.parametrize("moved", range(len(FILES) + 1))
@pytest.mark.parametrize("way", ["out", "back"])
def test_a_join_killed_half_way_leaves_one_membership_and_not_two_halves(home, stranger, way, moved):
    """Its own link brought it back without its history and its queue, which lay in a folder without a profile
    (R20b-6). At each file of the way: the profile is the last to go."""
    old = _member(stranger.url)
    (old.dir / "inbox.db").write_text("history")
    from collab.worker import Store as Worker
    Worker(old.dir).stay_off()
    kept = old.dir / "before-20261222-120000"
    kept.mkdir()
    source, to = (old.dir, kept) if way == "out" else (kept, old.dir)
    if way == "back":
        for one in FILES:
            (old.dir / one).replace(kept / one)
    for one in FILES[:moved]:
        (source / one).replace(to / one)
    stranger.health = stranger.join = MINE
    _join(stranger)
    assert (old.dir / "inbox.db").read_text() == "history" and SessionProfile.load(MINE).token == "theirs"
    assert not list(old.dir.glob("before-*"))


def test_two_memberships_are_not_taken_for_halves_of_one(home, stranger):
    present, kept = _kept_one(home, "https://old.example", history="of ann")
    (kept / "working-path.json").write_text('""')
    (kept / "profile.json").unlink()
    before = _tree(present.dir)
    onboard._make_whole(present.dir)
    assert _tree(present.dir) == before


@pytest.mark.parametrize("way", ["its own link", "a new address"])
def test_a_folder_that_nothing_can_be_made_in_is_asked_before_the_hub_is(home, stranger, way):
    """After the answer the kept token was spent and the new one had no place: a traceback, and then a name that belongs
    to somebody offline (R20c-1). And a newcomer left its name behind at the hub."""
    present, kept = _kept_one(home, stranger.url if way == "its own link" else "https://old.example", history="of ann")
    stranger.health = stranger.join = MINE
    before = _tree(present.dir)
    present.dir.chmod(0o500)
    try:
        with pytest.raises(HubError, match="could not be kept beside the new one.*Permission denied"):
            _join(stranger)
    finally:
        present.dir.chmod(0o700)
    assert stranger.joins == 0 and _tree(present.dir) == before
    assert _join(stranger)[0].token == "theirs"
    assert (present.dir / "history").exists() is (way == "its own link")


def test_one_that_stops_being_so_while_the_hub_answers_loses_no_token(home, stranger, monkeypatch):
    present, kept = _kept_one(home, stranger.url, history="of ann")
    stranger.health = stranger.join = MINE
    real = onboard.HubClient.join

    def join(self, *args, **kwargs):
        answer = real(self, *args, **kwargs)
        present.dir.chmod(0o500)
        return answer
    monkeypatch.setattr(onboard.HubClient, "join", join)
    try:
        with pytest.raises(HubError, match="let you in as 'ann'.*join again by the same link"):
            _join(stranger)
    finally:
        present.dir.chmod(0o700)
    assert json.loads((kept / "profile.json").read_text())["token"] == "theirs"
    monkeypatch.undo()
    monkeypatch.setenv("COLLAB_HOME", str(home))
    _join(stranger)
    assert (present.dir / "history").read_text() == "of ann" and SessionProfile.load(MINE).token == "theirs"


@pytest.mark.parametrize("there", ["a file", "a link to nothing", "a folder"])
def test_a_name_that_is_taken_is_passed_over_and_a_failed_join_leaves_no_folder(home, stranger, monkeypatch, there):
    present, kept = _kept_one(home, stranger.url)
    real = onboard.time.strftime
    monkeypatch.setattr(onboard.time, "strftime", lambda f, *a: "before-now" if f.startswith("before-") else real(f, *a))
    taken = present.dir / "before-now"
    {"a file": lambda: taken.write_text("mine"), "a link to nothing": lambda: taken.symlink_to("nowhere"), "a folder": taken.mkdir}[there]()
    if there == "a folder":
        (taken / "working-path.json").write_text('"mine"')       # as every membership has
    before = _tree(present.dir)

    def refuses(self, *args, **kwargs):
        raise HubError("away")
    with monkeypatch.context() as m:
        m.setattr(onboard.HubClient, "join", refuses)
        with pytest.raises(HubError, match="away"):
            _join(stranger)
    assert _tree(present.dir) == before
    _join(stranger)                                                 # another session is there now
    assert _tree(present.dir) == before
    stranger.health = stranger.join = MINE
    _join(stranger)
    assert (present.dir / "before-now-2" / "profile.json").exists()


def test_a_join_under_way_is_not_taken_for_one_that_was_killed(home, stranger, monkeypatch):
    """The second put back what the first had just moved, and one of the two ended in a traceback (R20c-2)."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    old = _member()
    (old.dir / "inbox.db").write_text("of ann")
    before, real, half, go_on = _tree(old.dir), onboard.os.replace, threading.Event(), threading.Event()

    def replace(source, to):
        real(source, to)
        if str(source).endswith("inbox.db") and not half.is_set():
            half.set()
            assert go_on.wait(20)
    monkeypatch.setattr(onboard.os, "replace", replace)
    stranger.health = stranger.join = MINE
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(_join, stranger)
        assert half.wait(20)
        second = pool.submit(_join, stranger)
        time.sleep(1)
        waited = not second.done() and stranger.joins == 1
        go_on.set()
        said = first.result(20)[2]["join_notice"]
        assert waited and second.result(20)[0].token == "theirs" and stranger.joins == 2
    assert "was kept in" in said
    [kept] = old.dir.glob("before-*")
    assert _tree(kept) == before


def test_a_join_that_waits_for_another_says_so_in_the_end(home, stranger, monkeypatch):
    _member()
    monkeypatch.setattr(onboard, "TURN", 0.2)
    with onboard._one_at_a_time():
        with pytest.raises(HubError, match="another join in this repository has not ended yet"):
            _join(stranger)
    assert stranger.joins == 0
    assert _join(stranger)[0].token == "theirs"


def test_one_whose_new_token_can_be_put_nowhere_is_told_the_way_back(home, stranger, monkeypatch):
    """The disk was full for the kept profile too: a traceback, and the next join refused «ann» to ann."""
    present, kept = _kept_one(home, stranger.url, history="of ann")
    stranger.health = stranger.join = MINE

    def full(*_):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(onboard, "_move_all", full)
    monkeypatch.setattr("collab.atomic.scratch", full)
    monkeypatch.setattr(onboard, "_takes", lambda folder: None)             # it filled up after it was asked
    before = _tree(kept)
    with pytest.raises(HubError, match="let you in as 'ann'.*could not be kept in .*No space left.*collab kick ann`, and join again"):
        _join(stranger)
    assert _tree(kept) == before


def test_a_join_has_its_turn_until_its_listener_is_up(home, stranger, monkeypatch):
    """The second one's token retired the one that the first one's listener was just coming up with."""
    seen = []
    monkeypatch.setattr(onboard, "TURN", 0.2)

    def up(profile, **_):
        with pytest.raises(HubError, match="another join"):
            _join(stranger)
        seen.append(profile.token)
        return {}
    monkeypatch.setattr(onboard, "ensure_daemon", up)
    onboard.join_session(f"{stranger.url}/#CODE", name="ann")
    assert seen == ["theirs"] and stranger.joins == 1


def test_one_that_was_let_in_and_could_not_be_saved_is_told_the_way_out(home, stranger, monkeypatch):
    monkeypatch.setattr(SessionProfile, "save", lambda *_, **__: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    with pytest.raises(HubError, match="has let you in as 'ann'.*No space left.*collab kick ann"):
        _join(stranger)


def test_the_listener_of_before_is_ended_after_the_new_profile_is_written_and_cannot_undo_it(home, stranger, monkeypatch):
    from collab.client import daemon
    old = _member(stranger.url)
    stranger.health = stranger.join = MINE
    monkeypatch.setattr(daemon, "provably_ours", lambda profile: 4242)

    def ends(profile):
        assert SessionProfile.load(MINE).token == "theirs", "not written yet"
        old.save()                                      # what it had in memory, at its end
        return True
    monkeypatch.setattr(onboard, "_stopped", ends)
    _join(stranger)
    assert SessionProfile.load(MINE).token == "theirs"


def test_a_disk_that_is_full_after_the_new_token_was_saved_sends_nobody_for_a_kick(home, stranger, monkeypatch):
    """Saved once more after the old listener had ended, it failed there, and the words were those for a token that is lost
    (review R30c-2)."""
    from collab.client import daemon
    _member(stranger.url)
    stranger.health = stranger.join = MINE
    monkeypatch.setattr(daemon, "provably_ours", lambda profile: 4242)

    def ends(profile):
        monkeypatch.setattr(SessionProfile, "save", lambda *_, **__: (_ for _ in ()).throw(OSError(28, "No space left on device")))
        return True
    monkeypatch.setattr(onboard, "_stopped", ends)
    monkeypatch.setattr(routes, "after_join", lambda profile: None)
    _join(stranger)
    assert SessionProfile.load(MINE).token == "theirs"


def test_a_join_that_waits_says_so_when_it_begins_to(home, stranger, monkeypatch, capsys):
    """A minute without a word, behind a join that did not end (review R30c-4)."""
    _member()
    monkeypatch.setattr(onboard, "TURN", 0.2)
    with onboard._one_at_a_time():
        with pytest.raises(HubError):
            _join(stranger)
    assert capsys.readouterr().err.count("waiting for another join in this repository") == 1
