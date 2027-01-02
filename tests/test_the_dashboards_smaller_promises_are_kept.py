"""Four things that a person was promised of the dashboard, and what it did instead.

- a panel's «old, from 14:31» was yesterday's as well as today's;
- a send that was settled as «unknown», and refused after all, stayed «unknown», and armed a key for a draft that was another by then;
- `:preview NAME` and `:reset scene` were «not a layout command»;
- who is expected from another machine (`team_remote`) was named in the plan before Enter, and by no panel after it."""
from __future__ import annotations

import json
import os
import time

import pytest

from collab.client import composer as C
from collab.client import dashboard as D
from collab.client import script_panels
from collab.client import tui as T
from test_the_composer_names_its_destination import Recorder, _composer, _enter, _settle, _type
from test_the_dashboard_answers_the_five_questions import FakeModel, _isolated, _paint  # noqa: F401 – fixture


def test_a_panel_that_is_old_says_the_day_where_it_is_not_today(monkeypatch):
    runner = script_panels.Runner(None, lambda: b"")
    noon = time.mktime((2026, 12, 27, 12, 0, 0, 0, 0, -1))
    shown = script_panels.Shown((20, 5), drawing=script_panels.read("words"), why="it ended with status 1")
    runner._panels["my:a"] = shown
    real = time.localtime
    monkeypatch.setattr(script_panels.time, "localtime", lambda at=None: real(noon if at is None else at))
    shown.good_at = noon - 3600
    assert runner.heading("my:a") == "my:a · old, from 11:00 · it ended with status 1"
    shown.good_at = noon - 86400
    assert runner.heading("my:a") == "my:a · old, from 2026-12-26 12:00 · it ended with status 1"


@pytest.mark.parametrize("more", [" and more", ""], ids=["the draft has grown", "the draft stands as it was"])
def test_a_send_that_was_refused_after_all_is_said_to_be(tmp_path, monkeypatch, more):
    import threading
    monkeypatch.setattr(C, "STUCK_SECONDS", 0.05)
    gate = threading.Event()
    composer, _ = _composer(tmp_path, send=Recorder(C.Receipt(False, "not sent", "the room is closed", anyway="less: it reads no keys", keepable=True), gate=gate))
    composer.open()
    composer.handle(C.TAB)
    _type(composer, "maybe")
    _enter(composer)
    time.sleep(.1)
    composer.poll()
    item = composer.items[-1]
    assert item.state == "outcome unknown" and composer.text == "maybe"
    _type(composer, more)
    gate.set()
    _settle(composer)
    assert (item.state, item.unknown) == ("not sent", False)
    assert "was not sent after all: the room is closed" in composer.notice and "can be sent again" in composer.notice
    assert composer.text == "maybe" + more, "the draft was given back once, and is the person's"
    assert composer._refused is None, "one key would type what was refused long ago"
    assert composer._keepable is None, "and one would keep it for the host, beside the draft that the person has again"


@pytest.fixture()
def viewer(tmp_path):
    one = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    one.say = lambda text: [one.handle(key) for key in (":" + text + "\n").encode()]
    scenes = tmp_path / "scenes"
    scenes.mkdir(mode=0o700)
    os.chmod(tmp_path, 0o700)
    (scenes / "station.json").write_text(json.dumps({"scene": 1, "name": "station", "nodes": {"participant": {"glyph": "[=]"}},
                                                     "edges": {"message": {"path": "-", "marker": ">", "steps": 6}}}))
    (scenes / "bad.json").write_text('{"scene": 1, "name": "bad", "command": "x"}')
    for path in scenes.iterdir():
        path.chmod(0o600)
    return one


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
def test_a_scene_is_previewed_in_the_dashboard_as_the_command_does(viewer, size, capsys):
    from types import SimpleNamespace
    from collab import scene_cli
    viewer.say("preview station")
    screen = _paint(viewer, *size)
    assert "SCENE · preview of station" in screen and "[=]" in screen and "made-up events" in screen.splitlines()[-1]
    assert screen.splitlines()[-1].strip().endswith("Esc back")
    assert scene_cli.run(SimpleNamespace(scene_action="preview", name="station", json=False)) == 0
    assert capsys.readouterr().out.splitlines() == list(scene_cli.previewed("station", 60)), "the command shows another"
    viewer.handle(27)
    assert "preview of" not in _paint(viewer, *size)


def test_a_bad_scene_is_not_previewed_and_the_built_in_comes_back(viewer):
    from collab.runtime_settings import get, set_value
    viewer.say("preview bad")
    assert viewer.dash.over is None and viewer.dash.notice.startswith("bad: ") and "command" in viewer.dash.notice
    viewer.say("preview")
    assert viewer.dash.over is None and "preview NAME" in viewer.dash.notice
    set_value("dashboard_scene", "station")
    viewer.say("reset scene")
    assert get("dashboard_scene") == "team-map" and viewer.dash.notice == "the dashboard draws team-map"
    viewer.say("hide health")
    assert "saved" in viewer.dash.notice, "a layout command is still one"


def test_who_is_expected_from_elsewhere_stands_in_team_until_they_are_here(viewer):
    from collab.runtime_settings import set_value
    set_value("team_remote", [{"name": "erin", "machine": "studio"}, {"name": "Friday", "machine": "studio"}])
    screen = _paint(viewer, 160, 60)
    assert "○ erin  expected from studio, not here yet" in screen and screen.lower().count("friday  expected") == 0, screen
    viewer.model.snapshot = {**viewer.model.snapshot, "participants": [*viewer.model.snapshot["participants"], {"id": "p_e", "name": "erin"}]}
    assert "expected" not in _paint(viewer, 160, 60), "they are here, or were"
    set_value("team_remote", [{"name": "fred"}])
    assert "○ fred  expected, not here yet" in _paint(viewer, 160, 60), "a setting changed in another terminal"


def test_whoever_is_here_is_not_pushed_out_by_who_is_not(viewer):
    from collab.client.panels import team
    from collab.runtime_settings import set_value
    set_value("team_remote", [{"name": f"later{n}"} for n in range(9)])
    ctx = D.context(viewer)
    rows = [text for text, _ in team.render(ctx, 60, 5)]
    people = [p["name"] for p in ctx.snapshot["participants"]]
    assert all(any(name in row for row in rows) for name in people[:4]) and rows[-1] == "  +9 expected, not here yet", rows


def test_whoever_is_here_keeps_their_rows_whoever_is_not(viewer):
    """Nine names that were expected cut each of four members to a line, so that all nine fitted (review, S5)."""
    from collab.client.panels import team
    from collab.runtime_settings import set_value
    alone = [text for text, _ in team.render(D.context(viewer), 90, 14)]
    for many in (3, 9):
        set_value("team_remote", [{"name": f"later{n}"} for n in range(many)])
        rows = [text for text, _ in team.render(D.context(viewer), 90, 14)]
        assert rows[:len(alone)] == alone and len(rows) <= 14 and "expected" in rows[len(alone)], rows


def test_a_scene_of_ones_own_is_previewed_in_plain_letters(viewer):
    from collab import scene_cli
    assert all(line.isascii() for line in scene_cli.previewed("station", 60))
