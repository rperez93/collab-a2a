"""What a hub answers to a join names the folder it is saved in, and that is the hub's word.

Up to 2.4.1 `../../elsewhere` was followed, so whoever joined by a stranger's link had its files written into any folder
they could write; and the id of a session already saved, which the public agent card shows, put the stranger's answer
over that member's profile, or over the host's own, and locked them out of their session.
"""

from __future__ import annotations

import http.server
import json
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
        health, join, joins = "s_theirs", "s_theirs", 0

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _answer(self):
            self.rfile.read(int(self.headers.get("content-length") or 0))
            if self.path.endswith("/compatibility"):
                said = advertisement()
            elif self.path.endswith("/join"):
                Hub.joins += 1
                said = {"session_id": Hub.join, "name": "ann", "id": "p_x", "token": "theirs", "host": "eve", "snapshot": {}}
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


def test_a_members_profile_from_another_address_is_kept_beside_the_new_one(home, stranger):
    """A tunnel that came back elsewhere, or a stranger: it replaced the old one without a word."""
    old = _member()
    files = {name: (old.dir / name).read_bytes() for name in ("profile.json", "routes.json")}
    stranger.health = stranger.join = MINE
    profile, _, status = _join(stranger)
    (kept,) = old.dir.glob("before-*")
    assert SessionProfile.load(MINE).token == profile.token == "theirs"
    assert {p.name: p.read_bytes() for p in kept.iterdir()} == files
    assert (kept.stat().st_mode & 0o777, (kept / "profile.json").stat().st_mode & 0o777) == (0o700, 0o600)
    said = status["join_notice"]
    assert f"recorded at https://old.example, was kept in {kept}" in said and "collab kick ann" in said
    assert "listener was stopped" not in said and f"back to {old.dir}" in said and "tok-mine" not in said
    # What it says is so: put back, it is the old one, and the stranger's address is none of its own.
    for one in kept.iterdir():
        one.replace(old.dir / one.name)
    assert SessionProfile.load(MINE).token == "tok-mine"
    assert onboard._resume_token(stranger.url, "", "ann") == "" and onboard._resume_token("https://old.example", "", "ann") == "tok-mine"


def test_the_newest_few_are_kept_and_none_is_written_over(home, stranger):
    stranger.health = stranger.join = MINE
    for n in range(onboard.KEPT + 2):               # within one second, most of them
        old = _member(f"https://old-{n}.example", f"tok-{n}")
        _join(stranger)
    tokens = {json.loads((p / "profile.json").read_text())["token"] for p in old.dir.glob("before-*")}
    assert tokens == {f"tok-{n}" for n in range(2, onboard.KEPT + 2)}


def test_a_running_listener_goes_over_to_the_new_membership(home, live_server, session):
    """It held the old one in memory: nothing listened for the new, and its next save put the old profile back."""
    import uvicorn

    from collab.client import daemon
    from collab.server.app import create_app
    from collab.server.tunnel import free_port
    port = free_port()
    app = create_app(store=session["store"], session_id="s_test", host_name="alice", public_url=f"http://127.0.0.1:{port}")
    again = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False))
    thread = threading.Thread(target=again.run, daemon=True)
    thread.start()
    while not again.started:
        thread.join(0.02)
    first = None
    try:
        first, _, was = onboard.join_session(f"{live_server['base']}/#{live_server['invite']}", name="ann")
        pid = onboard.is_running(first)
        assert was["state"] == "live" and pid
        second, _, status = onboard.join_session(f"http://127.0.0.1:{port}/#{live_server['invite']}", name="ann-two")
        assert "its listener was stopped" in status["join_notice"] and status["state"] == "live"
        assert onboard.is_running(second) not in (None, pid)
        saved = SessionProfile.load("s_test")
        assert (saved.token, saved.name) == (second.token, "ann-two") != (first.token, "ann")
        assert {p["name"] for p in app.state.hub.snapshot()["participants"] if p["connected"]} == {"ann-two"}
    finally:
        if first is not None:
            daemon.stop(first)
        again.should_exit = True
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
