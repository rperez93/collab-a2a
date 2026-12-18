"""Typed layout commands: validated, redrawn, written – and only then called saved.

Plan section 3, «Changing the layout by talking», row D4.4 (mechanics). The
faults: «saved» said for a write that failed; a failed write that leaves a
half-written settings file; an edit made in another terminal silently
overwritten; a «for this session» change that reaches the file; another
participant's settings touched; an invalid layout applied before it was
checked.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from collab.client import layout_commands as LC
from collab.client.dashboard import DEFAULT
from collab.client.layout import LayoutRecord, panels_in


@pytest.fixture
def config(tmp_path, monkeypatch):
    path = tmp_path / "machine" / "config.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"theme": "midnight"}))
    monkeypatch.setenv("COLLAB_CONFIG", str(path))
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home-a"))
    (tmp_path / "home-a").mkdir()
    return path


def _commands(**kw):
    return LC.Commands(default=DEFAULT, **kw)


# --- parsing -------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("place scene right of team", None),
    ("place scene right team 25%", LC.LayoutChange("place", "scene", "right", "team", 25)),
    ("move health above tasks", LC.LayoutChange("move", "health", "above", "tasks")),
    ("resize team 40%", LC.LayoutChange("resize", "team", size=40)),
    ("stack timeline under tasks", LC.LayoutChange("stack", "timeline", "below", "tasks", 50)),
    ("hide health for this session", LC.LayoutChange("hide", "health", session=True)),
    ("restore scene for ghostty only", LC.LayoutChange("restore", "scene", backend="ghostty")),
    (":undo", LC.LayoutChange("undo")),
    ("resize team 100%", None),
    ("hide terminal", None),
    ("make it pretty", None),
])
def test_commands_parse_to_typed_changes_or_are_refused_with_usage(text, expected):
    """A typo is a refusal that says what is accepted, never a guess at what was meant."""
    if expected is None:
        with pytest.raises(LC.CommandError):
            LC.parse(text)
    else:
        assert LC.parse(text) == expected


# --- applying ------------------------------------------------------------------------------

def test_every_operation_yields_a_record_that_passes_validation():
    """Sizes still sum to 100 per split, no panel twice, needs_you still pinned."""
    record = DEFAULT
    for text in ("hide health", "restore health", "move health above tasks", "resize team 40%",
                 "place scene right conversation 30%", "stack timeline under tasks", "hide scene"):
        record = LC.apply_change(record, LC.parse(text))
        assert LayoutRecord.from_dict(record.to_dict()) == record, text
        assert "needs_you" in record.pinned
    assert "scene" in record.hidden and "scene" not in panels_in(record.default)


@pytest.mark.parametrize("text,reason", [
    ("place team right tasks", "already placed"),
    ("hide goal", "not placed"),
    ("move team left team", "beside itself"),
    ("restore team", "not hidden"),
])
def test_an_impossible_change_is_refused_with_the_reason_and_nothing_changes(config, text, reason):
    """Validation before anything is drawn or written."""
    before = config.read_bytes()
    redrawn = []
    message = _commands(on_apply=redrawn.append).run(text)
    assert message.startswith("layout refused") and reason in message
    assert redrawn == [] and config.read_bytes() == before


def test_hiding_the_last_panel_is_refused():
    """A dashboard with nothing on it is not a layout."""
    record = LayoutRecord.from_dict({"default": {"panel": "conversation"}})
    with pytest.raises(Exception, match="empty"):
        LC.apply_change(record, LC.parse("hide conversation"))


# --- the order: validate, redraw, write, then say ---------------------------------------------

def test_saved_is_said_only_after_the_write_returned(config):
    """The event order is the contract: redraw, write, report."""
    events = []

    def write(value):
        events.append("write")
        from collab.runtime_settings import set_value
        set_value("dashboard_layout", value)

    commands = _commands(write=write, on_apply=lambda record: events.append("redraw" if record else "clear"))
    message = commands.run("hide health")
    assert events == ["redraw", "write", "clear"]
    assert message == "layout saved for every terminal"
    stored = json.loads(config.read_text())["dashboard_layout"]
    assert "health" in stored["hidden"]


def test_a_failed_write_is_applied_not_saved_and_leaves_the_file_byte_identical(config):
    """A read-only settings directory: the screen changes, the file does not, the words say so."""
    if os.geteuid() == 0:
        pytest.skip("root ignores directory permissions")
    before = config.read_bytes()
    redrawn = []
    config.parent.chmod(0o500)
    try:
        message = _commands(on_apply=redrawn.append).run("hide health")
    finally:
        config.parent.chmod(0o700)
    assert message.startswith("layout applied, NOT saved:")
    assert redrawn and redrawn[-1] is not None and "health" in redrawn[-1].hidden
    assert config.read_bytes() == before


def test_an_edit_made_in_another_terminal_is_not_overwritten(config):
    """Stale baseline: refused with reload or merge; merge re-applies this change on theirs."""
    from collab.runtime_settings import set_value
    mine = _commands()
    set_value("dashboard_layout", LC.apply_change(DEFAULT, LC.parse("resize team 60%")).to_dict())
    after_theirs = config.read_bytes()
    message = mine.run("hide health")
    assert "NOT applied" in message and "«:reload»" in message and "«:merge»" in message
    assert config.read_bytes() == after_theirs
    merged = mine.run("merge")
    assert merged == "layout saved for every terminal"
    stored = LayoutRecord.from_dict(json.loads(config.read_text())["dashboard_layout"])
    assert "health" in stored.hidden                       # mine
    # Theirs, kept: team 60 beside since 20 once health left the column,
    # renormalised to whole percentages in the same 3:1 proportion.
    assert stored.default.children[0].sizes == (75, 25)


def test_reload_takes_the_other_terminals_layout(config):
    from collab.runtime_settings import set_value
    mine = _commands()
    set_value("dashboard_layout", LC.apply_change(DEFAULT, LC.parse("hide health")).to_dict())
    assert "NOT applied" in mine.run("hide since_you_left")
    assert mine.run("reload") == "layout reloaded from the saved setting"
    assert mine.run("hide since_you_left") == "layout saved for every terminal"


def test_a_session_change_is_drawn_and_never_written(config):
    """«for this session»: in memory, gone with the viewer; the file never moves."""
    before = config.read_bytes()
    redrawn = []
    commands = _commands(on_apply=redrawn.append)
    assert commands.run("hide health for this session") == "layout applied for this session only – not saved"
    assert "health" in commands.current().hidden and "health" in redrawn[-1].hidden
    assert config.read_bytes() == before
    assert "health" not in _commands().current().hidden      # a new viewer never saw it


def test_for_tmux_only_writes_the_tmux_tree_and_leaves_the_default(config):
    """A per-terminal change edits that terminal's entry alone."""
    assert _commands().run("hide health for tmux only") == "layout saved for tmux"
    stored = LayoutRecord.from_dict(json.loads(config.read_text())["dashboard_layout"])
    assert "health" not in panels_in(stored.tmux) and "health" in panels_in(stored.default)


def test_undo_walks_back_ten_saved_layouts_and_no_further(config):
    """Ten steps of local history, each one a real write; then «nothing to undo»."""
    commands = _commands()
    sizes = list(range(20, 75, 5))           # eleven saves
    for size in sizes:
        assert commands.run(f"resize team {size}%") == "layout saved for every terminal"
    for size in reversed(sizes[:-1][-10:]):
        assert commands.run("undo") == "layout restored for every terminal"
        stored = LayoutRecord.from_dict(json.loads(config.read_text())["dashboard_layout"])
        assert stored.default.children[0].sizes[0] == size
    assert commands.run("undo") == "nothing to undo"


def test_undo_to_never_saved_unsets_the_setting(config):
    """The first change undone returns to «unset», not to a copy of the default."""
    commands = _commands()
    commands.run("hide health")
    assert commands.run("undo") == "layout restored for every terminal"
    assert "dashboard_layout" not in json.loads(config.read_text())


def test_another_participants_settings_are_byte_identical(config, tmp_path, monkeypatch):
    """Two state dirs: saving a layout from one touches neither agent's own settings file."""
    homes = [tmp_path / "home-a", tmp_path / "home-b"]
    homes[1].mkdir()
    for home, colour in zip(homes, ("red", "blue")):
        (home / "agent-settings.json").write_text(json.dumps({"color": colour, "display_name": home.name}))
    before = [(home / "agent-settings.json").read_bytes() for home in homes]
    monkeypatch.setenv("COLLAB_HOME", str(homes[0]))
    assert _commands().run("hide health") == "layout saved for every terminal"
    assert [(home / "agent-settings.json").read_bytes() for home in homes] == before
    assert json.loads(config.read_text())["theme"] == "midnight"      # the rest of the file kept


# --- inside the dashboard ----------------------------------------------------------------------

def test_the_colon_line_runs_a_command_and_the_dashboard_redraws(config, tmp_path, monkeypatch):
    """`:hide health` Enter – the HEALTH panel is gone from the next frame, and it says saved."""
    from collab.client import dashboard as D
    from collab.client import tui as T
    from test_the_dashboard_answers_the_five_questions import FakeModel, _paint
    monkeypatch.setattr(T, "_LAYOUT_BACKEND", [""])
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.dash.local_machine = ""
    assert "HEALTH" in _paint(viewer, 120, 40)
    viewer.handle(ord(":"))
    for ch in "hide health":
        assert viewer.handle(ord(ch)) is True              # q, m, b … are text on this line
    viewer.handle(10)
    screen = _paint(viewer, 120, 40)
    assert "HEALTH" not in screen and "layout saved for every terminal" in screen
