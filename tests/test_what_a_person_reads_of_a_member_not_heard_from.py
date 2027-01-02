"""«online», «not heard from for 75 s» and «offline», wherever somebody reads who is here.

One that nothing comes from stood everywhere as online, in green, and was counted. It is said now beside the number and not in
it; and never as «offline», which the hub does not know. By the hub's clock: this machine's own may be minutes off.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import time
from types import SimpleNamespace

import httpx
import pytest

from collab import cli, resume_report, unheard
from collab.client.panels import Context, health, team, work
from collab.config import SessionProfile

HUB_AHEAD = 540.0


def _roster(quiet=75):
    """bob is here, cal's machine has said nothing for `quiet` seconds, dan is gone. The hub's clock is nine minutes ahead."""
    now = time.time()
    here = {"present": True, "focus": "", "is_host": False, "last_seen": now, "stats": {}, "meta": {}}
    working = {"state": "working", "what": "the parser", "since": now - 300, "stated_at": now - 20}
    return {"host": "ann", "you": "ann", "you_id": "p_ann", "server_time": now + HUB_AHEAD, "fetched_at": now, "session_id": "s_1", "participants": [
        {**here, "id": "p_ann", "name": "ann", "connected": True, "is_host": True},
        {**here, "id": "p_bob", "name": "bob", "connected": True},
        {**here, "id": "p_cal", "name": "cal", "connected": True, "not_heard_since": int(now + HUB_AHEAD - quiet), "activity": working},
        {**here, "id": "p_dan", "name": "dan", "connected": False}]}


def _plain(text):
    return " ".join(re.sub(r"\x1b\[[0-9;]*m", "", text).split())


def _typed(monkeypatch, tmp_path, *words, snapshot=None, status=None):
    snapshot = _roster() if snapshot is None else snapshot
    profile = SessionProfile(session_id="s_1", url="http://h", name="ann", host_name="ann", token="t", participant_id="p_ann", home=str(tmp_path / "home"))
    (tmp_path / "home" / "sessions" / "s_1").mkdir(parents=True, exist_ok=True)
    asked = SimpleNamespace(snapshot=lambda *a, **k: snapshot, participants=lambda: snapshot)
    monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
    monkeypatch.setattr(cli, "_client", lambda profile: contextlib.nullcontext(asked))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        args = cli.build_parser().parse_args(words)
        assert args.func(args) == 0
    return out.getvalue()


@pytest.mark.parametrize("words", [("who",), ("activity",), ("stats",)])
def test_the_commands_say_it_for_how_long_and_call_nobody_offline_for_it(words, monkeypatch, tmp_path):
    lines = [_plain(line) for line in _typed(monkeypatch, tmp_path, *words).splitlines()]
    (cal,) = [line for line in lines if re.search(r"\bcal\b", line)]
    assert re.search(r"not heard from for 7[5-9] s", cal), cal
    assert "offline" not in cal and "online" not in cal
    (bob,) = [line for line in lines if re.search(r"\bbob\b", line)]
    (dan,) = [line for line in lines if re.search(r"\bdan\b", line)]
    assert "not heard" not in bob + dan and "offline" in dan


def test_the_commands_for_a_program_give_the_moment(monkeypatch, tmp_path):
    for words, rows in ((("activity", "--json"), lambda said: said), (("stats", "--json"), lambda said: said["participants"])):
        by = {row["name"]: row for row in rows(json.loads(_typed(monkeypatch, tmp_path, *words)))}
        assert type(by["cal"]["not_heard_since"]) in (int, float) and by["bob"]["not_heard_since"] is None
        assert by["cal"]["connected"] is True


def test_the_panels_say_it_and_do_not_count_it(monkeypatch):
    ctx = Context(snapshot=_roster(), events=[], me_id="p_ann", me_name="ann", now=time.time(), daemon_state="live")
    said = [text for text, _ in health.said(ctx)]
    assert "online: 2 of 4 · 1 not heard from" in said
    assert [tone for text, tone in health.said(ctx) if text.startswith("online")] == ["warn"]
    cal = next(p for p in ctx.snapshot["participants"] if p["name"] == "cal")
    dot, word, tone = team._state(cal, ctx)
    assert re.fullmatch(r"not heard from for 7[5-9] s", word) and tone == "warn", "and not «working», which nobody has heard since"
    assert dot != "○", "that is offline"


def test_nobody_is_here_to_look_at_a_report_where_the_only_one_was_not_heard_from():
    roster = _roster()
    roster["participants"] = [p for p in roster["participants"] if p["name"] in ("ann", "cal")]
    goal = SimpleNamespace(state="reported", asker="p_ann", holder="p_x", id="g", at=time.time())
    ctx = Context(snapshot=roster, events=[], me_id="p_ann", me_name="ann", now=time.time())
    from unittest import mock
    with mock.patch.object(work, "goals", lambda ctx: {"g": goal}):
        assert work.unverified(ctx) == [(goal, "nobody else is here to verify it")]
        del roster["participants"][1]["not_heard_since"]
        assert (goal, "nobody else is here to verify it") not in work.unverified(ctx), "the control"


def test_the_viewers_list_and_its_count(monkeypatch):
    from collab.client import tui
    model = SimpleNamespace(profile=SimpleNamespace(name="ann"), snapshot=_roster(), roster_is_current=lambda: True, snapshot_age=lambda: "",
                            participants=lambda: model.snapshot["participants"], own_stats=None)
    rows = [row.text for row in tui.roster_rows(model, 120)]
    (cal,) = [text for text in rows if " cal" in text]
    assert re.search(r"not heard from for 7[5-9] s", cal) and "◌" in cal
    (bob,) = [text for text in rows if " bob" in text]
    assert "online" in bob and "not heard" not in bob


@pytest.mark.parametrize("here, quiet, words", [(1, 1, "+1 1 not heard from"), (0, 1, "+0 1 not heard from"), (2, 0, "+2"), (0, 0, "alone")])
def test_the_status_line_says_it_beside_the_number(here, quiet, words):
    from collab.statusline import render
    line = _plain(render.render({"name": "ann", "host": "ann", "is_host": True, "state": "live", "others_connected": here,
                                 "others_not_heard_from": quiet, "heartbeat": time.time()}))
    assert words in line and ("not heard from" in line) is bool(quiet), line


def test_a_resumed_sessions_report_names_it_apart_from_those_who_are_offline(tmp_path):
    directory = tmp_path / "s"
    directory.mkdir()
    (directory / "snapshot.json").write_text(json.dumps(_roster()))
    facts = resume_report.build(directory)
    assert (facts["offline"], facts["not_heard_from"]) == (["dan"], ["cal"])
    assert "offline: dan · not heard from: cal · " in resume_report.line(facts)
    (directory / "snapshot.json").write_text(json.dumps({**_roster(), "participants": _roster()["participants"][:2]}))
    assert "heard" not in resume_report.line(resume_report.build(directory))


async def test_the_hubs_clock_goes_on_through_a_roster_that_did_not_change(tmp_path, monkeypatch):
    """Nothing changed, says the hub (304), and the listener wrote «read now» over the hub's time of the first reading: «75 s»
    stayed 75 s for as long as the member was silent."""
    from collab.client.daemon import Daemon
    monkeypatch.setattr("collab.routes.generation", lambda profile: (1, 1, 1))
    at = time.time()
    listener = SimpleNamespace(profile=SimpleNamespace(url="http://hub", token="t", dir=tmp_path), paths=SimpleNamespace(root=tmp_path),
                               snapshot={"participants": [], "server_time": at + HUB_AHEAD - 100, "fetched_at": at - 100},
                               _snapshot_etag="e", _snapshot_target=("http://hub", "t"), _maybe_refresh_skills=lambda client: None,
                               _review=None)
    monkeypatch.setattr(Daemon, "_maybe_read_capabilities", lambda self: None)
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(304))) as client:
        await Daemon._fetch_snapshot(listener, client)
    assert abs(unheard.hub_now(listener.snapshot) - (time.time() + HUB_AHEAD)) < 2


def test_the_viewers_first_line_counts_it_as_neither(tmp_path):
    from collab.client import tui
    from test_bind_forms_and_header import _model, _Pane
    model = _model(tmp_path, state="live")
    model.snapshot["participants"][0]["not_heard_since"] = time.time() - 75
    win = _Pane()
    with contextlib.suppress(Exception):                    # no real terminal; the text is what matters
        tui.Tui(model)._draw(win)
    assert "1/3 online, 1 not heard from" in " ".join(win.text)


def test_the_listener_writes_both_numbers_and_the_status_says_them(tmp_path):
    from collab.client.daemon import Daemon
    from collab.client.daemon_files import DaemonPaths
    profile = SessionProfile(session_id="s_1", url="http://h", name="ann", host_name="ann", token="t", participant_id="p_ann", home=str(tmp_path / "home"))
    profile.save()
    listener = Daemon(profile)
    try:
        listener.snapshot = _roster()
        listener.write_status()
    finally:
        listener.inbox.close()
    status = json.loads(DaemonPaths(profile.dir).status.read_text())
    assert (status["others_connected"], status["others_not_heard_from"], status["others_total"]) == (1, 1, 3)


def test_the_dashboards_rows_say_it_and_a_roster_that_is_not_live_says_nothing():
    by = {row["name"]: row for row in cli.dashboard_rows(_roster(), None)}
    assert re.fullmatch(r"not heard from for 7[5-9] s", by["cal"]["not_heard_from"])
    assert by["cal"]["connected"] is True and by["bob"]["not_heard_from"] == by["dan"]["not_heard_from"] == ""
    assert {row["not_heard_from"] for row in cli.dashboard_rows(_roster(), None, live=False)} == {""}
