"""The blocks, scripts and skills that 2.5.0 wrote into other programs' files, RUN against 3.x by those programs.

An update replaces the package. What an older one wrote into a status line, a tmux configuration or an agent's skills
folder stays, and goes on calling `collab` with that version's commands and flags, in places where nobody reads an
error. So each is installed by 2.5.0 itself, collab is replaced underneath it, and the host is made to use it.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from majors import Person, port, trees, until  # noqa: F401


@pytest.fixture()
def machine(trees, tmp_path):  # noqa: F811
    """A person with collab's two programs installed at a path that an update keeps."""
    old, three, ann = trees.of("v2.5.0"), trees.three(), Person(tmp_path / "ann")
    bin_ = tmp_path / "bin"
    bin_.mkdir()

    def installs(tree: Path) -> None:
        for name, module in (("collab", "collab.cli"), ("collab-statusline", "collab.statusline.entry")):
            (bin_ / name).write_text(f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(tree / 'src')!r})\n"
                                     f"from {module} import main\nsys.exit(main())\n")
            (bin_ / name).chmod(0o755)

    def run(*argv, **how):
        env = {**ann.env, "PATH": f"{bin_}:/usr/bin:/bin"}
        return subprocess.run([str(a) for a in argv], env=env, cwd=ann.home / "work", capture_output=True, text=True, timeout=60, **how)
    ann.installs, ann.sh, ann.bin, ann.old, ann.three = installs, run, bin_, old, three
    for folder in (".claude", ".codex", ".gemini/antigravity-cli"):
        (ann.home / folder).mkdir(parents=True)
    (ann.home / ".claude" / "settings.json").write_text("{}\n")
    installs(old)
    yield ann
    for tree in (three, old):
        ann.over(tree)


def _ok(done):
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


@pytest.mark.parametrize("agent,settings", [("claude-code", ".claude/settings.json"), ("antigravity", ".gemini/antigravity-cli/settings.json")])
def test_the_status_line_of_an_agent_is_drawn_by_3x_as_250_wrote_it(machine, agent, settings):
    ann = machine
    ann.hosts(ann.old, at := port(), "--name", "ann")
    _ok(ann.sh(ann.bin / "collab", "statusline", "install", "--agent", agent))
    command = json.loads((ann.home / settings).read_text())["statusLine"]["command"]
    said = json.dumps({"session_id": "x", "model": {"display_name": "M"}, "workspace": {"current_dir": str(ann.home / "work")}, "cwd": str(ann.home / "work")})
    was = _ok(ann.sh("sh", "-c", command, input=said))
    assert "ann" in was, "it draws under 2.5.0 to begin with"
    ann.ok(ann.old, "kill")
    ann.installs(ann.three)
    ann.hosts(ann.three, at, "--resume")
    done = ann.sh("sh", "-c", command, input=said)
    assert "ann" in _ok(done) and done.stderr == "", "the same block, under 3.x"
    # AND 3.x's own refresh, which `collab update` runs, leaves one block and a working one.
    _ok(ann.sh(ann.bin / "collab", "statusline", "install", "--agent", agent))
    again = json.loads((ann.home / settings).read_text())["statusLine"]["command"]
    assert "ann" in _ok(ann.sh("sh", "-c", again, input=said))


@pytest.mark.skipif(not shutil.which("tmux"), reason="no tmux on this machine")
def test_tmux_reads_the_block_of_250_and_draws_it_with_3x(machine):
    ann = machine
    (ann.home / ".tmux.conf").write_text("set -g mouse on\n")
    at = port()
    ann.hosts(ann.old, at, "--name", "ann")
    _ok(ann.sh(ann.bin / "collab", "statusline", "install", "--agent", "tmux"))
    ann.ok(ann.old, "kill")
    ann.installs(ann.three)
    ann.hosts(ann.three, at, "--resume")
    socket = f"collab-majors-{at}"
    tmux = lambda *argv: ann.sh("tmux", "-L", socket, *argv)                      # noqa: E731
    outer = lambda *argv: ann.sh("tmux", "-L", f"{socket}-outer", *argv)          # noqa: E731
    try:
        _ok(tmux("-f", "/dev/null", "new-session", "-d", "-s", "t", "sleep 60"))
        done = tmux("source-file", str(ann.home / ".tmux.conf"))
        assert (done.returncode, done.stdout, done.stderr) == (0, "", ""), "tmux stops reading a file at what it cannot parse"
        # DRAWN BY TMUX ITSELF, which runs such a command only for a client that looks: a second
        # server's pane is one.
        _ok(outer("-f", "/dev/null", "new-session", "-d", "-x", "250", "-y", "8", "-s", "o", f"tmux -L {socket} attach"))
        _ok(tmux("set", "-g", "status-right-length", "150"))
        drawn = until(lambda: "ann" in (t := outer("capture-pane", "-p").stdout.strip().splitlines() or [""])[-1] and t[-1])
        assert "invalid" not in drawn
        _ok(ann.sh(ann.bin / "collab", "statusline", "install", "--agent", "tmux"))
        assert (ann.home / ".tmux.conf").read_text().count(">>> COLLAB-STATUS-LINE") == 1
        assert tmux("source-file", str(ann.home / ".tmux.conf")).stderr == ""
    finally:
        outer("kill-server")
        tmux("kill-server")


def test_every_command_in_the_skills_and_rules_that_250_copied_is_one_of_3x(machine):
    """COPIES, in each agent's folder: an agent goes on reading them until they are refreshed. By 3.x's own parser."""
    ann = machine
    _ok(ann.sh(ann.bin / "collab", "skills", "install", "--agent", "claude-code", "--copy"))
    copied = sorted((ann.home / ".claude" / "skills").rglob("*.md")) + [ann.old / "src" / "collab" / "rules" / "COLLAB.md"]
    assert len(copied) > 12
    ann.installs(ann.three)
    listing = ann.sh(sys.executable, "-c", f"import sys, json; sys.path.insert(0, {str(ann.three / 'src')!r}); sys.path.insert(0, {str(ann.three / 'tests')!r})\n"
                     "import test_docs_match_cli as t; print(json.dumps({k: sorted(v) for k, v in t._subcommands().items()}))")
    known = {k: set(v) for k, v in json.loads(_ok(listing)).items()}
    import test_docs_match_cli as scan
    cited = [(p.name, cmd, re.findall(r"--?[a-z][\w-]*", tail)) for p in copied for line in p.read_text().splitlines()
             if not line.strip().startswith(("|", ">", "#")) for cmd, tail in scan.USAGE.findall(line.strip())]
    assert sum(bool(flags) for *_, flags in cited) > 20, "it found the commands"
    wrong = [(where, cmd, f) for where, cmd, flags in cited for f in flags if cmd not in known or f not in known[cmd]]
    assert wrong == []

    # AND THE REFRESH: a copy is replaced, by name, and is the skill of 3.x afterwards.
    _ok(ann.sh(ann.bin / "collab", "skills", "install", "--agent", "claude-code", "--force"))
    now = (ann.home / ".claude" / "skills" / "collab-join" / "SKILL.md").read_text()
    assert now == (ann.three / "src" / "collab" / "skills" / "collab-join" / "SKILL.md").read_text()


def test_no_command_of_250_and_no_flag_of_it_is_gone(trees):  # noqa: F811
    """A wake, a hook, a script of somebody's: collab cannot see what calls it, so all of it stays."""
    code = ("import json, test_docs_match_cli as t; print(json.dumps({k: sorted(v) for k, v in t._subcommands().items()}))")

    def of(tree):
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                              env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "PYTHONPATH": f"{tree / 'src'}:{tree / 'tests'}"})
        assert done.returncode == 0, done.stderr
        return {k: set(v) for k, v in json.loads(done.stdout).items()}
    was, now = of(trees.of("v2.5.0")), of(trees.three())
    assert {c for c in was if c not in now} == set()
    assert {c: sorted(was[c] - now[c]) for c in was if was[c] - now[c]} == {}
