"""A scene that somebody's agent wrote, from a file (D4.5 in its other form): «a requested scene change».

The faults: one that was good when it was checked and is not now; one that somebody else could have written; one too
large, with something to run in it, or with a character that no ASCII terminal has; and a bad one that takes the panel.
"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from collab import scene_cli
from collab.client import scene_files as F
from collab.client import scenes as S
from collab.client.panels import Context, render
from collab.protocol import Envelope
from test_a_scene_cannot_carry_an_escape_sequence import STATION


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "machine" / "config.json"))
    where = tmp_path / "machine" / "scenes"
    where.mkdir(parents=True, mode=0o700)
    os.chmod(where.parent, 0o700)
    F._READ.clear()
    chosen = {"is": "station"}
    monkeypatch.setattr(F, "chosen", lambda: chosen["is"])
    return where


def put(folder, data, name="station.json"):
    path = folder / name
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    path.chmod(0o600)
    return path


def picture(**kw):
    events = [Envelope(seq=1, kind="chat", sender="ann", sender_id="p_a", text="hi", room="general"),
              Envelope(seq=2, kind="chat", sender="bob", sender_id="p_b", to="cal", to_id="p_c", text="zqPRIVATE")]
    ctx = Context(snapshot={}, events=events, me_id="p_a", me_name="ann", now=0.0, **kw)
    return [text for text, _ in render("scene", ctx, 60, 7)]


def test_the_plans_own_scene_is_drawn_from_its_file_in_ascii(folder):
    put(folder, STATION)
    lines = picture()
    assert lines and all(line.isascii() for line in lines) and "zqPRIVATE" not in str(lines) and not any("bob" in x for x in lines)
    assert picture(tick=0, reduced_motion=True) == picture(tick=3, reduced_motion=True), "it moves with motion reduced"


@pytest.mark.parametrize("spoil, words", [
    (lambda f, p: p.write_text(json.dumps({**STATION, "name": "x" * 5000})), "over the 4096-byte limit"),
    (lambda f, p: p.write_text(json.dumps({**STATION, "command": "rm -rf ~"})), "command"),
    (lambda f, p: p.write_text(json.dumps({**STATION, "nodes": {"participant": {"glyph": "\u732b"}}})), "no ASCII form"),
    (lambda f, p: p.write_text("{"), "not JSON"), (lambda f, p: p.chmod(0o622), "others may write to"), (lambda f, p: p.unlink(), "no file for it")],
    ids=["too large", "something to run", "not ascii", "cut short", "written by others", "gone"])
def test_a_scene_that_is_no_longer_good_costs_its_picture_and_says_so(folder, spoil, words):
    path = put(folder, STATION)
    good = picture()
    spoil(folder, path)
    lines = picture()
    assert words in lines[-1] and lines != good and len(lines) > 1, lines
    with pytest.raises(S.SceneError, match=words):
        F.load("station")


def test_a_requested_scene_is_used_only_if_it_is_good(folder, monkeypatch, capsys):
    from collab import runtime_settings
    saved = []
    monkeypatch.setattr(runtime_settings, "set_value", lambda name, value: saved.append((name, value)))
    ask = lambda action, name="station": scene_cli.run(SimpleNamespace(scene_action=action, name=name, json=False))  # noqa: E731
    put(folder, {**STATION, "fps": 30})
    assert [ask("check"), ask("use")] == [1, 1] and saved == []
    put(folder, STATION)
    assert [ask("check"), ask("preview"), ask("use"), ask("use", "quiet")] == [0, 0, 0, 0]
    assert saved == [("dashboard_scene", "station"), ("dashboard_scene", "quiet")]
    assert "claude-1" in capsys.readouterr().out


def test_without_colour_the_picture_has_no_tones(folder, monkeypatch):
    put(folder, STATION)
    monkeypatch.setenv("NO_COLOR", "1")
    ctx = Context(snapshot={}, events=[Envelope(seq=1, kind="chat", sender="ann", sender_id="p_a", text="hi")], me_id="p_a", me_name="ann", now=0.0)
    assert {tone for _, tone in render("scene", ctx, 60, 7)[:-1]} <= {"text"}
