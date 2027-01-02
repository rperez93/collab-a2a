"""A long line goes on in the rows that are free, HEALTH gives its rows away at 80×24 while nothing is wrong, and no size
of the screen hides a warning.

HEALTH cut «public route: not checked yet (the hub…» in a panel with room under it, and at 80×24 four rows of it, each cut
at 24 columns, stood where the plan has none. The danger in giving them away is the rest of this file.
"""
from __future__ import annotations

import time

import pytest

from collab.client import dashboard as D
from collab.client import layout
from collab.client import panels as P
from collab.client import tui as T
from collab.client.panels import health
from collab.columns import width as columns
from test_the_dashboard_answers_the_five_questions import HERE, FakeModel, _isolated, _paint  # noqa: F401 – fixture

NOW = 1_800_000_000.0
FAULT = {"journal_error": "OperationalError"}
SAYS = "station journal unreadable"


@pytest.fixture(autouse=True)
def _no_record_of_this_process(monkeypatch):
    """HEALTH falls back to the viewer's own diagnostics, and in a run of 227 files another test's had lost records: a
    warning, and rightly on the screen."""
    from collab import diagnostics
    monkeypatch.setattr(diagnostics, "status", lambda: {"recording": True})


def _viewer(tmp_path, station=None):
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.dash.local_machine = HERE
    viewer.dash.station_at = float("inf")
    viewer.dash.station = station or {}
    return viewer


def test_health_goes_on_in_the_next_row_while_it_has_one(tmp_path):
    ctx = D.context(_viewer(tmp_path, FAULT))
    lines = health.said(ctx)
    whole = P.render("health", ctx, 38, 30)
    assert not any("…" in text for text, _ in whole) and all(columns(text) <= 38 for text, _ in whole)
    assert " ".join(" ".join(text.split()) for text, _ in whole) == " ".join(" ".join(text.split()) for text, _ in lines)
    for height in range(1, 30):
        drawn = P.render("health", ctx, 38, height)
        assert len(drawn) <= height and SAYS in " ".join(text for text, _ in drawn), (height, drawn)
    assert P.render("health", ctx, 38, 4)[-1] == (f"+{len(lines) - 3} more · key 5", "dim"), "the one warning is drawn"


def test_a_task_goes_on_in_the_next_row_and_never_loses_its_owner():
    """At 80×24 «Export invoices as CSV  c…» stood above six empty rows. Where every row is taken, the title gives way."""
    from test_a_conversation_is_what_was_said_and_done import ctx_of
    ctx = ctx_of()
    ctx.snapshot["tasks"] = [{"id": f"T_{n:012d}", "state": "TASK_STATE_WORKING", "title": "Export the invoices of a month as CSV",
                              "owner": "claude-1", "updated_at": 9 - n} for n in range(3)]
    for height in (12, 6, 3, 2):
        rows = [text for text, _ in P.render("tasks", ctx, 53, height)]
        shown = min(3, height if height >= 3 else height - 1)
        assert len(rows) <= height and " ".join(rows).count("claude-1") == shown and all(columns(row) <= 53 for row in rows), rows
    assert not any("…" in text for text, _ in P.render("tasks", ctx, 53, 12))


def test_at_80_by_24_health_is_not_there_while_nothing_is_wrong_and_5_opens_it(tmp_path, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)         # with `now` alone the activity's age goes by the machine's clock
    viewer = _viewer(tmp_path)
    screen = _paint(viewer, 80, 24, now=NOW)
    assert "HEALTH" not in screen and "SINCE YOU LEFT" in screen and "TEAM" in screen
    assert "HEALTH" in _paint(_viewer(tmp_path), 120, 40, now=NOW)
    viewer.handle(ord("5"))
    opened = _paint(viewer, 80, 24, now=NOW)
    assert "▶ HEALTH" in opened and "daemon live" in opened
    viewer.handle(27)
    assert _paint(viewer, 80, 24, now=NOW) == screen


@pytest.mark.parametrize("size", [(80, 24), (120, 40), (100, 24), (80, 40), (60, 16), (50, 12), (44, 10), (30, 8), (200, 9)])
def test_no_size_hides_a_warning_of_healths(tmp_path, size):
    """In its panel where there is one, and else at the foot, which every size has."""
    screen = _paint(_viewer(tmp_path, FAULT), *size, now=NOW)
    assert ("station journal" if size[0] < 80 else SAYS[:18]) in " ".join(screen.split()), screen
    if size == (80, 24):
        assert "─ HEALTH" in screen
    tones = {tone for _, _, text, tone in D.frame(_viewer(tmp_path, FAULT), *size, now=NOW) if "station journal" in text}
    assert tones and tones <= {"warn", "bad"}


def test_a_warning_that_comes_and_goes_brings_the_panel_and_takes_it_away(tmp_path, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)         # with `now` alone the activity's age goes by the machine's clock
    viewer = _viewer(tmp_path)
    before = _paint(viewer, 80, 24, now=NOW)
    viewer.dash.station = dict(FAULT)
    assert "─ HEALTH" in _paint(viewer, 80, 24, now=NOW)
    viewer.dash.station = {}
    assert _paint(viewer, 80, 24, now=NOW) == before


def test_a_layout_somebody_chose_keeps_the_health_they_put_in_it(tmp_path):
    import json
    (tmp_path / "config.json").write_text(json.dumps({"dashboard_layout": {"default": {
        "split": "rows", "sizes": [50, 50], "children": [{"panel": "health"}, {"panel": "conversation"}]}}}))
    assert "HEALTH" in _paint(_viewer(tmp_path), 80, 24, now=NOW)


def test_what_is_taken_out_of_a_layout_leaves_its_room_to_the_others():
    tree = D.DEFAULT.default
    left = layout.without(tree, "health")
    assert layout.panels_in(left) == [n for n in layout.panels_in(tree) if n != "health"]
    placed = layout.arrange(left, 80, 20).placements
    assert sum(p.width * p.height for p in placed) == 80 * 20
    assert layout.without(layout.Panel("health"), "health") is None and layout.without(tree, "nothing") == tree
    for name in ("team", "since_you_left"):
        left = layout.without(left, name)
    assert layout.panels_in(left) == ["tasks", "conversation"]
