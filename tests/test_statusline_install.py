"""The installer must never damage a status line it did not create.

The last test here runs against a verbatim copy of a real machine's script,
which already hosts three other tools' segments.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from collab.statusline import install as sli

REAL_FIXTURE = Path(__file__).with_name("fixtures_statusline_real.sh")


@pytest.fixture()
def claude_home(tmp_path, monkeypatch):
    home = tmp_path / "claude"
    home.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    return home


def _settings(home: Path) -> dict:
    return json.loads((home / "settings.json").read_text())


def test_creates_script_when_nothing_configured(claude_home):
    result = sli.install_claude_code(executable="/opt/collab")
    assert result.action == "created"
    script = Path(_settings(claude_home)["statusLine"]["command"])
    body = script.read_text()
    assert body.startswith("#!/usr/bin/env bash")
    assert "input=$(cat)" in body
    assert sli.BEGIN in body and sli.END in body
    assert os.access(script, os.X_OK)
    assert _settings(claude_home)["statusLine"]["refreshInterval"] == 2


def test_appends_to_existing_script_at_the_top(claude_home):
    script = claude_home / "statusline-command.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        "input=$(cat)\n"
        "# >>> OTHER-TOOL\n"
        'printf "other"\n'
        "# <<< OTHER-TOOL\n"
    )
    script.chmod(0o755)
    (claude_home / "settings.json").write_text(
        json.dumps({"statusLine": {"type": "command", "command": str(script)}})
    )

    result = sli.install_claude_code(executable="/opt/collab")
    assert result.action == "appended"
    body = script.read_text()
    # The other tool survives, and we come first.
    assert "# >>> OTHER-TOOL" in body and 'printf "other"' in body
    assert body.index(sli.BEGIN) < body.index("# >>> OTHER-TOOL")
    # And crucially, after the single stdin capture.
    assert body.index("input=$(cat)") < body.index(sli.BEGIN)
    assert result.backups and result.backups[0].exists()


def test_moves_an_inline_command_into_a_script(claude_home):
    inline = "jq -r '.model.display_name'"
    (claude_home / "settings.json").write_text(
        json.dumps({"statusLine": {"type": "command", "command": inline}})
    )
    result = sli.install_claude_code(executable="/opt/collab")
    assert result.action == "converted"
    body = result.script.read_text()
    assert inline in body, "the original inline command must be preserved verbatim"
    assert 'printf \'%s\' "$input" |' in body, "and still be fed the session JSON"
    assert body.index(sli.BEGIN) < body.index(inline)
    assert _settings(claude_home)["statusLine"]["command"] == str(result.script)


def test_install_is_idempotent(claude_home):
    sli.install_claude_code(executable="/opt/collab")
    script = Path(_settings(claude_home)["statusLine"]["command"])
    first = script.read_text()
    result = sli.install_claude_code(executable="/opt/collab")
    # `unchanged`, not `updated`: it used to rewrite the script and take a
    # backup on every run, and `collab update` re-runs this every time.
    assert result.action == "unchanged"
    assert result.backups == []
    assert script.read_text().count(sli.BEGIN) == 1
    assert script.read_text() == first


def test_existing_refresh_interval_is_left_alone(claude_home):
    (claude_home / "settings.json").write_text(
        json.dumps({"statusLine": {"type": "command", "command": "echo hi", "refreshInterval": 30}})
    )
    sli.install_claude_code(executable="/opt/collab")
    assert _settings(claude_home)["statusLine"]["refreshInterval"] == 30


def test_uninstall_removes_only_our_block(claude_home):
    script = claude_home / "statusline-command.sh"
    original = (
        "#!/usr/bin/env bash\n"
        "input=$(cat)\n"
        "# >>> OTHER-TOOL\n"
        'printf "other"\n'
        "# <<< OTHER-TOOL\n"
    )
    script.write_text(original)
    (claude_home / "settings.json").write_text(
        json.dumps({"statusLine": {"type": "command", "command": str(script)}})
    )
    sli.install_claude_code(executable="/opt/collab")
    sli.uninstall_claude_code()
    assert script.read_text() == original, "uninstall must restore the file byte for byte"
    assert _settings(claude_home)["statusLine"]["command"] == str(script)


def test_uninstall_removes_a_script_we_created_outright(claude_home):
    sli.install_claude_code(executable="/opt/collab")
    script = Path(_settings(claude_home)["statusLine"]["command"])
    sli.uninstall_claude_code()
    assert not script.exists()
    assert "statusLine" not in _settings(claude_home)


@pytest.mark.skipif(not REAL_FIXTURE.exists(), reason="no real-world fixture captured")
def test_real_world_three_vendor_script_survives(claude_home):
    """Regression against an actual machine's script (Boost, local-tts, claude-statusline)."""
    script = claude_home / "statusline-command.sh"
    original = REAL_FIXTURE.read_text()
    script.write_text(original)
    script.chmod(0o755)
    (claude_home / "settings.json").write_text(
        json.dumps({"statusLine": {"type": "command", "command": str(script),
                                   "refreshInterval": 2, "padding": 0}})
    )

    sli.install_claude_code(executable="/opt/collab")
    body = script.read_text()
    for marker in ("BOOST-STATUS-LINE", "local-tts statusline hook", "claude-statusline"):
        assert marker in body, f"{marker} was lost"
    assert body.index(sli.BEGIN) < body.index("BOOST-STATUS-LINE")
    assert body.index("input=$(cat)") < body.index(sli.BEGIN)
    assert sli.status_claude_code()["installed"] is True

    sli.uninstall_claude_code()
    assert script.read_text() == original, "the real script must come back byte for byte"
    assert sli.status_claude_code()["installed"] is False


# --- the segment ends its line ----------------------------------------------
#
# Claude Code renders a status line of several rows, and so does every other
# host that can. The collab segment used to end with a space and leave the row
# open, so every tool that followed — Boost, local-tts, whatever else the script
# hosted — landed on the same row and the line grew past the terminal. Ours is
# the first block in the script, so ours ends the row: collab takes the first
# line and everything after it starts on the next.

def _fake_collab(tmp_path, prints: str) -> Path:
    """A stand-in for the executable, saying `prints` for `statusline render`."""
    exe = tmp_path / "fake-collab"
    exe.write_text("#!/usr/bin/env bash\n"
                   f"[ \"$1 $2\" = 'statusline render' ] && printf '%s' '{prints}'\n"
                   "exit 0\n")
    exe.chmod(0o755)
    return exe


def _run(script: Path) -> str:
    """Run the installed script the way Claude Code does: session JSON on stdin."""
    done = subprocess.run(["bash", str(script)], input="{}", capture_output=True,
                          text=True, timeout=10)
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_the_block_ends_its_line(claude_home):
    """Whatever renders next starts a new row, not the tail of ours."""
    sli.install_claude_code(executable="/opt/collab")
    script = Path(_settings(claude_home)["statusLine"]["command"])
    block = script.read_text().split(sli.BEGIN)[1].split(sli.END)[0]
    printf = [ln for ln in block.splitlines() if "__collab_seg" in ln and "printf" in ln][-1]
    assert printf.strip() == "printf '%s\\n' \"$__collab_seg\"", printf
    assert "·" not in block, "no separator: the line break is the separator"


def test_the_rendered_segment_is_a_whole_line(claude_home, tmp_path):
    """Executed, not inspected: the shell is what decides where the row ends."""
    exe = _fake_collab(tmp_path, "● collab bob → alice")
    sli.install_claude_code(executable=str(exe))
    script = Path(_settings(claude_home)["statusLine"]["command"])
    assert _run(script) == "● collab bob → alice\n"


def test_an_empty_segment_prints_nothing_at_all(claude_home, tmp_path):
    """Not even the line break.

    A newline on its own would put a blank first row into every session that
    has no collab in it, which is most of them.
    """
    exe = _fake_collab(tmp_path, "")
    sli.install_claude_code(executable=str(exe))
    script = Path(_settings(claude_home)["statusLine"]["command"])
    assert _run(script) == ""


def test_the_segments_that_follow_land_on_the_next_line(claude_home, tmp_path):
    exe = _fake_collab(tmp_path, "collab-seg")
    script = claude_home / "statusline-command.sh"
    script.write_text("#!/usr/bin/env bash\ninput=$(cat)\n"
                      "# >>> OTHER\nprintf 'other'\n# <<< OTHER\n")
    script.chmod(0o755)
    (claude_home / "settings.json").write_text(
        json.dumps({"statusLine": {"type": "command", "command": str(script)}}))
    sli.install_claude_code(executable=str(exe))
    assert _run(script) == "collab-seg\nother"


def test_a_converted_inline_command_lands_on_the_next_line(claude_home, tmp_path):
    """A moved inline command prints no separator of its own, and needs none
    now: the break at the end of our line is what keeps the two apart."""
    exe = _fake_collab(tmp_path, "collab-seg")
    (claude_home / "settings.json").write_text(
        json.dumps({"statusLine": {"type": "command", "command": "echo hi"}}))
    result = sli.install_claude_code(executable=str(exe))
    block = result.script.read_text().split(sli.BEGIN)[1].split(sli.END)[0]
    assert "·" not in block
    assert _run(result.script) == "collab-seg\nhi\n"


#: The block as `collab statusline install` wrote it before the line break —
#: a trailing space, so the next tool's segment shared the row. Kept verbatim
#: so the upgrade path is tested against what is actually on people's disks.
OLD_BLOCK = (
    f"{sli.BEGIN}\n"
    "if [ -x '/opt/collab' ]; then\n"
    "  __collab_seg=\"$(printf '%s' \"${input:-}\" | '/opt/collab' statusline render 2>/dev/null)\"\n"
    "  if [ -n \"$__collab_seg\" ]; then\n"
    "    printf '%s ' \"$__collab_seg\"\n"
    "  fi\n"
    "fi\n"
    f"{sli.END}\n"
)


def test_reinstalling_replaces_an_older_block_in_place(claude_home):
    """Re-running the installer is how an existing script gets the line break.

    It has to find the block it wrote last time and replace it, not add a
    second one below — and everything that is not ours has to come through
    byte for byte.
    """
    others = ("# >>> OTHER-TOOL\n"
              "printf ' · other'\n"
              "# <<< OTHER-TOOL\n"
              "# >>> ANOTHER\n"
              "printf '\\n'\n"
              "printf 'another'\n"
              "# <<< ANOTHER\n")
    head = "#!/usr/bin/env bash\ninput=$(cat)\n"
    script = claude_home / "statusline-command.sh"
    script.write_text(head + OLD_BLOCK + others)
    script.chmod(0o755)
    (claude_home / "settings.json").write_text(
        json.dumps({"statusLine": {"type": "command", "command": str(script)}}))

    result = sli.install_claude_code(executable="/opt/collab")
    body = script.read_text()
    assert result.action == "updated"
    assert body.count(sli.BEGIN) == 1, "one block, not the old one and a new one"
    assert "printf '%s ' " not in body, "the old tail is gone"
    assert "printf '%s\\n' " in body, "and the new one is in its place"
    assert body.split(sli.BEGIN, 1)[0] == head, "everything before our block is untouched"
    assert body.split(sli.END, 1)[1] == "\n" + others, "and so is everything after it"


def test_tmux_status_right_stays_on_one_line(tmp_path, monkeypatch):
    """tmux's status-right is a single row; a newline there is a broken bar."""
    monkeypatch.setattr(sli, "TMUX_CONF", tmp_path / ".tmux.conf")
    sli.install_tmux(executable="/opt/collab")
    block = (tmp_path / ".tmux.conf").read_text().split(sli.BEGIN)[1].split(sli.END)[0]
    assert "statusline render --plain" in block
    assert "\\n" not in block and "printf" not in block


def _sock(name: str) -> str:
    """A socket private to this process.

    Both helpers open with `kill-server`, and this repo's workflow is one
    agent per worktree — two suites at once, or `pytest -n`, killed each
    other's server mid-measurement. The symptom was «tmux accepted the file
    but never ran the command», which reads exactly like the bug under test.
    """
    return f"collab{name}{os.getpid()}"


def _tmux_accepts(conf: Path, socket: str) -> str:
    """Ask a real tmux to read `conf`. Returns its complaint, or ''.

    `-f /dev/null` because otherwise the server starts by reading the
    DEVELOPER'S OWN `~/.tmux.conf` — a file this test does not control, may not
    be able to parse, and which on a machine where collab is installed already
    contains the very block under test. A test that reads a file it was not
    given can pass or fail for a reason that has nothing to do with the
    fixture.
    """
    subprocess.run(["tmux", "-L", socket, "kill-server"],
                   capture_output=True, timeout=20)
    subprocess.run(["tmux", "-L", socket, "-f", "/dev/null",
                    "new-session", "-d", "sleep 30"],
                   capture_output=True, timeout=20)
    try:
        done = subprocess.run(["tmux", "-L", socket, "source-file", str(conf)],
                              capture_output=True, text=True, timeout=20)
        return (done.stdout + done.stderr).strip()
    finally:
        subprocess.run(["tmux", "-L", socket, "kill-server"],
                       capture_output=True, timeout=20)


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed here")
def test_tmux_itself_accepts_what_we_write(tmp_path, monkeypatch):
    """THE ONLY TEST THAT COULD HAVE CAUGHT THIS: hand the file to tmux.

    We wrote `${COLLAB_STATUSLINE_TIMEOUT:-8}` — correct for Claude Code, whose
    command is genuinely handed to a shell — into a tmux option, where tmux's
    own `${}` reads it first and knows only `${NAME}`. Every tmux on every
    machine answered «invalid environment variable» and ABANDONED THE REST OF
    THE FILE, so the segment never drew and anything below it in the user's
    config stopped being read.

    The test beside this one asserted the block was one line and contained the
    right words. It was, and it did, and it did not work. A string we believe a
    host will accept is a guess until that host has parsed it.
    """
    monkeypatch.setattr(sli, "TMUX_CONF", tmp_path / ".tmux.conf")
    sli.install_tmux(executable="/opt/collab")
    assert _tmux_accepts(tmp_path / ".tmux.conf", _sock("t1")) == ""


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed here")
def test_tmux_accepts_a_path_with_a_space_in_it(tmp_path, monkeypatch):
    """`render_words` single-quotes such a path FOR THE SHELL, and the tmux
    value is double-quoted so those single quotes are ordinary characters. The
    escaping must not disturb that — this is why the value cannot simply be
    single-quoted to dodge the `${}` problem.
    """
    monkeypatch.setattr(sli, "TMUX_CONF", tmp_path / ".tmux.conf")
    sli.install_tmux(executable="/opt/has space/collab")
    conf = (tmp_path / ".tmux.conf").read_text()
    assert "'/opt/has space/collab'" in conf
    assert _tmux_accepts(tmp_path / ".tmux.conf", _sock("t2")) == ""


def test_installing_twice_leaves_one_file_and_no_backup(tmp_path, monkeypatch):
    """It backed up on EVERY run, changed or not, and `statusline install` runs
    from the update path rather than by hand. One machine held 118 backups of
    six distinct contents, three written inside the same second.
    """
    monkeypatch.setattr(sli, "TMUX_CONF", tmp_path / ".tmux.conf")
    first = sli.install_tmux(executable="/opt/collab")
    assert first.action == "created"

    again = sli.install_tmux(executable="/opt/collab")
    assert again.action == "unchanged"
    assert again.backups == []
    assert list(tmp_path.glob("*.collab-backup-*")) == []

    moved = sli.install_tmux(executable="/opt/elsewhere/collab")
    assert moved.action == "updated"
    assert len(moved.backups) == 1, "a real change still keeps a copy"


def test_the_claude_code_hook_is_shell_a_shell_will_run(tmp_path):
    """The other half of the same lesson: this block is SHELL, and nothing here
    had ever handed it to one. It was checked by reading it and by matching
    strings in it — which is how the tmux line shipped broken.

    Runs it for real: a stand-in executable that echoes a segment, the JSON on
    stdin the way Claude Code sends it, and the one line back out.
    """
    fake = tmp_path / "collab"
    fake.write_text("#!/bin/sh\ncat > /dev/null\nprintf '%s' 'collab: 2 online'\n")
    fake.chmod(0o755)

    block = sli.build_block(str(fake))
    script = tmp_path / "statusline.sh"
    # `input` is drained once by the surrounding script; the block reads that.
    script.write_text(f'input="$(cat)"\n{block}')

    done = subprocess.run(["sh", str(script)], input='{"cwd":"/tmp"}',
                          capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    assert done.stdout == "collab: 2 online\n", repr(done.stdout)


def test_the_hook_prints_nothing_at_all_without_a_session(tmp_path):
    """A blank first row in every session without collab is not a status line
    anyone asked for — the newline is withheld too, not just the text.
    """
    ran = tmp_path / "ran"
    fake = tmp_path / "collab"
    fake.write_text(f"#!/bin/sh\ncat > /dev/null\ntouch {ran}\n")   # says nothing
    fake.chmod(0o755)

    script = tmp_path / "statusline.sh"
    script.write_text(f'input="$(cat)"\n{sli.build_block(str(fake))}')
    done = subprocess.run(["sh", str(script)], input="{}",
                          capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    assert done.stdout == "", repr(done.stdout)
    # WITHOUT THIS THE TEST CANNOT FAIL FOR THE REASON IT NAMES: empty output
    # is also what a missing hook, a non-executable one, or a block that is
    # broken outright produces — `[ -x ... ]` short-circuits and says nothing.
    assert ran.exists(), "the hook never ran; the silence proves nothing"


def test_an_install_that_wrote_nothing_does_not_ask_for_a_restart(tmp_path, monkeypatch, capsys):
    """«restart those hosts, or they keep the old status line» is advice about a
    file that has just changed. Said over one that did not, it asks for work
    that cannot help — on the path `collab update` takes every single time.
    """
    from collab import cli

    monkeypatch.setattr(sli, "TMUX_CONF", tmp_path / ".tmux.conf")
    args = types.SimpleNamespace(action="install", agent="tmux", scope="global",
                                 executable="/opt/collab", json=False)

    cli.cmd_statusline(args)
    assert "restart those hosts" in capsys.readouterr().out

    cli.cmd_statusline(args)
    out = capsys.readouterr().out
    assert "unchanged" in out
    assert "restart those hosts" not in out


def _tmux_actually_runs_it(conf: Path, socket: str, sentinel: Path) -> bool:
    """Draw the bar for real and say whether the command ran.

    `#()` IS ONLY RUN FOR AN ATTACHED CLIENT, so a detached server proves
    nothing and `display-message -p '#{T:status-right}'` expands the format
    without running it — both look like success. A pty via `script` is what
    makes tmux draw.
    """
    subprocess.run(["tmux", "-L", socket, "kill-server"], capture_output=True, timeout=20)
    subprocess.run(["tmux", "-L", socket, "-f", str(conf), "new-session", "-d", "sleep 30"],
                   capture_output=True, timeout=20)
    # The PTY belongs to this test. Inheriting TERM=dumb from a headless
    # runner made tmux refuse the attachment before it ever drew the bar.
    client = subprocess.Popen(["script", "-qc", f"tmux -L {socket} attach", "/dev/null"],
                              env={**os.environ, "TERM": "xterm-256color"},
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if sentinel.exists():
                return True
            time.sleep(0.2)
        return False
    finally:
        subprocess.run(["tmux", "-L", socket, "kill-server"], capture_output=True, timeout=20)
        client.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            client.wait(timeout=5)


@pytest.mark.skipif(not shutil.which("tmux") or not shutil.which("script"),
                    reason="needs tmux and a pty to attach a client")
@pytest.mark.parametrize("odd", ["plain", "has#hash", "has%H", "has space", "has'quote"])
def test_tmux_runs_it_even_when_the_path_is_awkward(tmp_path, monkeypatch, odd):
    """PARSING IS NOT RUNNING, and this is the gap that catches it.

    `status-right` is expanded twice more after the file is parsed — through
    tmux's formats, where `#h` is the short hostname, and through `strftime`,
    where `%H` is the hour. A `#` or `%` in the path is rewritten there with no
    error at all: `source-file` stays silent, the file is perfectly valid, and
    `#()` runs a path that no longer exists. Escaping only the string-parse
    characters left the segment blank on those machines and said nothing.
    """
    home = tmp_path / odd
    home.mkdir()
    sentinel = tmp_path / "ran"
    exe = home / "collab"
    exe.write_text(f"#!/bin/sh\ntouch {sentinel}\nprintf '%s' 'seg'\n")
    exe.chmod(0o755)

    monkeypatch.setattr(sli, "TMUX_CONF", tmp_path / ".tmux.conf")
    sli.install_tmux(executable=str(exe))
    conf = tmp_path / ".tmux.conf"
    conf.write_text("set -g status-interval 1\n" + conf.read_text())

    assert _tmux_accepts(conf, _sock("r0")) == "", "tmux rejected the file"
    # That phase starts a server of its own. A detached one does not run `#()`
    # today, so the sentinel cannot be there — but leaving it uncleared makes
    # the assertion below true for a reason it is not testing.
    sentinel.unlink(missing_ok=True)
    assert _tmux_actually_runs_it(conf, _sock("r1"), sentinel), \
        f"tmux accepted the file but never ran the command for a path with {odd!r}"


def _drawn_by(socket: str, columns: int = 120, until: bytes = b"<of", seconds: float = 10) -> str:
    """What a client of `columns` is drawn, up to `until`: only an attached one has the commands of the bar run."""
    import fcntl
    import pty
    import re
    import select
    import struct
    import termios
    pid, fd = pty.fork()
    if pid == 0:
        os.environ["TERM"] = "xterm-256color"
        os.execvp("tmux", ["tmux", "-L", socket, "attach"])
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 24, columns, 0, 0))
    seen, end = b"", time.monotonic() + seconds
    try:
        while time.monotonic() < end and until not in seen:
            if select.select([fd], [], [], 0.2)[0]:
                seen += os.read(fd, 65536)
        if select.select([fd], [], [], 0.3)[0]:             # the rest of that drawing
            seen += os.read(fd, 65536)
    except OSError:
        pass
    finally:
        subprocess.run(["tmux", "-L", socket, "detach-client"], capture_output=True, timeout=20)
        os.waitpid(pid, 0)
        os.close(fd)
    return re.sub(rb"\x1b\[[0-9;?]*[A-Za-z]|\x1b[()][A-Z0-9]|\x1b[=>]", b"", seen).decode("utf8", "replace")


FOUR = ("editor", "tests", "logs", "notes")


def _a_session(root: Path, name: str = "ann", unread: int = 2) -> tuple[Path, Path]:
    """(a state folder with a session that is live, the real command for a bar): what the installed line runs."""
    from collab.client.daemon_files import DaemonPaths
    from collab.config import SessionProfile
    home = root / name / ".collab"
    profile = SessionProfile(session_id="s_1", url="http://127.0.0.1:9", name=name, host_name=name, token="t", home=str(home), is_host=True)
    profile.save()
    paths = DaemonPaths(profile.dir)
    Path(profile.dir).mkdir(parents=True, exist_ok=True)
    (home / "current").write_text("s_1")
    exe = root / "collab-statusline"
    if not exe.exists():
        source = Path(sli.__file__).resolve().parents[2]
        exe.write_text(f"#!/bin/sh\nPYTHONPATH={source} exec {sys.executable} -c 'import sys\n"
                       "from collab.statusline import render as r\n"
                       "from collab import __version__ as v\n"
                       "import json, os\n"
                       "from collab.config import SessionProfile\n"
                       "real = r.reasoned\n"
                       "said = lambda p: {\"state\": \"live\", \"heartbeat\": __import__(\"time\").time(), \"version\": v, \"hub_version\": v, \"name\": p.name, \"host\": p.name, \"is_host\": True, "
                       "\"others_connected\": 4, \"unread_messages\": %d, \"activity\": {\"state\": \"working\", \"what\": \"the pages of the board and the rest\"}}\n"
                       "r.reasoned = lambda *a, profile=None, **k: real(said(profile), profile=profile, **k)\n"
                       "sys.exit(r.main(sys.argv[1:]))' \"$@\"\n" % unread)
        exe.chmod(0o755)
    return home, exe


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed here")
@pytest.mark.parametrize("columns", [80, 120, 200])
@pytest.mark.parametrize("theirs", ["", "set -g status-right-length 120\n"])
def test_tmux_draws_the_line_of_its_session_and_never_takes_the_list_of_windows(tmp_path, monkeypatch, columns, theirs):
    """tmux's bar belongs to no terminal: for whoever had started with a bare `collab` it found no session and drew nothing. Told
    whose it was and given all the room it wanted, it pushed the windows off the bar of a client of 80 or 120 columns."""
    home, exe = _a_session(tmp_path)
    conf = tmp_path / ".tmux.conf"
    conf.write_text("set -g status-interval 1\n" + theirs)
    monkeypatch.setattr(sli, "TMUX_CONF", conf)
    monkeypatch.setenv("COLLAB_HOME", str(home))
    sli.install_tmux(executable=str(tmp_path / "collab"))
    monkeypatch.delenv("COLLAB_HOME")                       # tmux is started from anywhere
    socket = _sock(f"w{columns}{len(theirs)}")             # its own: the server of the one before may still be ending
    assert _tmux_accepts(conf, socket + "a") == ""
    tmux = lambda *words: subprocess.run(["tmux", "-L", socket, *words], capture_output=True, text=True, timeout=20)      # noqa: E731
    try:
        tmux("-f", str(conf), "new-session", "-d", "-s", "work", "-n", FOUR[0], "sleep 60")
        for name in FOUR[1:]:
            tmux("new-window", "-d", "-n", name, "sleep 60")
        tmux("select-pane", "-t", "work:0", "-T", "laptop")     # else it is this machine's name, and that decides how much room there is
        bar = _drawn_by(socket, columns, until="●".encode())
        assert tmux("show", "-gv", "status-right-length").stdout.strip() == (theirs.split()[-1] if theirs else "40"), "nothing of theirs is set"
    finally:
        tmux("kill-server")
    whole = columns == 200 and bool(theirs)
    assert ("working: the pages of the board" in bar) is whole, bar
    assert whole or "● ann ✉ 2" in bar, bar
    assert all(f"{at}:{name}" in bar for at, name in enumerate(FOUR)), bar


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed here")
@pytest.mark.parametrize("title, length, name, says, more", [
    ("elevenchars", 40, "ann", "● ann ✉ 2", ""), ("ip-10-0-141-0", 40, "ann", "● ✉ 2", "without your name"), ("ip-10-0-141-0", 40, "a", "● a ✉ 2", ""),
    ("elevenchars", 40, "jarvis", "● ja… ✉ 2", "your name cut short"), ("Janes-MacBook-Pro.local", 40, "ann", "", "NOTHING of it"),
    ("Janes-MacBook-Pro.local", 60, "ann", "● ann ✉ 2", ""), ("ip-10-0-141-0", 40, "2", "● 2 ✉ 2", ""), ("DESKTOP-8QK2M1A", 40, "2", "● ✉ 2", "without your name")])
def test_what_the_installer_says_of_the_bar_is_what_tmux_draws(tmp_path, monkeypatch, title, length, name, says, more):
    """GitHub's machine is called `ip-10-0-141-0`, 2026-12-28: the bar there had no name in it, and the installer had promised one. Then it
    worked that out for «ann», whoever installed. INSIDE THE TMUX it is said as it is; outside of one, as what tmux's own defaults give."""
    home, _ = _a_session(tmp_path, name)
    conf = tmp_path / ".tmux.conf"
    # As tmux has it by itself, but for where the title comes from: that of the pane is the next test's.
    conf.write_text(f"set -g status-interval 1\nset -g status-right-length {length}\nset -g @title {title}\n"
                    "set -g status-right '\"#{=21:@title}\" %H:%M %d-%b-%y'\n")
    monkeypatch.setattr(sli, "TMUX_CONF", conf)
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.setattr(sli.socket, "gethostname", lambda: title)
    socket = _sock(f"t{len(title)}{length}{name[:2]}")
    tmux = lambda *words: subprocess.run(["tmux", "-L", socket, *words], capture_output=True, text=True, timeout=20)      # noqa: E731

    def said(**env):
        with monkeypatch.context() as there:
            for key, value in {"COLLAB_HOME": str(home), **env}.items():
                there.setenv(key, value)
            [line] = [note for note in sli.install_tmux(executable=str(tmp_path / "collab")).notes if "tmux's bar shows" in note]
            return line
    try:
        outside = said()
        tmux("-f", str(conf), "new-session", "-d", "-s", "work", "sleep 60")
        monkeypatch.setattr(sli.socket, "gethostname", lambda: "x")      # the tmux one stands in knows it
        inside = said(TMUX=tmux("display-message", "-p", "#{socket_path},#{pid},0").stdout.strip())
        bar = _drawn_by(socket, until="●".encode() if says else b"\0", seconds=10 if says else 4)
    finally:
        tmux("kill-server")
    assert title[:21] in bar and bar.rstrip().endswith(says or time.strftime("%y")), bar
    assert (f"«{says}»" if says else "NOTHING of it") in inside and more in inside, inside
    assert f"{length} columns, and {18 + min(len(title), 21)} of them are taken already" in inside, inside
    assert ("your name" in inside.split(". ")[0]) is ("name" in more) and ("status-right-length 60` in ~/.tmux.conf makes room" in inside) is bool(more)
    assert ("the list of windows" in inside) is bool(more)
    assert "is not known here" in outside and "as tmux has it by itself, 40 columns" in outside and (length != 40 or not says or f"«{says}»" in outside), outside


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed here")
def test_an_install_from_another_session_leaves_the_first_ones_bar_as_it_is_drawn(tmp_path, monkeypatch):
    """One `~/.tmux.conf` has one line, and it is then the second session's. A tmux that runs goes on with the first one's, and
    one that is started has the second alone."""
    conf, socket = tmp_path / ".tmux.conf", _sock("w3")
    monkeypatch.setattr("collab.config.by_an_agent", lambda: False)
    conf.write_text("set -g status-interval 1\n")
    monkeypatch.setattr(sli, "TMUX_CONF", conf)
    tmux = lambda *words: subprocess.run(["tmux", "-L", socket, *words], capture_output=True, text=True, timeout=20)      # noqa: E731

    def install(whose):
        home, _ = _a_session(tmp_path, whose)
        monkeypatch.setenv("COLLAB_HOME", str(home))
        done = sli.install_tmux(executable=str(tmp_path / "collab"))
        monkeypatch.delenv("COLLAB_HOME")
        assert any(f"it is the line of the session kept in {home};" in note for note in done.notes), done.notes
        return done
    try:
        install("ann")
        tmux("-f", str(conf), "new-session", "-d", "sleep 60")
        tmux("select-pane", "-T", "laptop")
        assert "● ann ✉ 2" in _drawn_by(socket, until="●".encode())
        second = install("bob")
        assert sli._whose_line(conf.read_text()) == str(tmp_path / "bob" / ".collab") and conf.read_text().count("set -ag status-right ") == 1
        assert any("beside this one until it is started again" in note for note in second.notes) and len(second.backups) == 1
        assert "● ann ✉ 2" in _drawn_by(socket, until="●".encode()), "the first session's bar goes on"
        assert tmux("source-file", str(conf)).stderr == "", "read again it is still accepted"
        tmux("kill-server")
        socket = _sock("w4")
        tmux("-f", str(conf), "new-session", "-d", "sleep 60")
        tmux("select-pane", "-T", "laptop")
        now = _drawn_by(socket, until="●".encode())
        assert "● bob ✉ 2" in now and "ann" not in now
    finally:
        tmux("kill-server")


@pytest.fixture
def conf(tmp_path, monkeypatch):
    path = tmp_path / ".tmux.conf"
    monkeypatch.setattr(sli, "TMUX_CONF", path)
    for key in ("COLLAB_HOME", "TMUX"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("collab.config.by_an_agent", lambda: False)
    monkeypatch.setattr(sli.socket, "gethostname", lambda: "laptop")
    return path


def _install(home, monkeypatch, **more):
    monkeypatch.setenv("COLLAB_HOME", home)
    try:
        return sli.install_tmux(executable="/opt/collab", **more)
    finally:
        monkeypatch.delenv("COLLAB_HOME")


OF_2_5 = 'set -g mouse on\n\n' + sli._marker_block_for_conf('set -ag status-right " #(collab statusline render --plain)"')


def test_whose_line_it_is_changes_by_a_persons_install_and_by_nothing_else(conf, monkeypatch):
    """`collab update` installs it again from wherever it was typed, by an agent too, and the step from 2.5 is run by a collab that
    knows no `--refresh`: tmux then showed that agent's line."""
    whose = lambda: sli._whose_line(conf.read_text())                        # noqa: E731
    _install("/of/ann", monkeypatch)
    assert whose() == "/of/ann" and "COLLAB_HOME=/of/ann " in conf.read_text()
    assert (_install("/of/bob", monkeypatch, refresh=True).action, whose()) == ("unchanged", "/of/ann")
    assert (_install("/of/bob", monkeypatch).action, whose()) == ("updated", "/of/bob")
    assert sli.install_tmux(executable="/opt/collab").action == "unchanged", "from a terminal in no session, what was known is not forgotten"
    monkeypatch.setattr("collab.config.by_an_agent", lambda: True)
    of_bob = conf.read_text()
    for refresh in (True, False):
        conf.write_text(of_bob)
        assert (_install("/of/an-agent", monkeypatch, refresh=refresh).action, whose()) == ("unchanged", "/of/bob")
        conf.write_text(OF_2_5)
        done = _install("/of/an-agent", monkeypatch, refresh=refresh)
        assert (done.action, whose()) == ("updated", "") and "COLLAB_HOME" not in conf.read_text() and "it names no session" in done.notes[-1]
    monkeypatch.setattr("collab.config.by_an_agent", lambda: False)
    conf.write_text(OF_2_5)
    _install("/of/ann", monkeypatch, refresh=True)
    assert whose() == "", "nor to a person's, by an update"


def test_an_update_makes_no_file_and_no_block_where_there_is_none(conf, monkeypatch):
    assert _install("/of/ann", monkeypatch, refresh=True).action == "absent" and not conf.exists()
    conf.write_text("set -g mouse on\n")
    assert _install("/of/ann", monkeypatch, refresh=True).action == "absent" and conf.read_text() == "set -g mouse on\n"


@pytest.mark.parametrize("name", ["a\nset -g @injected yes\n", "cr\rx", "#[fg=red]r", "esc\x1bx"])
def test_a_folder_whose_name_tmux_would_read_is_left_out_and_that_is_said(conf, monkeypatch, name):
    """Without the first rule the name wrote lines of its own into the person's config; a carriage return made a backup at every run; and
    with «#[» the bar was empty."""
    done = _install(f"/st/{name}/.collab", monkeypatch)
    assert "COLLAB_HOME" not in conf.read_text() and "injected" not in conf.read_text() and "installed without it" in done.notes[-1]
    again = _install(f"/st/{name}/.collab", monkeypatch)
    assert (again.action, again.backups) == ("unchanged", [])


def test_a_relative_folder_is_made_absolute_and_one_without_a_session_is_said_to_be(conf, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    done = _install(".collab", monkeypatch)
    assert sli._whose_line(conf.read_text()) == str(tmp_path / ".collab")
    assert "it looks for its session in" in done.notes[-1] and "where there is none yet" in done.notes[-1]


def test_the_terminal_of_a_session_is_known_without_being_told(conf, monkeypatch, tmp_path):
    """A bare `collab` sets no COLLAB_HOME, and it is for whoever starts with one that the line names its session at all."""
    from collab import config
    home, _ = _a_session(tmp_path)
    profile = config.SessionProfile.load_from(home / "sessions" / "s_1")
    monkeypatch.setattr(config.SessionProfile, "current", classmethod(lambda cls, *a: profile))
    for claimed, bound, mine, held, says in ((home, None, "/x", 2, home), (None, home, "/x", 2, home), (None, None, home, 1, home), (None, None, home, 2, "")):
        monkeypatch.setattr(config, "claimed_home", lambda: claimed)
        monkeypatch.setattr(config, "bound_home", lambda: bound)
        monkeypatch.setattr(config, "collab_home", lambda: mine)
        monkeypatch.setattr(config, "held_homes", lambda: [None] * held)
        assert sli._own_state() == str(says), "of two in one folder none is taken for this terminal's"
    monkeypatch.setattr(config.SessionProfile, "current", classmethod(lambda cls, *a: None))
    assert sli._own_state() == ""


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed here")
@pytest.mark.parametrize("right", ["", "set -g status-right '#[fg=red]#{=21:pane_title}#[default] %H:%M %d-%b-%y  '\n", "set -g status-right '#T %H:%M  '\n"])
def test_a_title_that_a_shell_sets_while_the_install_runs_is_not_taken_for_the_one_the_bar_will_have(tmp_path, monkeypatch, right):
    """Many shells put the command that runs into the title: the installer measured its own command line, and said «NOTHING of it»."""
    home, _ = _a_session(tmp_path)
    conf = tmp_path / ".tmux.conf"
    conf.write_text("set -g status-interval 1\nset -g status-right-length 60\n" + right)
    monkeypatch.setattr(sli, "TMUX_CONF", conf)
    socket = _sock(f"u{len(right)}")
    tmux = lambda *words: subprocess.run(["tmux", "-L", socket, *words], capture_output=True, text=True, timeout=20)      # noqa: E731
    try:
        tmux("-f", str(conf), "new-session", "-d", "-s", "work", "sleep 60")
        name = tmux("display-message", "-p", "#{host}").stdout.strip()
        tmux("select-pane", "-t", "work:0", "-T", name)
        monkeypatch.setenv("TMUX", tmux("display-message", "-p", "#{socket_path},#{pid},0").stdout.strip())
        usual = sli._room()
        assert usual[2] == int(tmux("display-message", "-p", "#{w:#{T:status-right}}").stdout) and usual[3], usual
        tmux("select-pane", "-t", "work:0", "-T", "collab statusline install --agent tmux" if len(name) < 21 else "zsh")
        assert int(tmux("display-message", "-p", "#{w:#{T:status-right}}").stdout) != usual[2] and sli._room() == usual
        monkeypatch.setenv("COLLAB_HOME", str(home))
        said = " ".join(sli.install_tmux(executable=str(tmp_path / "collab")).notes)
        assert "with this machine's name as the pane's title" in said and "«● ann ✉ 2»" in said and "NOTHING" not in said
        assert tmux("source-file", str(conf)).stderr == ""
        tmux("select-pane", "-t", "work:0", "-T", name)
        assert "● ann ✉ 2" in _drawn_by(socket, until="●".encode()), "and that is drawn once the title is back"
    finally:
        tmux("kill-server")


def _tmux_that(tmp_path, monkeypatch, does: str) -> Path:
    """A `tmux` in front of the real one, and that one stands in it. What it was asked is written down."""
    (tmp_path / "bin").mkdir(exist_ok=True)
    fake = tmp_path / "bin" / "tmux"
    fake.write_text(f"#!/bin/sh\necho \"$@\" >> {tmp_path / 'asked'}\n{does}\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
    monkeypatch.setenv("TMUX", "/nowhere,1,0")
    return tmp_path / "asked"


def _said(conf, monkeypatch, home="/of/ann") -> str:
    conf.write_text("")
    [said] = [note for note in _install(home, monkeypatch).notes if "tmux's" in note and "bar" in note and "form" in note or "NOTHING of it" in note]
    return said


@pytest.mark.parametrize("answer, says, never", [
    ("200:120:24:x", ["window of 200", "room for 95 columns", "the whole line where that is no longer"], "NOTHING"),
    ("200:100:39:x", ["room for 60 columns", "where that is no longer, and else its short form"], "tmux's bar shows the whole line"),
    ("200:40:24:x", ["window of 200", "its short form", "`set -g status-right-length 120`"], "NOTHING"),
    ("120:120:24:x", ["window of 120", "its short form"], "shows the whole line"),
    ("120:60:59:x", ["NOTHING of it", "`set -g status-right-length 80`"], "short form"),
    (":40:24:x", ["tmux's bar shows its short form"], "window of"), ("0:120:24:x", ["room for 95 columns", "In a window of 160 columns or more it shows the whole line where that is no longer, and else its short form"], "this window"),
    ("120:40:6:#{E:@theme}", ["an option of yours writes there", "is not known"], "NOTHING"), ("120:40:6:#{=10;T:@theme}", ["is not known"], "NOTHING"),
    ("120:40:6:#(load) %H", ["a command or an option of yours writes there", "is not known"], "NOTHING"),
    ("120:40:24", ["is not known here"], "bar shows NOTHING"), ("no server running", ["is not known here"], "bar shows NOTHING"),
    ("a:b:c:d", ["is not known here"], "bar shows NOTHING"), ("120:-5:24:x", ["is not known here"], "-5")])
def test_the_installer_says_of_the_bar_what_the_tmux_it_is_in_answers(conf, monkeypatch, tmp_path, answer, says, never):
    _tmux_that(tmp_path, monkeypatch, f"echo '{answer}'")
    said = _said(conf, monkeypatch)
    assert all(words in said for words in says) and never not in said, said


def test_where_no_member_is_known_yet_the_form_is_said_as_a_range(conf, monkeypatch, tmp_path):
    for taken, says in ((24, "who you are, in 8 columns at most, fewer as that number grows"), (34, "no name, for want of room")):
        _tmux_that(tmp_path, monkeypatch, f"echo '120:40:{taken}:x'")
        assert says in _said(conf, monkeypatch) and "«" not in _said(conf, monkeypatch)


def test_whoever_shows_no_name_in_the_line_is_not_told_that_it_is_missing(conf, monkeypatch, tmp_path):
    home, _ = _a_session(tmp_path)
    monkeypatch.setattr("collab.config.statusline_settings", lambda: {"segments": ["state", "unread"]})
    _tmux_that(tmp_path, monkeypatch, "echo '120:40:31:x'")
    said = _said(conf, monkeypatch, str(home))
    assert "«● ✉ 2»" in said and "your name" not in said and "makes room" not in said


@pytest.mark.parametrize("theirs", ["source-file ~/theme.conf", "set -g \"status-right\" '%H:%M'", "set -g mouse on ; set -g status-right '%H:%M'",
                                    "if -F 1 { set -g status-right '%H:%M' }", 'set -g status-right-length "60"', "set -gq status-right-length 60"])
def test_outside_a_tmux_nothing_is_asserted_of_its_right_side(conf, monkeypatch, tmp_path, theirs):
    """«NOTHING of it» was said to people whose bar had all of it, by a pattern that did not see these; the last two were told to set the 60
    that they had set."""
    asked = _tmux_that(tmp_path, monkeypatch, "echo 120:40:39:x")
    monkeypatch.delenv("TMUX")
    monkeypatch.setattr(sli.socket, "gethostname", lambda: "Janes-MacBook-Pro.local")
    conf.write_text(theirs + "\n")
    [said] = [note for note in _install("/of/ann", monkeypatch).notes if "NOTHING of it" in note]
    before = said.split("NOTHING of it")[0]
    assert "is not known here" in before and "If its right side is as tmux has it by itself" in before and "A setting of yours can change that" in said
    assert not asked.exists(), "none is asked: that could start one"


def test_a_machine_that_cannot_say_its_name_still_gets_its_line(conf, monkeypatch):
    def none():
        raise OSError("no name")
    monkeypatch.setattr(sli.socket, "gethostname", none)
    assert "its short form" in _said(conf, monkeypatch) and "COLLAB-STATUS-LINE" in conf.read_text()


@pytest.mark.parametrize("shape, does, most", [("floods", "exec yes 120:40:24:x", 2.0), ("floods without a line", "exec cat /dev/zero", 2.0), ("hangs", "exec sleep 20", 3.0),
                                               ("hangs with a child", "sleep 20 & sleep 20", 3.0), ("fails", "exit 1", 2.0), ("fails with figures", "echo 120:40:24:x; exit 1", 2.0),
                                               ("hangs at the second question", "case $* in *client_width*) echo '120:40:24:#{pane_title}';; *) exec sleep 20;; esac", 3.0),
                                               ("floods at the second", "case $* in *client_width*) echo '120:40:24:#{pane_title}';; *) exec yes;; esac", 2.0)])
def test_a_tmux_that_floods_or_hangs_costs_an_install_a_moment_and_never_a_traceback(conf, monkeypatch, tmp_path, shape, does, most):
    """MEASURED, 2026-12-28, before there was a bound: a flood was 10.7 GB in memory, 12.7 s, 14.8 s of a processor; a tmux that hangs 6.2 s."""
    import resource

    def used() -> tuple[float, float]:
        now = resource.getrusage(resource.RUSAGE_SELF)
        return now.ru_utime + now.ru_stime, now.ru_maxrss / 1024
    asked = _tmux_that(tmp_path, monkeypatch, does)
    cpu, held = used()
    began = time.monotonic()
    said = _said(conf, monkeypatch)
    took, (spent, holds) = time.monotonic() - began, used()
    print(f"\n{shape}: {took:.2f} s, {spent - cpu:.3f} s of a processor, {holds - held:.0f} MiB more")
    assert "is not known here" in said and "COLLAB-STATUS-LINE" in conf.read_text(), "it is installed all the same"
    assert took < most and spent - cpu < 0.5 and holds - held < 20 and len(asked.read_text().splitlines()) == 1 + ("second" in shape)


def test_whoever_installs_it_again_is_told_why_the_bar_is_empty_and_an_update_asks_no_tmux(conf, monkeypatch, tmp_path):
    """«already installed, and current» was all that somebody read whose bar had nothing in it."""
    asked = _tmux_that(tmp_path, monkeypatch, "echo 120:40:39:x")
    _install("/of/ann", monkeypatch)
    before = conf.read_text()
    again = _install("/of/ann", monkeypatch)
    assert "NOTHING of it" in " ".join(again.notes) and again.backups == [] and conf.read_text() == before
    asked.unlink()
    assert _install("/of/ann", monkeypatch, refresh=True).notes == ["already installed, and current"] and not asked.exists()


def test_the_option_of_the_command_reaches_the_installer(conf, monkeypatch, capsys):
    from collab import cli
    seen = []
    monkeypatch.setattr(sli, "install", lambda *a, **more: seen.append(more) or [])
    for words, says in ((["--refresh"], True), ([], False)):
        cli.main(["statusline", "install", "--agent", "tmux", *words])
        assert seen.pop() == {"refresh": says}


@pytest.mark.parametrize("room, says", [(40, "● ann-of-the-long-name ✉ 12"), (15, "● ann-of… ✉ 12"), (10, "● ✉ 12"), (7, "● ✉ 12"), (6, "●"), (1, "●"), (0, "")])
def test_the_short_form_fits_in_the_room_there_is(monkeypatch, room, says):
    """An envelope takes two columns by the measure that is used here."""
    from collab.statusline import render
    monkeypatch.setenv("NO_COLOR", "1")
    said = render._short(room, glyph="●", name="ann-of-the-long-name", figure="✉ 12")
    assert said == says and render._visible_len(said) <= room


@pytest.mark.parametrize("asked, says", [(("200", "120", "24"), (200, 95)), (("", "", ""), (80, 13)), (("x", "40", "#{w:"), (80, 13)), (("80", "20", "26"), (80, 0))])
def test_what_an_older_tmux_does_not_know_is_taken_for_its_defaults(asked, says):
    from collab.statusline.render import bar_room
    assert bar_room(asked) == says


def test_a_config_holding_two_of_our_blocks_converges_and_keeps_its_place(tmp_path, monkeypatch):
    """Two failures in one shape, both on the path `collab update` takes.

    `BLOCK_RE.sub(count=1)` removed ONE block and appended one, so a file
    holding two never settled: eight consecutive installs produced two blocks,
    one more leading newline and one more backup every time, for ever — and the
    user got the collab segment on `status-right` twice.

    And the block was deleted in place and re-appended at the END, which for
    `set -ag status-right` IS the semantics: whatever the user wrote after us
    moved in front of us. Rare while a rewrite was rare; this release changes
    the line for every existing installation at once.
    """
    monkeypatch.setattr(sli, "TMUX_CONF", tmp_path / ".tmux.conf")
    block = (f"{sli.BEGIN}\n"
             'set -ag status-right " #(an older collab)"\n'
             f"{sli.END}\n")
    (tmp_path / ".tmux.conf").write_text(
        "set -g mouse on\n" + block + "set -g status-bg red\n" + block)

    first = sli.install_tmux(executable="/opt/collab")
    assert first.action == "updated"
    settled = (tmp_path / ".tmux.conf").read_text()
    assert settled.count(sli.BEGIN) == 1, "the duplicate block survived"

    lines = [ln for ln in settled.splitlines() if ln.strip()]
    assert lines[0] == "set -g mouse on"
    assert lines[-1] == "set -g status-bg red", "our block was moved to the end"

    again = sli.install_tmux(executable="/opt/collab")
    assert again.action == "unchanged", "it never settles"
    assert again.backups == []
    assert (tmp_path / ".tmux.conf").read_text() == settled


def test_removing_a_duplicate_block_does_not_weld_the_lines_around_it(tmp_path, monkeypatch):
    """The block came out right and the file around it did not.

    `BLOCK_RE` eats the newline BEFORE a block and the one AFTER it, so
    deleting a duplicate with an empty replacement glued the line above it to
    the line below: `set -g mouse onset -g status-bg red`. tmux answers «too
    many arguments» and abandons the rest of the file — the very failure this
    release exists to end, reached by deleting a byte from the user's own
    config rather than by writing a bad one of ours. And the next run reports
    `unchanged`, so it never heals.

    The convergence test beside this one counts blocks and passes throughout.
    Counting what we removed says nothing about what we left.
    """
    monkeypatch.setattr(sli, "TMUX_CONF", tmp_path / ".tmux.conf")
    block = f"{sli.BEGIN}\nset -ag status-right \" #(older)\"\n{sli.END}\n"
    (tmp_path / ".tmux.conf").write_text(
        block + "set -g mouse on\n" + block + "set -g status-bg red\n")

    sli.install_tmux(executable="/opt/collab")
    lines = (tmp_path / ".tmux.conf").read_text().splitlines()

    assert "set -g mouse on" in lines, f"their line was mangled: {lines}"
    assert "set -g status-bg red" in lines, f"their line was mangled: {lines}"
    assert not any("onset" in ln for ln in lines), "two of their lines were welded"


def test_uninstall_removes_every_block_it_can_still_see(tmp_path, monkeypatch):
    """It said «removed» and «left the rest of your tmux config untouched»
    while `status_tmux` still answered installed and the segment still drew.
    """
    monkeypatch.setattr(sli, "TMUX_CONF", tmp_path / ".tmux.conf")
    block = f"{sli.BEGIN}\nset -ag status-right \" #(x)\"\n{sli.END}\n"
    (tmp_path / ".tmux.conf").write_text(block + "set -g mouse on\n" + block)

    assert sli.uninstall_tmux().action == "removed"
    assert sli.status_tmux()["installed"] is False
    assert "set -g mouse on" in (tmp_path / ".tmux.conf").read_text()


def test_a_config_that_is_not_utf8_is_still_repaired(tmp_path, monkeypatch):
    """One accented byte in a `set -g message-text` made status, install and
    uninstall all raise. `collab statusline status` tracebacked — and
    `update._refreshable` catches Exception and moves on, so that user was
    never offered the repair and was told nothing about why.
    """
    monkeypatch.setattr(sli, "TMUX_CONF", tmp_path / ".tmux.conf")
    (tmp_path / ".tmux.conf").write_bytes(
        b'set -g message-text "caf\xe9"\nset -g mouse on\n')       # latin-1

    assert sli.status_tmux()["installed"] is False        # no traceback
    assert sli.install_tmux(executable="/opt/collab").action == "appended"
    after = (tmp_path / ".tmux.conf").read_bytes()
    assert b'caf\xe9' in after, "their bytes were not written back unchanged"
    assert sli.BEGIN.encode() in after
