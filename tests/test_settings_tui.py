"""The settings editor stages edits and uses the production registry to save them."""
from __future__ import annotations

import curses

import pytest

from collab import config
from collab.client.settings_tui import SettingsEditor, edit_lines, run


def editor_for(name):
    editor = SettingsEditor()
    editor.selected = name
    return editor


def test_typing_and_canceling_never_writes_a_setting():
    editor = editor_for("worker_codex_model")
    before = config.setting(editor.selected).read()
    editor.begin()
    editor.handle("\x15")
    for letter in "another-model":
        editor.handle(letter)
    assert config.setting(editor.selected).read() == before
    editor.handle("\x1b")
    assert config.setting(editor.selected).read() == before
    assert not editor.changed


def test_save_uses_the_same_parser_and_preserves_invalid_drafts():
    editor = editor_for("worker_timeout")
    editor.begin()
    editor.draft = "forever"
    assert editor.save() is False
    assert editor.mode == "edit" and editor.draft == "forever"
    assert config.setting("worker_timeout").read() == 60
    editor.draft = "120"
    assert editor.save() is True
    assert config.setting("worker_timeout").read() == 120
    assert editor.changed == {"worker_timeout"}


def test_an_external_change_to_the_same_setting_blocks_a_stale_draft():
    editor = editor_for("worker_timeout")
    editor.begin()
    editor.draft = "120"
    config.setting("worker_timeout").write(90)
    editor.refresh()
    assert "Changed elsewhere" in editor.notice
    assert not editor.save()
    assert config.setting("worker_timeout").read() == 90
    assert editor.draft == "120"


def test_an_unrelated_external_change_survives_saving():
    editor = editor_for("worker_timeout")
    editor.begin()
    editor.draft = "120"
    config.setting("worker_turn_gap").write(9)
    assert editor.save()
    assert config.setting("worker_turn_gap").read() == 9


def test_reset_needs_confirmation_and_returns_to_the_registry_default():
    config.setting("worker_timeout").write(90)
    editor = editor_for("worker_timeout")
    editor.handle("r")
    assert editor.mode == "reset"
    assert config.setting("worker_timeout").read() == 90
    editor.handle("\x1b")
    assert config.setting("worker_timeout").read() == 90
    editor.handle("r")
    editor.handle("\n")
    assert config.setting("worker_timeout").read() == 60


def test_boolean_toggle_is_a_draft_until_saved():
    editor = editor_for("watch_participant_details")
    editor.begin()
    editor.handle(" ")
    assert editor.draft == "true"
    assert config.setting(editor.selected).read() is False
    editor.handle("\n")
    assert config.setting(editor.selected).read() is True


def test_multiline_guidance_and_prices_round_trip_without_shell_execution():
    editor = editor_for("worker_instructions")
    editor.begin()
    for key in [*"Read the task.", "\x0e", *"Ask before sending $(anything)."]:
        editor.handle(key)
    assert editor.save()
    assert config.setting("worker_instructions").read() == "Read the task.\nAsk before sending $(anything)."
    editor = editor_for("stats_prices")
    editor.begin()
    editor.draft = '{"example-model":{"input":1,"output":2}}'
    assert editor.save()
    editor.begin()
    assert '"input": 1' in editor.draft


def test_search_updates_selection_and_can_restore_its_previous_filter():
    editor = SettingsEditor()
    editor.handle("/")
    for letter in "worker_":
        editor.handle(letter)
    assert editor.filtered and all("worker" in item.name or "worker" in item.about for item in editor.filtered)
    editor.handle("\n")
    editor.move(1)
    assert editor.selected == editor.filtered[1].name
    editor.handle("/")
    for letter in "zzz":                                # a search of its own: it opens empty
        editor.handle(letter)
    assert not editor.filtered
    editor.handle("\x1b")
    assert editor.query == "worker_" and editor.filtered


def test_a_search_opens_empty_and_ctrl_u_empties_it():
    """It opened with the former word in it, and only backspaces took that away: «z» after «worker_» looked for «worker_z»."""
    editor = SettingsEditor()
    every = len(editor.filtered)
    editor.handle("/")
    for letter in "worker_":
        editor.handle(letter)
    editor.handle("\n")
    assert 0 < len(editor.filtered) < every
    editor.handle("/")
    assert editor.query == "" and len(editor.filtered) == every
    for letter in "theme":
        editor.handle(letter)
    assert editor.query == "theme" and editor.filtered
    editor.handle("\x15")
    assert editor.query == "" and editor.mode == "search" and len(editor.filtered) == every


class Screen:
    def __init__(self, height=24, width=80):
        self.height, self.width = height, width
        self.writes = []
        self.cursor = None
    def getmaxyx(self):
        return self.height, self.width
    def erase(self):
        self.writes = []
    def addstr(self, y, x, text, *_):
        from collab.columns import width
        assert 0 <= y < self.height
        assert x + width(text) < self.width
        self.writes.append((y, x, text))
    def move(self, y, x):
        self.cursor = y, x
    def refresh(self):
        pass


@pytest.mark.parametrize("width,height", [(28,10), (38,20), (80,24), (120,40)])
def test_all_editor_modes_fit_the_terminal(width, height):
    editor = editor_for("worker_instructions")
    screen = Screen(height, width)
    for mode in ("browse", "search", "choose", "edit", "reset", "help"):
        editor.mode = mode
        editor.draft = "機能追加 " * 12 + "\nsecond line"
        editor.cursor = len(editor.draft)
        editor.draw(screen)
        assert screen.writes
        if mode == "edit":
            assert screen.cursor[0] < height - 2


def test_mouse_selection_edit_save_and_wheel_follow_visible_controls(monkeypatch):
    editor = SettingsEditor()
    screen = Screen()
    editor.draw(screen)
    monkeypatch.setattr(curses, "getmouse", lambda: (0, 4, 4, 0, curses.BUTTON1_CLICKED))
    editor.handle(curses.KEY_MOUSE)
    assert editor.selected == editor.filtered[1].name
    monkeypatch.setattr(curses, "getmouse", lambda: (0, 4, 4, 0, curses.BUTTON5_PRESSED))
    editor.handle(curses.KEY_MOUSE)
    assert editor.selected == editor.filtered[4].name
    editor.selected = "worker_timeout"
    editor.draw(screen)
    _, start, _, _ = next(button for button in editor._buttons if button[-1] == "edit")
    monkeypatch.setattr(curses, "getmouse", lambda: (0, start, 1, 0, curses.BUTTON1_CLICKED))
    editor.handle(curses.KEY_MOUSE)
    assert editor.mode == "edit"
    editor.draft = "75"
    editor.draw(screen)
    _, start, _, _ = next(button for button in editor._buttons if button[-1] == "save")
    monkeypatch.setattr(curses, "getmouse", lambda: (0, start, 1, 0, curses.BUTTON1_CLICKED))
    editor.handle(curses.KEY_MOUSE)
    assert config.setting("worker_timeout").read() == 75


def test_caret_follows_unicode_columns_and_explicit_newlines():
    lines, row, col = edit_lines("ab機能\ncd", 4, 5)
    assert lines == ["ab機", "能", "cd"]
    assert (row, col) == (1, 2)


def test_nonterminal_call_returns_guidance_instead_of_starting_curses(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert run() == 2
    assert "needs a terminal" in capsys.readouterr().err


def test_narrow_editor_retains_every_mouse_action():
    """A small terminal abbreviates labels instead of losing mouse controls."""
    editor = editor_for("watch_participant_details")
    screen = Screen(20, 28)
    editor.draw(screen)
    assert {button[-1] for button in editor._buttons} == {"search", "edit", "reset", "help", "quit"}
    editor.begin()
    editor.draw(screen)
    assert {button[-1] for button in editor._buttons} == {"save", "cancel", "toggle"}


def test_text_edit_offers_external_or_inline_input_and_allows_cancelling():
    """Opening a text setting never launches a process without a choice."""
    editor = editor_for('worker_instructions')
    editor.handle('\n')
    assert editor.mode == 'choose'
    editor.handle('n')
    assert editor.mode == 'edit'
    editor.handle('\x1b')
    editor.action('edit')
    editor.handle('\x1b')
    assert editor.mode == 'browse' and not editor.changed
    editor.action('edit')
    editor.handle('y')
    assert editor.mode == 'external'


def test_external_text_is_still_a_draft_until_save(monkeypatch):
    """Returning from the terminal editor is not permission to save a TUI draft."""
    editor = editor_for('worker_instructions')
    editor.request_edit()
    monkeypatch.setattr('collab.client.settings_tui.edit_text', lambda _: 'new\ntext')
    editor.external_edit()
    assert editor.mode == 'edit' and editor.draft == 'new\ntext'
    assert config.setting(editor.selected).read() == ''
    assert editor.save()
    assert config.setting(editor.selected).read() == 'new\ntext'


def test_external_edit_failure_keeps_the_original_draft(monkeypatch):
    """A failing editor should leave a usable inline editor with the old text."""
    editor = editor_for('worker_instructions')
    editor.begin()
    editor.draft = 'keep me'
    def fail(_):
        raise OSError('no editor')
    monkeypatch.setattr('collab.client.settings_tui.edit_text', fail)
    editor.external_edit()
    assert editor.mode == 'edit' and editor.draft == 'keep me'
    assert 'no editor' in editor.notice


def test_another_terminal_can_change_a_value_while_the_external_editor_is_open(monkeypatch):
    """The external draft uses the same baseline conflict guard as inline edits."""
    editor = editor_for('worker_instructions')
    editor.request_edit()
    def edited(_):
        config.setting(editor.selected).write('another terminal')
        return 'my draft'
    monkeypatch.setattr('collab.client.settings_tui.edit_text', edited)
    editor.external_edit()
    assert not editor.save()
    assert config.setting(editor.selected).read() == 'another terminal'


def test_reset_remains_visible_with_a_narrow_terminal():
    """The default line spells out the action even when toolbar labels shrink."""
    editor = editor_for('worker_timeout')
    screen = Screen(20, 38)
    editor.draw(screen)
    assert any('r: Reset to default:' in line for _, _, line in screen.writes)


def test_a_model_from_an_external_editor_loses_only_its_final_line_ending(monkeypatch):
    """Single-line values and multiline instructions need different newline handling."""
    editor = editor_for('worker_codex_model')
    editor.request_edit()
    monkeypatch.setattr('collab.client.settings_tui.edit_text', lambda _: 'my-model\r\n')
    editor.external_edit()
    assert editor.draft == 'my-model'
    assert editor.save()
    assert config.setting(editor.selected).read() == 'my-model'
