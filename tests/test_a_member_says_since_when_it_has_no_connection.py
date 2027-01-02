"""NO CONNECTION FROM HERE (H6.5): what a member's listener says when it has had none for a while, in one set of words.

It showed «reconnecting…» after a minute as after a day, and a person could not tell a passing drop from a session
that waits. What it must not say: that the host is lost, which it does not know, that
there is no connection where something answers that it cannot use, or that anybody takes over. And nothing of it while the session answers, whatever became of a standby.
"""
from __future__ import annotations

import json
import re
import time
from types import SimpleNamespace

import pytest

from collab.client import away, daemon as d, panels
from collab.client.panels import health
from collab.protocol import EXT_PREFIX
from collab.standby_main import Door


def _status(now, gone=1500.0, ever=True, **more):
    return {"state": "reconnecting", "heartbeat": now, "away": {"since": now - gone, "ever": ever, "last_seq": 1948, **more}}


def _daemon(tmp_path, monkeypatch, *, state="reconnecting", host=False, gone=300.0, live=True):
    one = d.Daemon.__new__(d.Daemon)
    one.profile = SimpleNamespace(dir=tmp_path, is_host=host)
    one.state, one._away_since, one._ever_live = state, time.monotonic() - gone, live
    monkeypatch.setattr(d.Daemon, "inbox", property(lambda self: SimpleNamespace(last_seq=lambda: 1948)))
    return one


def test_it_is_said_after_a_minute_and_not_at_a_passing_drop(tmp_path, monkeypatch):
    assert _daemon(tmp_path, monkeypatch, gone=40)._away() is None
    said = _daemon(tmp_path, monkeypatch, gone=90)._away()
    assert (said["ever"], said["last_seq"]) == (True, 1948) and abs(time.time() - 90 - said["since"]) < 5


@pytest.mark.parametrize("why", [{"state": "live"}, {"state": "unauthorized"}, {"host": True}])
def test_nothing_is_said_while_the_session_answers_nor_by_the_hosts_own_listener(tmp_path, monkeypatch, why):
    """A healthy host is not paused because its standby went away: no standby is asked about here at all."""
    assert _daemon(tmp_path, monkeypatch, **why)._away() is None


def test_one_absence_has_one_beginning_though_the_wall_clock_is_stepped(tmp_path, monkeypatch):
    one, real = _daemon(tmp_path, monkeypatch), time.time
    first = one._away()["since"]
    monkeypatch.setattr(d.time, "time", lambda: real() + 300)
    assert one._away()["since"] == first
    one._away_since = time.monotonic() - 70                # it came back, and is gone again
    assert one._away()["since"] != first


def test_the_words_say_what_this_machine_saw_and_promise_nothing():
    now = time.time()
    said = away.lines(away.seen(_status(now)), now)
    assert re.fullmatch(r"no connection to the session from here since (\d\d \w+ )?\d\d:\d\d", said[0])
    assert "up to event 1948" in said[1] and said[2].startswith("if its hub has stopped") and "nobody takes the session over" in said[2]
    assert not any(re.search(r"\b(lost|dead|gone|promoted|elected|paused|cannot reach)\b", line) for line in said), said
    never = away.short(away.seen(_status(now, ever=False)), now)
    assert "yet, since this listener began" in never, "nobody here knows of the time before"
    copied = away.lines(away.seen(_status(now, copy={"seq": 1900, "taken_at": now - 3000.0})), now)
    assert len(copied) == 4 and "does not become the host by it" in copied[3]


def test_where_something_answers_that_is_said_and_not_no_connection(tmp_path, monkeypatch):
    """Another session's hub at that address, a refusal, an answer that cannot be read: other facts, with other remedies."""
    import httpx
    from collab.client.asks_first import WrongHub
    from collab.client.hub_client import WRONG_SESSION
    from collab.compatibility import PROTOCOL_MAJOR, OtherMajor
    ask = httpx.Request("GET", "http://127.0.0.1:1/")

    def status(code):
        return httpx.HTTPStatusError("x", request=ask, response=httpx.Response(code, request=ask))
    wrapped = httpx.ConnectError("another session answers there")
    wrapped.__cause__ = WrongHub("another session answers there")
    for fault, how in ((RuntimeError(WRONG_SESSION), "another_session"), (wrapped, "another_session"), (status(401), "refused"), (status(426), "unreadable"),
                       (RuntimeError("hub rejected our token (removed from the session?)"), "refused"),
                       (RuntimeError("host returned invalid health data"), "unreadable"),
                       (OtherMajor("x", PROTOCOL_MAJOR - 1), "says_older"), (OtherMajor("x", PROTOCOL_MAJOR - 1, True), "older_host"), (OtherMajor("x", PROTOCOL_MAJOR + 1), "newer_host"),
                       (httpx.ConnectError("refused"), ""), (httpx.ReadTimeout("x"), ""), (status(502), ""), (KeyError("a fault of ours"), ""),
                       (d.NoRoute("no authenticated session route is reachable"), ""), (RuntimeError("the hub closed our feed"), "")):
        assert away.answered(fault) == how, fault
    now, said = time.time(), set()
    for how, (what, remedy) in away.ANSWERS.items():
        first, _, third = away.lines(away.seen(_status(now, how=how)), now)
        assert first.startswith(what) and "connected until" in first and "no connection" not in first
        assert remedy in third and "collab resume" not in third and "nobody takes the session over" in third
        said.add(first)
        if how == "older_host":
            assert "collab-a2a<3" in third or "git checkout v2.5.1" in third, "with the way back, as this install takes it"
        else:
            assert "collab-a2a<" not in third and "git checkout" not in third and "go back" not in third, "and nowhere else: nobody signed that word"
    assert len(said) == len(away.ANSWERS) and away.seen(_status(now, how="something else"))["how"] == ""
    one = _daemon(tmp_path, monkeypatch)
    one._away_how = "refused"
    assert one._away()["how"] == "refused"
    # AT ONCE, not after a minute: this is no drop that mends itself.
    for how, told in (("older_host", True), ("says_older", True), ("", False)):
        assert (away.noted(tmp_path, gone=0.1, since=now, ever=False, seq=0, how=how) is not None) is told


@pytest.mark.parametrize("head, body, how", [
    ("200 OK", '{"session_id": "s_other"}', "another_session"), ("200 OK", "<html>sign in</html>", "unreadable"), ("200 OK", "[]", "unreadable"),
    ("403 Forbidden", "", "unreadable"), ("426 Upgrade Required", "", "unreadable"),
    ("200 OK", '{"session_id": "s_ours", "authority": "relinquished"}', "says_moved"), ("404 Not Found", "ERR_NGROK_3200", ""), ("502 Bad Gateway", "", ""), ("200 OK", '{"session_id": "s_ours"}', None)])
def test_the_choice_of_an_address_keeps_what_answered_at_those_it_did_not_take(head, body, how):
    """It said only that none was the session's hub, so «another session's hub answers there» was never said to anybody.
    NEVER «refuses this participant»: the check names nobody, and a sign-in wall's 403 told a person that they had
    perhaps been removed."""
    import asyncio
    from collab import routes

    async def asked():
        async def answer(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(f"HTTP/1.1 {head}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n{body}".encode())
            await writer.drain()
            writer.close()
        server, heard = await asyncio.start_server(answer, "127.0.0.1", 0), []
        listening = routes.HEARD.set(heard)
        try:
            fits = await routes.healthy(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", "s_ours", timeout=5)
        finally:
            routes.HEARD.reset(listening)
            server.close()
        return fits, heard
    fits, heard = asyncio.run(asked())
    assert fits is (how is None) and routes.worst(heard) == (how or "")
    assert away.answered(d.NoRoute("no authenticated session route is reachable", routes.worst(heard))) == (how or "")


@pytest.mark.parametrize("heard, told", [
    ([], ""), ([""], ""), (["another_session"], "another_session"), (["another_session", ""], ""), (["", "unreadable"], ""),
    (["another_session", "another_session"], "another_session"), (["another_session", "unreadable"], "unreadable"),
    (["", "says_moved"], "says_moved"), (["", "says_moved", "too_often"], "too_often"), (["says_moved", "another_session"], "says_moved")])
def test_one_stale_address_does_not_speak_for_the_others(heard, told):
    from collab import routes
    assert routes.worst(heard) == told


def test_of_two_addresses_one_answers_wrongly_and_one_is_silent(tmp_path, monkeypatch):
    """Another program on an old local port; and the session's own address, which merely did not answer in time."""
    import asyncio
    from collab import routes

    async def asked():
        async def wrong(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            body = b'{"session_id": "s_other"}'
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body)
            await writer.drain()
            writer.close()

        async def silent(reader, writer):
            await reader.read(-1)
            writer.close()
        old, real = [await asyncio.start_server(how, "127.0.0.1", 0) for how in (wrong, silent)]
        old_at, real_at = (f"http://127.0.0.1:{x.sockets[0].getsockname()[1]}" for x in (old, real))
        monkeypatch.setattr(routes, "PUBLIC_DEADLINE", 1.0)
        monkeypatch.setattr(routes, "trusted_local", lambda session: old_at)
        monkeypatch.setattr(routes, "load", lambda profile: {"public_url": "", "original_user_url": real_at, "standby_url": "", "standby_until": 0})
        heard = []
        listening = routes.HEARD.set(heard)
        try:
            chosen = await routes.select(SimpleNamespace(session_id="s_ours", url=real_at, dir=tmp_path, token="t"))
        finally:
            routes.HEARD.reset(listening)
            old.close()
            real.close()
        return chosen, heard
    chosen, heard = asyncio.run(asked())
    assert (chosen, heard) == ("", ["another_session", ""]) and routes.worst(heard) == ""


def test_an_answer_that_is_no_object_is_a_no_whoever_asks(monkeypatch):
    """With no session id known, a list passed for one that named none, and was then asked for its `authority`."""
    import asyncio
    from collab import routes

    async def asked():
        async def answer(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n[]")
            await writer.drain()
            writer.close()
        server = await asyncio.start_server(answer, "127.0.0.1", 0)
        try:
            return await routes.healthy(f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", None, timeout=5)
        finally:
            server.close()
    assert asyncio.run(asked()) is False


def test_a_copy_is_named_where_one_is_kept(tmp_path, monkeypatch):
    (tmp_path / "standby").mkdir()
    (tmp_path / "standby" / "replica.json").write_text(json.dumps({"snapshot": "x", "seq": 1900, "taken_at": 1.8e9}))
    assert _daemon(tmp_path, monkeypatch)._away()["copy"] == {"seq": 1900, "taken_at": 1.8e9}
    (tmp_path / "standby" / "replica.json").write_text("[]")
    assert "copy" not in _daemon(tmp_path, monkeypatch)._away()


@pytest.mark.parametrize("wrong", [None, [], {}, {"since": "10:31"}, {"since": True}, {"since": float("nan")}, {"since": -1}, {"since": 1e300}])
def test_a_status_that_says_something_else_is_not_believed(wrong):
    now = time.time()
    assert away.seen({**_status(now), "away": wrong}) is None


def test_the_last_word_of_a_listener_that_has_ended_is_no_news():
    now = time.time()
    assert away.seen(_status(now - 3600)) is None and away.seen(_status(now), state="offline") is None


def test_the_dashboard_says_all_of_it_and_nothing_when_the_host_answers():
    now = time.time()

    def drawn(status, state):
        ctx = panels.Context(snapshot={}, events=[], me_id="p_bob", me_name="bob", now=now, status=status, daemon_state=state)
        return [text for text, _ in health.render(ctx, 200, 40)]
    shown = drawn(_status(now), "reconnecting")
    assert shown[1:4] == away.lines(away.seen(_status(now)), now)
    assert not any("no connection" in line for line in drawn({"state": "live", "heartbeat": now, "away": None}, "live"))


def test_a_standbys_address_says_it_in_the_same_words_and_still_looks_like_no_hub():
    """To anybody who asks: so the one sentence, and nothing of the session."""
    words = away.TO_ANYBODY
    assert not re.search(r"\d", words), "since when is no stranger's to know"

    def ask(where, unconnected):
        return Door("s_secret", ("private", "public"), None, unconnected).answer(f"GET {EXT_PREFIX}{where} HTTP/1.1".encode())
    status, said = ask("/health", lambda: words)
    assert (status, said["connection"], said["error"]) == (503, words, "standby")
    assert "s_secret" not in json.dumps(said) and "1948" not in json.dumps(said)
    assert all("connection" not in ask(*how)[1] for how in (("/health", lambda: ""), ("/health", None), ("/identity", lambda: words)))
    assert ask("/identity", lambda: words)[0] == 503


def _checked(tmp_path, monkeypatch, capsys, **said):
    """(exit status, what is said of the listener) of `collab check`, as an agent reads it on its loop."""
    from collab import cli
    from collab.config import SessionProfile
    profile = SessionProfile(session_id="s_1", url="http://10.0.0.7:1", name="bob", host_name="ann", token="t", home=str(tmp_path / "home"), participant_id="p_bob",
                             working_path=str(tmp_path))
    profile.dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    (profile.dir / "status.json").write_text(json.dumps({**_status(now, **said), "version": "3.0.0"}))
    monkeypatch.setattr(SessionProfile, "current", classmethod(lambda cls: profile))
    monkeypatch.setattr(cli, "is_running", lambda p: 4242)
    monkeypatch.setattr(cli, "watchers", lambda p: [1])                 # somebody reads the feed: nothing else is wrong here
    code = cli.main(["check", "--json"])
    checks = json.loads(capsys.readouterr().out)["checks"]
    assert [one for one in checks if one["verdict"] == "fail" and one["check"] != "listener"] == []
    return code, next(one for one in checks if one["check"] == "listener")


@pytest.mark.parametrize("how", sorted({*away.ANSWERS, *away.AT_ONCE}))
def test_an_agent_on_its_loop_is_told_what_no_waiting_mends(tmp_path, monkeypatch, capsys, how):
    """«It retries on its own; if this persists the hub may be gone», with exit status 0, was said of each of them but the other major: of a host that is not updated yet, and of a firewall
    that shuts the entrance. EVERY reason is walked here, so that the next one cannot fall through."""
    code, said = _checked(tmp_path, monkeypatch, capsys, how=how)
    assert "retries on its own" not in said["fix"] and "is reconnecting" not in said["detail"] and said["fix"]
    if how in ("too_often", "not_shown"):
        assert code == 0 and said["verdict"] == "warn", "these do come back by themselves"
    else:
        assert code == 1 and said["verdict"] == "fail"
    if how not in away.OTHER_MAJOR:
        what, remedy = away.ANSWERS[how]
        assert said["detail"].startswith(what) and said["fix"] == remedy
    assert ("waiting mends nothing" in said["detail"]) is (how not in ("too_often", "not_shown", "entrance"))


def test_and_of_an_ordinary_drop_that_it_retries(tmp_path, monkeypatch, capsys):
    code, said = _checked(tmp_path, monkeypatch, capsys)
    assert code == 0 and said["detail"] == "the daemon is reconnecting" and "retries on its own" in said["fix"]


@pytest.mark.parametrize("how", ["", *sorted({*away.ANSWERS, *away.AT_ONCE})])
def test_the_start_of_a_listener_says_what_keeps_it_out(tmp_path, monkeypatch, capsys, how):
    """It said «daemon reconnecting» of a firewall and of a host that is not updated yet, as every start says for a second, and more of another major version alone."""
    from collab import cli
    from collab.client import onboard
    from collab.config import SessionProfile
    profile = SessionProfile(session_id="s_1", url="http://10.0.0.7:1", name="bob", host_name="ann", token="t", home=str(tmp_path / "home"), participant_id="p_bob",
                             working_path=str(tmp_path))
    profile.dir.mkdir(parents=True)
    status = _status(time.time(), gone=1.0, ever=False, how=how)
    (profile.dir / "status.json").write_text(json.dumps(status))
    monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
    monkeypatch.setattr(cli, "_effective", lambda *args: "reconnecting")
    monkeypatch.setattr(onboard, "ensure_daemon", lambda *args, **more: status)
    assert cli.main(["daemon", "start"]) == 0
    said = capsys.readouterr().out
    assert "daemon reconnecting" in said
    words = away.lines(away.seen(status), time.time())
    assert all(line in said for line in words) if how else not any(line in said for line in words), said
