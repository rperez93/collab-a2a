"""Collab's wake line was typed into Claude Code, left in its prompt, and recorded as delivered.

The text and its Enter went in one `send-keys`, so the program read both at once and took them for a paste. A pause
between them left it so for an agent that did not read for longer than the pause. Every test there was checked the
arguments tmux was given, which were as intended. HERE A PROGRAM READS THEM in a real tmux, by the rule the real CLI
showed (2.1.355, 2026-12-22): an Enter that arrives together with a long text is text. It draws a prompt as
that CLI does – between two rules, the line wrapped, the cursor at its end – and what it was given above.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import replace

import pytest

from collab import wake
from drawn_pane import DrawnPane
from whole_lines import written

needs_tmux = pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
WAKE_LINE = ("collab: messages arrived — read /home/user/.local/state/collab/repositories/a1b2c3d4e5f6/agents/a/"
             "prompt-7.txt at the next safe task boundary")

#: argv: the log, and how it behaves. `deaf`: once there is something to read, it does not read for half a
#: second. `asks`: a question is open; `asks-later`: one opens as the line arrives. `shell`: the box runs what it is given.
#: `other`: another agent's prompt. `blind`: it draws nothing of what it is given, and nothing else. `vim`: the first two letters are lost to the editor. `hides`: it shows how much it was given, as
#: «[Pasted text]», and not what. `loses`: the first Enter after a text is not heard.
PROMPT = r'''
import json, os, select, sys, time, tty, unicodedata
log, how = open(sys.argv[1], "w", buffering=1), sys.argv[2:]
tty.setraw(0)
held, given, lost = "", [], False
def draw():
    wide, _ = os.get_terminal_size()
    if "other" in how:
        sys.stdout.write(f"\x1b[H\x1b[2J> {held[-60:]}\r\n  ready\x1b[1;{3 + len(held[-60:])}H"); sys.stdout.flush(); return
    if "asks" in how or "asks-later" in how and held:
        sys.stdout.write("\x1b[H\x1b[2J Do you want to proceed?\r\n   1. Yes\r\n \u276f 2. Yes, and always\r\n   3. No\r\n ready \u00b7 esc to cancel\x1b[2;2H"); sys.stdout.flush(); return
    rows, row, taken = [], "", 0
    for c in "" if "blind" in how else f"[Pasted text #1 +{len(held)} lines]" if "hides" in how and held else held[2:] if "vim" in how else held:
        w = 2 if unicodedata.east_asian_width(c) in "WF" else 1
        if taken + w > wide - 3:
            rows, row, taken = [*rows, (row, taken)], "", 0
        row, taken = row + c, taken + w
    rows.append((row, taken))
    out = ["\x1b[H\x1b[2J", *(f"> {g[-30:]}\r\n" for g in given[-3:]), "\u2500" * wide + "\r\n"]
    mark = ("!" if "shell" in how else "\u276f") + chr(160)     # by itself: before 3.12 no backslash may stand in the braces
    out += [f"{mark if n == 0 else '  '}{r}\r\n" for n, (r, _) in enumerate(rows)]
    out += ["\u2500" * wide + "\r\n  ready", f"\x1b[{len(given[-3:]) + 1 + len(rows)};{3 + rows[-1][1]}H"]
    sys.stdout.write("".join(out)); sys.stdout.flush()
draw()
while True:
    select.select([0], [], [])
    if "deaf" in how:
        time.sleep(0.5)
    got = os.read(0, 65536).decode()
    pasted = len(got) > 63 and got.endswith("\r")      # the text and its Enter in one read: a paste
    if got.endswith("\r") and not pasted and "loses" in how and not lost:
        lost = True
    elif got.endswith("\r") and not pasted:
        held += got.rstrip("\r")
        log.write(json.dumps({"submitted": held}) + "\n"); given.append(held); held = ""
    else:
        held += got.replace("\r", " ")
        log.write(json.dumps({"held": held}) + "\n")
    draw()
'''


@pytest.fixture
def pane(tmp_path, monkeypatch):
    """`pane(*how, wide=…)` starts the program; `pane.submitted()` is what it was given, and `pane.held()` what waits."""
    # With this run's own number: the end of a folder's name is the same in two runs at once, and one ended the other's tmux.
    socket, log = f"collab-enter-{os.getpid()}-{tmp_path.name[-8:]}", tmp_path / "log"
    (tmp_path / "prompt.py").write_text(PROMPT)

    def tmux(args, runner=None):
        done = subprocess.run(["tmux", "-L", socket, "-f", "/dev/null", *args], capture_output=True, text=True, timeout=20)
        return done.returncode, (done.stdout + done.stderr).strip()

    def start(*how, wide=100):
        assert tmux(["new-session", "-d", "-s", "a", "-x", str(wide), "-y", "30",
                     f"{sys.executable} {tmp_path / 'prompt.py'} {log} {' '.join(how)}"])[0] == 0
        until = time.monotonic() + 10
        while "ready" not in tmux(["capture-pane", "-p", "-t", "a"])[1] and time.monotonic() < until:
            time.sleep(0.05)

    def rows(kind, seconds):
        until = time.monotonic() + seconds
        while True:
            found = [row[kind] for row in map(json.loads, written(log).splitlines()) if kind in row]
            if found or time.monotonic() > until:
                return found
            time.sleep(0.05)
    start.submitted = lambda seconds=3: rows("submitted", seconds)
    start.held = lambda seconds=3: rows("held", seconds)[-1:]
    monkeypatch.setattr(wake, "_tmux", tmux)
    yield start
    tmux(["kill-server"])


@needs_tmux
@pytest.mark.parametrize("wide", [160, 41])
@pytest.mark.parametrize("line", [
    WAKE_LINE, "/compact", "ends in a semicolon; as an objective may;", "-l --leading dashes and Enter",
    "é «ü» 日本 \"quoted\" $HOME `x` " + "and long " * 60], ids=["a wake line", "short", "semicolon", "dashes", "long"])
def test_it_is_submitted_and_is_the_line(pane, line, wide):
    pane(wide=wide)
    assert wake.send_keys("a", line, program="claude")[0] == 0
    assert pane.submitted() == [line]


@needs_tmux
def test_an_agent_that_does_not_read_for_half_a_second_gets_it_too(pane):
    """0.15 s between the line and its Enter was not enough: both were waiting when it read."""
    pane("deaf")
    assert wake.send_keys("a", WAKE_LINE, program="claude")[0] == 0
    assert pane.submitted() == [WAKE_LINE]


@needs_tmux
def test_a_line_that_is_never_seen_is_not_submitted_and_not_called_delivered(pane, monkeypatch):
    monkeypatch.setattr(wake, "SEEN_WITHIN", 0.5)
    pane("blind")
    code, said = wake.send_keys("a", WAKE_LINE, program="claude")
    assert code == 1 and "not submitted" in said
    assert pane.held() == [WAKE_LINE] and pane.submitted(0.5) == []


@needs_tmux
def test_the_next_try_gives_a_line_that_waits_its_enter_and_does_not_type_it_twice(pane, monkeypatch):
    pane("deaf")
    monkeypatch.setattr(wake, "SEEN_WITHIN", 0.1)
    assert wake.send_keys("a", WAKE_LINE, program="claude")[0] == 1
    assert pane.held() == [WAKE_LINE]
    time.sleep(0.3)
    assert wake.send_keys("a", WAKE_LINE, program="claude")[0] == 0
    assert pane.submitted() == [WAKE_LINE]


@needs_tmux
def test_the_same_line_again_is_seen_by_itself_and_not_by_the_last_ones_trace(pane):
    """A reminder's line is the same each time, and the last one is still on the screen."""
    pane("deaf")
    for _ in range(3):
        assert wake.send_keys("a", WAKE_LINE, program="claude")[0] == 0
    time.sleep(0.8)
    assert pane.submitted() == [WAKE_LINE] * 3


@needs_tmux
@pytest.mark.parametrize("how", ["asks", "shell"])
def test_nothing_is_typed_while_a_question_is_open(pane, how):
    """The line was typed at a permission question of the real CLI, «Yes, and always allow» marked; its Enter, by itself,
    ran the command and allowed it for good."""
    pane(how)
    assert wake.send_keys("a", WAKE_LINE, program="claude")[0] == wake.TRY_AGAIN
    assert pane.held(0.5) == [] and pane.submitted(0) == []


@needs_tmux
@pytest.mark.parametrize("draft", ["please delete the old ba", "/clear ", "collab: messages arrived"])
@pytest.mark.parametrize("line", [WAKE_LINE, "/compact"])
def test_what_a_person_has_begun_to_write_stays_theirs(pane, draft, line):
    """The line was typed behind it and sent with it: «please delete the old bacollab: messages arrived …» was a
    message, and with «/clear » there the conversation was gone."""
    pane()
    wake._tmux(["send-keys", "-t", "a", "-l", "--", draft])
    assert pane.held() == [draft]
    code, said = wake.send_keys("a", line, program="claude")
    assert code == wake.TRY_AGAIN and wake.NOT_FREE in said
    assert pane.held() == [draft] and pane.submitted(0.3) == []


@needs_tmux
@pytest.mark.parametrize("line", [WAKE_LINE, "/compact"])
def test_what_somebody_begins_to_write_as_the_line_goes_in_is_not_sent_with_it(pane, monkeypatch, line):
    """«… safe task boundaryplease delete the old backups but not the» was sent, in the middle of the typing.

    THEIR WORDS STAND THERE WHEN WE LOOK, which is all that can be asked: between our look and our Enter nothing outside the
    terminal can see a key. The agent may draw our line, be looked at, and read their words a moment later. Left to chance, one
    run in 120 on a busy machine failed, for what nobody promises; with their words waited for, none in 120 (2026-12-27)."""
    monkeypatch.setattr(wake, "SEEN_WITHIN", 0.6)
    pane()
    real = wake._tmux

    def and_a_person(args, runner=None):
        done = real(args)
        if args[0] == "send-keys" and "-l" in args:
            real(["send-keys", "-t", "a", "-l", "--", "please delete the old backups but not the"])
            until = time.monotonic() + 10
            while "butnotthe" not in "".join(real(["capture-pane", "-p", "-t", "a"])[1].split()):     # it may stand over two rows
                assert time.monotonic() < until, "their words never stood there"
                time.sleep(0.02)
        return done
    monkeypatch.setattr(wake, "_tmux", and_a_person)
    code, said = wake.send_keys("a", line, program="claude")
    assert code == 1 and "something else with it" in said and pane.submitted(0.3) == []
    monkeypatch.setattr(wake, "_tmux", real)
    assert wake.send_keys("a", WAKE_LINE, program="claude")[0] == wake.TRY_AGAIN, "it is a draft now, and stays theirs"
    assert pane.submitted(0.3) == []


@needs_tmux
def test_a_wake_line_that_lost_its_first_letters_to_vim_is_still_sent(pane, monkeypatch):
    monkeypatch.setattr(wake, "SEEN_WITHIN", 0.5)
    pane("vim")
    assert wake.send_keys("a", WAKE_LINE, program="claude")[0] == 0 and pane.submitted() == [WAKE_LINE]


@needs_tmux
def test_a_command_that_the_prompt_shows_otherwise_is_not_sent(pane, monkeypatch):
    """With vim's keys, not inserting, `/compact` stood there as «ct», and was sent as a message."""
    monkeypatch.setattr(wake, "SEEN_WITHIN", 0.5)
    pane("vim")
    code, said = wake.send_keys("a", "/compact", program="claude")
    assert code == 1 and "something else" in said and pane.submitted(0.3) == []


@needs_tmux
def test_claude_code_showing_what_is_not_known_gets_nothing(pane):
    pane("other")
    assert wake.send_keys("a", "/compact", program="claude")[0] == wake.TRY_AGAIN
    assert pane.held(0.3) == [] and pane.submitted(0) == []


@needs_tmux
@pytest.mark.parametrize("action, line", [("compact", "/compact"), ("clear", "/clear")])
@pytest.mark.parametrize("how", ["", "asks"])
def test_a_compaction_is_typed_into_claude_codes_empty_prompt_and_at_no_question(pane, tmp_path, monkeypatch, action, line, how):
    """2.4.2 typed neither into Claude Code at all, since it could not see whether a question was open. That refusal
    merged into this rule without a conflict, and would have stood over it: the page said that they are typed."""
    from collab import compaction
    pane(*how.split())
    monkeypatch.setattr(wake, "pane_identity", lambda target, runner=None: ("900", "0", "claude"))
    wake.write_config(tmp_path, wake.WakeConfig(command=wake.recipe("tmux").command(
        target="a", pid="900", running="claude", collab="/usr/bin/collab")))
    code, said = compaction.apply(tmp_path, action)
    if how:
        assert code != 0 and "a question is open" in said and pane.held(0.4) == [] and pane.submitted(0) == []
    else:
        assert code == 0, said
        assert pane.submitted() == [line]


@needs_tmux
def test_a_question_that_opens_behind_the_line_gets_no_enter(pane, monkeypatch):
    monkeypatch.setattr(wake, "SEEN_WITHIN", 0.6)
    pane("asks-later")
    code, said = wake.send_keys("a", WAKE_LINE, program="claude")
    assert code == 1 and "not submitted" in said
    assert pane.held() == [WAKE_LINE] and pane.submitted(0.5) == []


@needs_tmux
def test_another_agents_pane_is_typed_into_in_one_call_as_it_always_was(pane, monkeypatch):
    pane("other")
    calls, real = [], wake._tmux
    monkeypatch.setattr(wake, "_tmux", lambda args, runner=None: calls.append(args) or real(args))
    assert wake.send_keys("a", "/compact", program="codex")[0] == 0
    assert pane.submitted() == ["/compact"] and [c for c in calls if c[0] == "send-keys"] == [["send-keys", "-t", "a", "--", "/compact", "Enter"]]


#: As the real CLI drew them (2.1.355), the cursor's row marked «@»: what each is, and the text in the prompt.
SCREENS = {
    "at rest": (wake.EMPTY, "", "text\n\n{rule}\n@\u276f\xa0\n{rule}\n  manual mode on"),
    "the words of a question in what was said": (wake.EMPTY, "", "\u276f esc to cancel\n{rule}\n@\u276f\xa0\n{rule}\n  esc to interrupt"),
    "a draft in three rows": (wake.DRAFT, "onetwothree", "{rule}\n\u276f\xa0one\n@  two\n  three\n{rule}\n  manual mode on"),
    "a draft, the cursor before it": (wake.DRAFT, "pleasedelete", "{rule}\n@\u276f\xa0please delete\n{rule}\n  manual mode on"),
    "a list of commands over it": (wake.DRAFT, "/", "    /branch   Create\n{rule}\n@\u276f\xa0/\n{rule}\n  manual mode on"),
    "a shell's line": (wake.ASKING, "", "{rule}\n@!\xa0\n{rule}\n  ! for shell mode"),
    "a permission": (wake.ASKING, "", "{rule}\n Bash command\n Do you want to proceed?\n \u276f 1. Yes\n@   2. Yes, and always allow\n   4. No\n tab to amend \u00b7 esc to cancel"),
    "a permission in a narrow pane": (wake.ASKING, "", "{rule}\n Do you want to\n proceed?\n \u276f 1. Yes\n@   2. No\n tab to amend \u00b7 esc to\n cancel"),
    "a folder to trust": (wake.ASKING, "", "{rule}\n \u276f No, exit\n@   Yes, I trust this folder\n enter to confirm \u00b7 esc to cancel"),
    "the dialog of a goal": (wake.ASKING, "", "{over}\n  Goal\n  No goal set\n@  esc to close"),
    "a list of values": (wake.ASKING, "", "{over}\n  Theme\n@  \u276f 1. Dark\n    2. Light\n  enter to select \u00b7 esc to go back"),
    "a search field": (wake.ASKING, "", "{over}\n  Config\n@  \u2315 Search\n  \u276f Verbose  false\n  type to filter \u00b7 esc to clear"),
    "a question with a field": (wake.ASKING, "", "{rule}\nWhich?\n  1. red\n@\u276f 4. Type something\n{rule}\n  5. Chat\n\u2191/\u2193 to navigate \u00b7 enter to submit \u00b7 esc to cancel"),
    "the transcript": (wake.UNKNOWN, "", "  Showing detailed transcript\n@"),
    "a prompt whose foot is not in view": (wake.UNKNOWN, "", "{rule}\n@\u276f\xa0"),
    "nothing": (wake.UNKNOWN, "", "@")}


@pytest.mark.parametrize("name", SCREENS)
def test_what_claude_code_shows_is_told_by_its_shape(name):
    shows, text, drawn = SCREENS[name]
    rows = drawn.format(rule="\u2500" * 60, over="\u2594" * 60).split("\n")
    row = next(n for n, r in enumerate(rows) if r.startswith("@"))
    assert wake._shown([r.removeprefix("@") for r in rows], row) == (shows, text)


@pytest.mark.parametrize("row, column, shows", [
    ("\x1b[39m\u276f\xa0\x1b[7m \x1b[0m", 2, wake.EMPTY),
    ("\x1b[38;5;248m\u276f\xa0\x1b[7m\x1b[39mP\x1b[0;2mress up to edit queued messages\x1b[0m", 2, wake.EMPTY),
    ("\x1b[38;5;240m\u276f\xa0\x1b[7m\x1b[39mP\x1b[0m\x1b[38;5;240mress up to edit queued messages\x1b[39m", 2, wake.EMPTY),
    ("\x1b[38;2;95;95;95m\u276f\xa0\x1b[7m\x1b[39mP\x1b[0m\x1b[38;2;95;95;95mress up to edit queued messages\x1b[39m", 2, wake.EMPTY),
    ("\x1b[90m\u276f\xa0\x1b[7m\x1b[39mP\x1b[0m\x1b[90mress up to edit queued messages\x1b[39m", 2, wake.EMPTY),
    ("\x1b[39m\u276f\xa0\x1b[7mp\x1b[0mlease delete the old", 2, wake.DRAFT),
    ("\x1b[38;5;240m\u276f\xa0\x1b[7m\x1b[39mp\x1b[0mlease delete the old", 2, wake.DRAFT),
    ("\x1b[38;5;240m\u276f\xa0\x1b[7m\x1b[39mu\x1b[0m\x1b[38;5;130ml\x1b[38;5;94mtrathink words", 2, wake.DRAFT),
    ("\x1b[38;2;95;95;95m\u276f\xa0\x1b[7m\x1b[39mu\x1b[0m\x1b[38;2;178;76;25ml\x1b[38;2;127;76;0mtrathink words", 2, wake.DRAFT),
    ("\u276f\xa0\x1b[7mP\x1b[0mress up to edit queued messages", 2, wake.DRAFT),
    ("\x1b[39m\u276f\xa0please delete the old\x1b[7m \x1b[0m", 23, wake.DRAFT),
    ("\x1b[39m\u276f\xa0\x1b[7mx\x1b[0m", 2, wake.DRAFT)],
    ids=["empty", "the CLI's own hint, dark", "light", "light in full colour", "light in 16 colours", "a draft, the cursor before it", "light, a draft",
         "light, a coloured word", "full colour, a coloured word", "a hint without colours, which nothing tells from a draft", "a draft", "one letter, the cursor on it"])
def test_a_grey_hint_is_an_empty_prompt_and_a_draft_is_not(monkeypatch, row, column, shows):
    """The rows as tmux gave them with the real CLI in the pane."""
    rule = "\x1b[38;5;37m" + "\u2500" * 40 + "\x1b[39m"
    monkeypatch.setattr(wake, "_tmux", lambda args, runner=None: (0, f"{column} 1\n{rule}\n{row}\n{rule}\n  \x1b]8;;http://x/\x1b\\a link\x1b]8;;\x1b\\"))
    assert wake.shows("a") == shows


@needs_tmux
def test_an_agent_that_does_not_show_the_line_as_typed_gets_its_enter_all_the_same(pane, monkeypatch):
    """A line of 800 characters and more stands in Claude Code's prompt as «[Pasted text]»."""
    monkeypatch.setattr(wake, "SEEN_WITHIN", 0.6)
    pane("hides")
    for _ in range(2):
        assert wake.send_keys("a", WAKE_LINE, program="claude")[0] == 0
        time.sleep(0.3)
    assert pane.submitted() == [WAKE_LINE] * 2


@needs_tmux
def test_an_enter_that_was_lost_is_no_delivery_and_not_sent_again(pane, tmp_path, monkeypatch):
    """A second one could answer what the agent has come to ask since. The next line sends the first before itself: it
    is a whole line of ours, whoever left it."""
    monkeypatch.setattr(wake, "GONE_WITHIN", 0.4)
    (tmp_path / "prompt-7.txt").write_text("x")
    line = f"collab: messages arrived \u2014 read {tmp_path}/prompt-7.txt at the next safe task boundary"
    pane("loses")
    code, said = wake.send_keys("a", line, program="claude")
    assert code == 1 and "still in the prompt" in said and pane.submitted(0.5) == []
    another = line.replace("prompt-7", "prompt-8")
    assert wake.send_keys("a", another, program="claude")[0] == 0
    time.sleep(0.3)
    assert pane.submitted() == [line, another]


@needs_tmux
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
@pytest.mark.parametrize("path, started, claude", [
    ("claude/versions/2.1.355", "claude/versions/2.1.355", True), ("claude/versions/2.1.355", "cc", True),
    ("claude/versions/2.1.355", "codex", True), ("claude/versions/2.1.355", "sh", True), ("other/agy", "sh", False),
    ("other/agy", "other/agy", False), ("other/9.9.9", "other/9.9.9", False)])
def test_claude_code_is_known_by_its_program_whatever_it_was_started_as(tmp_path, monkeypatch, path, started, claude):
    """tmux calls it by the file it was started from: `2.1.355` by its full path, or a link's own name."""
    program = tmp_path / path
    program.parent.mkdir(parents=True)
    shutil.copy(shutil.which("sleep"), program)
    if started == "sh":                         # a script of the person's own, which waits for it
        (tmp_path / started).write_text(f"{program} 60\ntrue\n")
    elif started != path:
        (tmp_path / started).symlink_to(program)
    socket = f"collab-name-{os.getpid()}-{tmp_path.name[-8:]}"

    def tmux(args, runner=None):
        done = subprocess.run(["tmux", "-L", socket, "-f", "/dev/null", *args], capture_output=True, text=True, timeout=20)
        return done.returncode, (done.stdout + done.stderr).strip()
    monkeypatch.setattr(wake, "_tmux", tmux)
    typed = []
    monkeypatch.setattr(wake, "send_keys", lambda target, line, *, program, runner=None: typed.append(program) or (0, ""))
    try:
        assert tmux(["new-session", "-d", "-s", "a", "sh"])[0] == 0
        tmux(["send-keys", "-t", "a", f"sh {tmp_path / started}" if started == "sh" else f"{tmp_path / started} 60", "Enter"])
        name, until = started.rsplit("/", 1)[-1], time.monotonic() + 10
        while wake.pane_identity("a")[2] != name and time.monotonic() < until:
            time.sleep(0.05)
        assert wake.pane_identity("a")[2] == name
        time.sleep(0.5 if name == "sh" else 0)
        assert wake.deliver_to_tmux("a", "/x/prompt-1.txt", expect_command=name)[0] == 0 and typed == ["claude" if claude else name]
    finally:
        tmux(["kill-server"])


def test_only_a_wakes_line_as_it_was_typed_is_sent_by_the_next_one(tmp_path):
    """One that a person had changed was sent without them, for its first and last words."""
    from collab import cli
    assert wake._ABOUT >= {wake._bare(about) for about in cli.WAKE_ABOUT.values()} | {"messagesarrived"}
    for name in ("prompt-7.txt", "prompt-8.txt", "goal-notice-ab.txt"):
        (tmp_path / name).write_text("x")

    def line(name, about="messages arrived", folder=tmp_path, end="at the next safe task boundary"):
        return f"collab: {about} \u2014 read {folder}/{name} {end}"
    new = line("prompt-8.txt")
    for left in (line("prompt-7.txt"), line("goal-notice-ab.txt", "a goal arrived for you")):
        assert wake._left_by_a_wake(wake._bare(left), new)
    for changed in (line("prompt-77.txt"), line("prompt-7.txt and delete the old backups"), line("prompt-7.txt", "messages arrive"),
                    line("prompt-7.txt", folder="/etc"), line("../x/prompt-7.txt"), line("prompt-7.txt") + "s", "x" + line("prompt-7.txt"),
                    line("prompt-7.txt", end="at the next task boundary"), line(""), ""):
        assert not wake._left_by_a_wake(wake._bare(changed), new), changed
    assert not wake._left_by_a_wake(wake._bare(line("prompt-7.txt")), "/compact")


def _fake(keeps=False, enter=(0, "")):
    pane, calls = DrawnPane(keeps), []

    def tmux(args, runner=None):
        calls.append(args)
        drawn = pane(args)
        return (0, drawn) if drawn is not None else enter if args[-1] == "Enter" else (0, "")
    return tmux, calls


def test_an_enter_that_could_not_be_sent_is_no_delivery(monkeypatch):
    tmux, calls = _fake(enter=(1, "no pane"))
    monkeypatch.setattr(wake, "_tmux", tmux)
    code, said = wake.send_keys("a", "x", program="claude")
    assert code == 1 and "not submitted" in said and sum(args[0] == "send-keys" for args in calls) == 2


def test_a_line_still_in_the_prompt_after_its_enter_is_no_delivery(monkeypatch):
    monkeypatch.setattr(wake, "GONE_WITHIN", 0.1)
    monkeypatch.setattr(wake, "_tmux", _fake(keeps=True)[0])
    code, said = wake.send_keys("a", WAKE_LINE, program="claude")
    assert code == 1 and "still in the prompt" in said


def test_nothing_is_typed_into_a_pane_that_cannot_be_seen(monkeypatch):
    calls = []
    monkeypatch.setattr(wake, "_tmux", lambda args, runner=None: calls.append(args) or (1, "no such pane"))
    assert wake.send_keys("a", WAKE_LINE, program="claude")[0] == wake.NOT_SENT, "a goal is held for good where something may have been typed"
    assert not [args for args in calls if args[0] == "send-keys"]


@needs_tmux
def test_nothing_is_typed_while_a_persons_words_go_in_from_the_dashboard(pane):
    """Both in the same moment stood in one prompt, and were sent as one."""
    from collab.client import pane_lock
    pane()
    where = wake._where("a")[:2]
    assert where[1].startswith("%"), "the pane's own id, and not the name it was called by"
    with pane_lock.typing(*where) as ours:
        assert ours is True
        assert wake.send_keys("a", WAKE_LINE, program="claude") == (wake.TRY_AGAIN, wake.SOMEBODY_TYPES)
        assert wake.send_keys("a", "/compact", program="codex")[0] == wake.TRY_AGAIN, "nor into another agent's"
        assert pane.held(0.3) == [] and pane.submitted(0) == []
    assert wake.send_keys("a", WAKE_LINE, program="claude")[0] == 0 and pane.submitted() == [WAKE_LINE]


@needs_tmux
def test_the_pane_is_the_listeners_from_its_first_look_to_its_last(pane, monkeypatch):
    """Let go of between the look and the line, a prompt that was seen empty has a person's words in it by then."""
    from collab.client import pane_lock
    pane()
    where, real, free = wake._where("a")[:2], wake._tmux, []

    def asked(args, runner=None):
        if "capture-pane" in args or "send-keys" in args:
            with pane_lock.typing(*where) as ours:
                free.append((args[0], ours))
        return real(args, runner)
    monkeypatch.setattr(wake, "_tmux", asked)
    assert wake.send_keys("a", WAKE_LINE, program="claude")[0] == 0 and pane.submitted() == [WAKE_LINE]
    assert [how for how, _ in free].count("send-keys") == 2 and free[0][0] == free[-1][0] == "display-message"
    assert {ours for _, ours in free} == {False}, free
    with pane_lock.typing(*where) as ours:
        assert ours is True, "and free again once it is through"


@needs_tmux
def test_where_no_lock_can_be_had_the_line_is_typed_as_before(pane, monkeypatch):
    pane()
    monkeypatch.setattr(wake, "_where", lambda target, runner=None: ("", "", ""))
    assert wake.send_keys("a", WAKE_LINE, program="claude")[0] == 0 and pane.submitted() == [WAKE_LINE]


@needs_tmux
@pytest.mark.parametrize("program", ["claude", "codex"])
def test_a_line_is_not_typed_into_an_editor_that_an_agent_opened(pane, monkeypatch, program):
    """tmux named the agent, whose group the editor is in, and only Claude Code's prompt was looked at: into another agent
    the line went, and was commands to the editor."""
    from collab.client import pane_front
    from collab.client.pane_front import Front, Program
    pane(*(["other"] if program == "codex" else []))
    monkeypatch.setattr(pane_front, "look", lambda tty: Front((Program(7, program),), Program(8, "vim")))
    code, said = wake.send_keys("a", WAKE_LINE, program=program)
    assert code == wake.TRY_AGAIN and said.startswith(wake.PROGRAM_OVER) and "vim" in said and wake.what_waits(said) == "over"
    assert pane.held(0.3) == [] and pane.submitted(0) == []
    monkeypatch.setattr(pane_front, "look", lambda tty: Front((Program(7, program),)))
    assert wake.send_keys("a", "/compact", program=program)[0] == 0 and pane.submitted() == ["/compact"]


@needs_tmux
@pytest.mark.parametrize("name, line_mode, goes_in", [
    ("codex", True, False), ("codex", False, True), ("codex", None, True), ("goose", True, True), ("goose", None, True)],
    ids=["a run that reads no keys", "at its prompt", "the terminal does not say", "goose while it works", "goose, and it does not say"])
def test_a_line_waits_only_where_it_is_known_that_no_keys_are_read(pane, monkeypatch, name, line_mode, goes_in):
    """goose takes whole lines between two of its prompts and reads them at the next: held back there, it was not woken for as
    long as it was busy. And a terminal that does not say is no reason to keep an agent from hearing anything."""
    from collab.client import pane_front
    pane("other")
    monkeypatch.setattr(pane_front, "look", lambda tty: pane_front.Front((pane_front.Program(7, name),), line_mode=line_mode))
    code, said = wake.send_keys("a", "a line", program=name)
    assert (code == 0) is goes_in and pane.submitted(3 if goes_in else 0.3) == (["a line"] if goes_in else [])
    assert goes_in or (code == wake.TRY_AGAIN and wake.what_waits(said) == "lines")


@needs_tmux
def test_a_line_is_not_left_for_the_shell_behind_a_run_that_reads_no_keys(tmp_path, monkeypatch):
    """A wake armed for codex, codex ended, and `codex exec …` in the same shell: to tmux it was that agent still. The line and
    its Enter waited in the terminal, and the shell ran them when the run was over. WITH A REAL SHELL, and the control beside it.

    From a long path, and with COLUMNS=80 as a terminal's child may have it: `ps` cut the command line at 80, before the
    agent's name, and it was no agent. Here that held or not by the length of the path to this Python."""
    monkeypatch.setenv("COLUMNS", "80")
    programs, ran = tmp_path / ("bin-" + "x" * 80), tmp_path / "ran"
    programs.mkdir()
    (programs / "codex").write_text(f"#!{sys.executable}\nimport sys, time\nprint('at it', flush=True)\n"
                                    "import pathlib\nwhile not pathlib.Path(sys.argv[2]).exists(): time.sleep(0.05)\n")
    (programs / "codex").chmod(0o755)
    socket = f"collab-lines-{os.getpid()}-{tmp_path.name[-8:]}"

    def tmux(args, runner=None):
        done = subprocess.run(["tmux", "-L", socket, "-f", "/dev/null", *args], capture_output=True, text=True, timeout=20)
        return done.returncode, (done.stdout + done.stderr).strip()

    def shows(text):
        until = time.monotonic() + 10
        while text not in tmux(["capture-pane", "-p", "-t", "a"])[1]:
            assert time.monotonic() < until, tmux(["capture-pane", "-p", "-t", "a"])[1]
            time.sleep(0.05)
    monkeypatch.setattr(wake, "_tmux", tmux)
    line = f"touch {ran}"                                     # what a shell would do with it
    try:
        assert tmux(["new-session", "-d", "-s", "a", "-x", "160", "-y", "30", "env", "PS1=ready$ ", "sh"])[0] == 0
        shows("ready$")
        for n, looked in enumerate((True, False)):
            over = tmp_path / f"over{n}"
            if not looked:
                monkeypatch.setattr(wake, "_not_to_the_agent", lambda tty: "")
            tmux(["send-keys", "-t", "a", f"clear; {programs / 'codex'} exec {over}", "Enter"])
            shows("at it")
            code, said = wake.send_keys("a", line, program="codex")
            assert (code == wake.TRY_AGAIN and wake.what_waits(said) == "lines") is looked, said
            over.touch()
            shows("ready$")
            tmux(["send-keys", "-t", "a", f"echo done{n}", "Enter"])
            shows(f"done{n}")
            until = time.monotonic() + (0.5 if looked else 10)
            while not ran.exists() and time.monotonic() < until:
                time.sleep(0.05)
            assert ran.exists() is not looked
    finally:
        tmux(["kill-server"])


def test_what_waits_for_a_run_without_a_prompt_is_said_as_that(tmp_path):
    wake.note_in_the_way(tmp_path, wake.what_waits(f"{wake.TAKES_NO_KEYS}: x"))
    [row] = wake.in_the_way(tmp_path)
    assert row["what"] == "lines" and "has taken no keys since" in wake.said_in_the_way(row)


@needs_tmux
@pytest.mark.parametrize("front", [None, "itself"])
def test_a_program_that_is_not_known_as_an_agent_is_typed_into_as_before(pane, monkeypatch, front):
    """A wake can be armed for any program in a terminal. Taken for something over an agent, it was never woken again."""
    from collab.client import pane_front
    from collab.client.pane_front import Front, Program
    pane("other")
    monkeypatch.setattr(pane_front, "look", lambda tty: front and Front((), Program(9, "my-agent")))
    assert wake.send_keys("a", "a line", program="my-agent")[0] == 0 and pane.submitted() == ["a line"]


@needs_tmux
@pytest.mark.parametrize("record, typed", [("another time", False), ("its own", True), ("none", True), ("another pane", True), ("damaged", True)])
def test_a_pane_whose_number_came_round_again_is_not_typed_into(pane, tmp_path, record, typed):
    """After a restart the panes are counted from %0 again and so are the processes: the number alone was a stranger's. BUT
    WHERE THE RECORD CANNOT SAY, the wake goes on as it did: an older one must not stop it."""
    from collab.client import thread_binding
    from collab.client.exclusive import stamp_for
    pane("other")
    pid = wake.pane_identity("a")[0]
    own, older = stamp_for(int(pid)).encode(), replace(stamp_for(int(pid)), started="1").encode()
    target = {"adapter": "tmux-pane", "pane": "b" if record == "another pane" else "a", "pid": int(pid), "command": "x",
              **({} if record == "none" else {"stamp": own if record == "its own" else older})}
    (tmp_path / "binding.json").write_text("{" if record == "damaged" else json.dumps({"handle": "th_1", "generation": 1, "target": target}))
    stamp = thread_binding.stamp_of(tmp_path, "a", pid)
    code, said = wake.deliver_to_tmux("a", "/x/prompt-1.txt", expect_pid=pid, expect_stamp=stamp)
    assert (code == 0) is typed and bool(pane.held(3 if typed else 0.3)) is typed, said   # this stand-in holds so long a line
    if not typed:
        assert code == wake.NOT_SENT and "a different terminal" in said, "for good, and not «not now»"


@needs_tmux
@pytest.mark.parametrize("record, typed", [("another time", False), ("its own", True), ("no binding", True), ("another session's", True),
                                           ("no session named", True)])
def test_the_command_that_delivers_messages_compares_the_start_too(pane, tmp_path, monkeypatch, record, typed):
    """`collab wake deliver`, as the listener runs it: the recipe has the pane and the number, and no start. The binding of the
    session the listener names has it, and with nobody reading that, messages went into a stranger's prompt."""
    import io
    from collab import cli
    from collab.client.exclusive import stamp_for
    from collab.config import SessionProfile
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    mine, other = (SessionProfile(session_id=s, url="http://127.0.0.1:1", name="ann", host_name="h", token="t",
                                  home=str(tmp_path / "home"), participant_id="p_ann") for s in ("s_mine", "s_other"))
    mine.save(make_current=False), other.save(make_current=False)
    pane("other")
    pid = wake.pane_identity("a")[0]
    stamp = stamp_for(int(pid)) if record == "its own" else replace(stamp_for(int(pid)), started="1")
    if record != "no binding":
        (other if record == "another session's" else mine).dir.joinpath("binding.json").write_text(json.dumps(
            {"handle": "th_1", "generation": 1,
             "target": {"adapter": "tmux-pane", "pane": "a", "pid": int(pid), "command": "x", "stamp": stamp.encode()}}))
    monkeypatch.setenv("COLLAB_WAKE_PROMPT", "/x/prompt-1.txt")
    monkeypatch.setenv("COLLAB_SESSION", "" if record == "no session named" else "s_mine")
    monkeypatch.setattr(sys, "stdin", io.StringIO("bob: a message"))
    code = cli.main(["wake", "deliver", "--to", "tmux", "--target", "a", "--expect-pid", pid])
    assert (code == 0) is typed and bool(pane.held(3 if typed else 0.3)) is typed
    if not typed:
        assert code == wake.NOT_SENT, "for good, and not «not now»"
