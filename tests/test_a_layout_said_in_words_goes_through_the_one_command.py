"""`collab layout`: the plan's four sentences, as a person's own agent says them for it (D4.4).

The step from a sentence to these words is the agent's, by the skill `collab-watch`. Held here is what follows it: one
parser and one way to save, shared with the dashboard's `:` line; nothing overwritten that was not read; «saved» only of
what is; and an undo that a person can say of what their agent did.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from collab import layout_cli
from collab.client import dashboard as D
from collab.client import layout_commands as LC
from collab.client.layout import LayoutRecord, panels_in


@pytest.fixture
def config(tmp_path, monkeypatch):
    path = tmp_path / "machine" / "config.json"
    path.parent.mkdir()
    # The plan's «before»: the team over the scene on the left, the tasks over the conversation.
    path.write_text(json.dumps({"dashboard_layout": {"default": {"split": "rows", "sizes": [50, 50], "children": [
        {"split": "columns", "sizes": [40, 60], "children": [{"panel": "team"}, {"panel": "tasks"}]},
        {"split": "columns", "sizes": [40, 60], "children": [{"panel": "scene"}, {"panel": "conversation"}]}]},
        "pinned": ["needs_you"]}}))
    monkeypatch.setenv("COLLAB_CONFIG", str(path))
    return path


def say(capsys, *words, revision=""):
    code = layout_cli.run(SimpleNamespace(change=list(words), revision=revision, json=True))
    return code, json.loads(capsys.readouterr().out)


def stored(config):
    return LayoutRecord.from_dict(json.loads(config.read_text())["dashboard_layout"])


def test_the_plans_four_sentences(config, capsys):
    before = stored(config)
    # WHAT GOES AWAY FIRST: hidden last, the scene's share was spread over the others, and the chat had 46 % and not 30.
    # «Put the agents on the left, use the right two thirds for tasks, move chat to the bottom and hide the animation.»
    code, said = say(capsys, "hide scene; move team left tasks 33%; move conversation below all 30%")
    assert (code, said["said"]) == (0, "layout saved for every terminal")
    assert stored(config).default.to_dict() == {"split": "rows", "sizes": [70, 30], "children": [
        {"split": "columns", "sizes": [33, 67], "children": [{"panel": "team"}, {"panel": "tasks"}]}, {"panel": "conversation"}]}
    assert stored(config).hidden == ("scene",)
    # «Undo that»: all of it, since it was one sentence.
    assert say(capsys, "undo")[1]["said"] == "layout restored for every terminal" and stored(config) == before
    # «Use this layout in Ghostty only.»
    code, said = say(capsys, "resize team 25% for ghostty only")
    assert code == 0 and said["said"] == "layout saved for Ghostty"
    assert stored(config).default == before.default and stored(config).ghostty is not None
    # «For this session, maximize the conversation» is one open dashboard's, and the command says where it goes.
    code, said = say(capsys, "resize conversation 90% for this session")
    assert code == 1 and "on its `:` line" in said["said"]
    commands = LC.Commands(default=D.DEFAULT)
    assert "this session only – not saved" in commands.run("resize conversation 90% for this session")
    assert stored(config).default == before.default


def test_four_things_in_one_line_are_done_together_or_not_at_all(config, capsys):
    was = config.read_text()
    code, said = say(capsys, "hide scene; move team left nowhere")
    assert code == 1 and "unknown panel" in said["said"] and config.read_text() == was
    code, said = say(capsys, "hide scene; hide goal")
    assert code == 1 and "goal is not placed" in said["said"] and config.read_text() == was
    assert say(capsys, "hide scene for tmux only; hide team")[0] == 1 and config.read_text() == was


def test_a_change_to_a_layout_that_was_changed_since_is_refused(config, capsys):
    _, shown = say(capsys, "show")
    assert LC.Commands(default=D.DEFAULT).run("resize team 45%") == "layout saved for every terminal"      # the person, meanwhile
    theirs = config.read_text()
    code, said = say(capsys, "hide scene", revision=shown["revision"])
    assert code == 1 and "changed since" in said["said"] and config.read_text() == theirs
    assert say(capsys, "hide scene", revision=said["revision"])[0] == 0


def test_an_open_dashboard_is_told_and_does_not_overwrite_what_the_command_saved(config, capsys):
    open_one = LC.Commands(default=D.DEFAULT)
    assert say(capsys, "hide scene")[0] == 0
    assert open_one.run("resize team 45%").startswith("layout NOT applied")
    assert open_one.run("merge") == "layout saved for every terminal" and "scene" in stored(config).hidden


@pytest.fixture
def screen(config, tmp_path, monkeypatch):
    """A dashboard with a layout change of its own behind it, and `paint`, which puts a frame of it on the screen."""
    import curses
    from types import SimpleNamespace

    from collab.client import tui as T
    from test_the_dashboard_answers_the_five_questions import FakeModel
    monkeypatch.setattr(curses, "color_pair", lambda pair: 0)
    viewer = T.Tui(FakeModel(tmp_path), view="dashboard")
    commands = D.commands(viewer.dash)
    paint = lambda: D.draw(viewer, SimpleNamespace(addnstr=lambda *a: None), 40, 120)      # noqa: E731
    paint()
    assert commands.run("resize team 45%") == "layout saved for every terminal"
    return SimpleNamespace(run=commands.run, paint=paint)


def test_a_change_goes_on_top_of_one_from_outside_that_is_on_the_screen(screen, config, capsys):
    """The next `:` line was refused until a `:reload`, of a change that the person had before their eyes."""
    assert say(capsys, "hide scene")[0] == 0
    screen.paint()
    assert screen.run("hide tasks") == "layout saved for every terminal"
    assert {"scene", "tasks"} <= set(stored(config).hidden), "both"
    screen.paint()
    assert screen.run("undo") == "layout restored for every terminal" and "scene" in stored(config).hidden


def test_one_that_is_not_on_the_screen_yet_is_still_refused(screen, config, capsys):
    screen.paint()
    assert say(capsys, "hide scene")[0] == 0
    theirs = config.read_text()
    assert "NOT applied" in screen.run("hide tasks") and config.read_text() == theirs
    screen.paint()
    assert screen.run("hide tasks") == "layout saved for every terminal", "and once it has been drawn it is no question"


def test_behind_a_layout_for_this_session_theirs_is_not_on_the_screen(screen, config, capsys):
    assert "this session only" in screen.run("resize team 60% for this session")
    assert say(capsys, "hide scene")[0] == 0
    screen.paint()
    theirs = config.read_text()
    assert "NOT applied" in screen.run("hide tasks") and config.read_text() == theirs


def test_an_undo_takes_back_what_this_dashboard_did_and_not_what_is_only_on_its_screen(screen, config, capsys):
    """It said «layout restored for every terminal» of the last save of another dashboard, whose person had asked for nothing."""
    assert say(capsys, "hide scene")[0] == 0
    screen.paint()
    theirs = config.read_text()
    assert "NOT applied" in screen.run("undo") and config.read_text() == theirs
    assert screen.run("reload").startswith("layout reloaded") and screen.run("undo") == "layout restored for every terminal", "asked for, it is done"


def test_two_changes_with_no_frame_between_them_are_both_made(screen):
    assert screen.run("hide tasks") == screen.run("hide scene") == "layout saved for every terminal"


def test_a_person_undoes_in_the_dashboard_what_their_agent_saved(config, capsys):
    before = stored(config)
    say(capsys, "hide scene")
    assert LC.Commands(default=D.DEFAULT).run("undo") == "layout restored for every terminal" and stored(config) == before


def test_what_was_changed_by_another_way_is_not_undone_along_with_it(config, capsys):
    say(capsys, "hide scene")
    from collab.runtime_settings import set_value
    set_value("dashboard_layout", {**stored(config).to_dict(), "tmux": {"panel": "team"}})
    now = config.read_text()
    code, said = say(capsys, "undo")
    assert code == 1 and "nothing undone" in said["said"] and config.read_text() == now


def test_a_write_that_fails_is_not_called_saved(config, capsys, monkeypatch):
    def full(value):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(LC.Commands.__init__, "__kwdefaults__", {**LC.Commands.__init__.__kwdefaults__, "write": full})
    code, said = say(capsys, "hide scene")
    assert code == 1 and said["said"].startswith("layout applied, NOT saved: ") and "scene" in panels_in(stored(config).default)


def test_panels_put_at_the_foot_one_after_another_do_not_nest():
    """Each made a level more, and the fourth was refused as too deep."""
    record = D.DEFAULT
    for name in ("a", "b", "c", "d"):
        record = LC.apply_change(record, LC.parse(f"panel add {name}"))
    assert [n for n in panels_in(record.default) if n.startswith("my:")] == ["my:a", "my:b", "my:c", "my:d"]
    assert LC.apply_change(record, LC.parse("panel remove b")).hidden == record.hidden, "taken off is not hidden"
