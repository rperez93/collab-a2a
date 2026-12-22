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
@pytest.mark.parametrize("hosted", [False, True])
def test_a_strangers_answer_is_not_saved_over_a_profile(home, stranger, hosted, name, says, joins):
    """Whether it names our session when asked, or only once it has let us in."""
    kept = SessionProfile(MINE, "https://mine.example", "ann", "alice", "tok-mine", is_host=hosted)
    kept.save()
    before = _tree(kept.dir)
    stranger.health, stranger.join = says, MINE
    with pytest.raises(HubError) as refused:
        _join(stranger, name)
    said = str(refused.value)
    assert _tree(kept.dir) == before and stranger.joins == joins
    assert "What is saved here stays as it was" in said and ("you host from here" in said) is hosted
    assert (f"move {kept.dir / 'profile.json'} away" in said and "collab kick ann" in said) is not hosted


def test_the_refusals_own_way_out_works(home, stranger):
    kept = SessionProfile(MINE, "https://old.example", "ann", "alice", "tok-mine")
    kept.save()
    stranger.health = stranger.join = MINE
    with pytest.raises(HubError):
        _join(stranger)
    (kept.dir / "profile.json").rename(kept.dir / "profile.away")
    assert _join(stranger)[0].token == "theirs" and stranger.joins == 1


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
