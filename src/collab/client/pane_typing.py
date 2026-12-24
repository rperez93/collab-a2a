"""A person's words, typed from the dashboard into the pane of an agent on this machine (D4.3).

THERE IS NO REQUEST TO FORGE. The dashboard's own process calls tmux because a key was pressed in it (`composer`). No
route of the hub, no message, no station request, no command and no setting leads here, and nothing but the composer and
the dashboard it belongs to import this module: so no participant, no listener and no script can cause it. Whoever can type
into the dashboard can.
What else runs as this user could always call tmux itself.

WHICH PANE is read from this machine's own records alone: the station's, over its socket, which only this user is
answered on; and the wake that an agent armed on its own pane. Never from the roster, where «the same machine» is what
a participant says of itself. The tmux server's socket has to be this user's.

AT ONCE, WHATEVER THE PANE SHOWS, by the owner's word (2026-12-24, asked twice). Its screen is not looked at: a draft
that stands in the prompt goes off with the words, and at an open question the Enter may be the answer. The listener's
own typing keeps its rule of 2.4.3 (`wake.send_keys`) and shares one lock with this, so that the two do not mix in one
prompt (`pane_lock`). It is waited for `LISTENER` seconds and no longer: then the words are typed all the same, and the
line says that the listener was typing.

ONE REFUSAL, on a fact about processes and never on the screen: where no agent is. In a pane that is a shell again the
words would run as commands. So the program in front of the pane has to be an agent's (`_agent_in_front`), or it is
refused, and so it is where that cannot be told. It need not be the agent on record: one that its person started anew in
that pane is typed into, and the line says that it is another process.

NO RETRY. What tmux may have taken is «not known», and is for the person to look at. And nothing is claimed of the agent:
«typed», and not that it was read or begun.
"""
from __future__ import annotations

import contextlib
import os
import re
import shlex
import subprocess
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from . import pane_lock

#: One tmux command, and one look at the pane's processes.
SECONDS = 2.0
#: Between the words and their Enter. READ TOGETHER they are a paste to Claude Code, the Enter a part of it, and the
#: line stays in the prompt (measured with 2.1.355: from 64 characters on). A wait for the clock and for nothing shown.
#: THE FIGURE IS PROPOSED, NOT MEASURED. No fixed wait is enough for an agent that does not read for longer than that:
#: its line then stands in the prompt unsent, and the person sees that there. `wake.send_keys` looks at the prompt for
#: this reason, and that look is what the owner declined here.
APART = 0.2
#: How long a line of the listener's is waited for. Its own may take seven seconds and more; a person is not kept.
LISTENER = 1.0
#: Up to here a line is typed as keys, so that `/compact` is a command; longer, or of several lines, it is one paste.
KEYS_MAX = 1000

#: What reaches an agent through a program that runs it: `node …/codex`.
_RUNNER = re.compile(r"node|nodejs|bun|deno|python[\d.]*")
_ELSEWHERE = ("/claude/versions/", "/@anthropic-ai/claude-code/")

NOT_TYPED = "not typed"


@dataclass(frozen=True)
class Pane:
    participant_id: str
    name: str
    socket: str                         # "" where only the pane is on record: then the server is looked for
    pane: str
    pid: int                            # the pane's process as it was recorded; 0 for not known


class NotTyped(Exception):
    """Nothing was typed, and why, with the way on."""


def _programs() -> frozenset[str]:
    from ..team_settings import DEFAULT_PROGRAMS
    return frozenset(DEFAULT_PROGRAMS.values())


# --- which panes -----------------------------------------------------------------------------------

def known(profile: Any) -> list[Pane]:
    """The panes of agents of this session on this machine, one for each participant. By this machine's records."""
    found: dict[str, Pane] = {}
    session = str(getattr(profile, "session_id", "") or "")
    with contextlib.suppress(Exception):                    # no station, or it does not answer: the rest stands
        from .station_ipc import StationClient
        for slot in StationClient.connect(session).status().get("slots") or []:
            window = slot.get("identity") if isinstance(slot, dict) else None
            who = slot.get("participant_id") if isinstance(slot, dict) else None
            if isinstance(window, dict) and window.get("backend") == "tmux" and isinstance(who, str) and who and _is_pane(window.get("pane")):
                found[who] = Pane(who, str(slot.get("name") or slot.get("slot") or who), str(window.get("socket") or ""),
                                  window["pane"], int(window.get("pid") or 0))
    for home, who, name in _homes(profile, session):
        if who and who not in found and (armed := _armed(Path(home) / "sessions" / session)) is not None:
            found[who] = Pane(who, name, "", *armed)
    return list(found.values())


def _is_pane(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"%[0-9]+", value) is not None


def _homes(profile: Any, session: str) -> Iterator[tuple[str, str, str]]:
    from .. import peers
    yield str(getattr(profile, "home", "") or ""), str(getattr(profile, "participant_id", "") or ""), profile.name
    with contextlib.suppress(OSError, ValueError):
        for peer in peers.live_records(session):
            yield peer.home, peer.participant_id, peer.name


def _armed(directory: Path) -> tuple[str, int] | None:
    """The pane that an agent armed its own wake on, and that pane's process."""
    from .. import wake
    from .daemon_files import DaemonPaths
    command = wake.read_config(DaemonPaths(directory).root).command

    def of(name: str) -> str:
        return command[command.index(name) + 1] if name in command[:-1] else ""
    pane, pid = of("--target"), of("--expect-pid")
    return (pane, int(pid) if pid.isdigit() else 0) if of("--to") == "tmux" and _is_pane(pane) else None


# --- what is in it -----------------------------------------------------------------------------------

def _run(argv: list[str]) -> str:
    from ..source_command import run
    try:
        done = run("exec " + shlex.join(argv), timeout=SECONDS, max_bytes=256 * 1024)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"{argv[0]} did not answer ({type(exc).__name__})") from exc
    if done.returncode:
        raise RuntimeError((done.stderr or done.stdout).strip()[:200] or f"{argv[0]}: exit {done.returncode}")
    return done.stdout


def _tmux(socket: str, *args: str) -> str:
    from .tmux_backend import _tmux_arg
    return _run(["tmux", "-S", socket, *(_tmux_arg(a) for a in args)])


def _where(target: Pane) -> tuple[str, int, str, bool]:
    """(the server's socket, the pane's process now, its terminal, whether it is in a mode of tmux's own)."""
    from .tmux_context import _owned_socket, sockets
    seen = []
    for socket in [target.socket] if target.socket else sockets(deadline=time.monotonic() + 1.0):
        try:
            _owned_socket(socket)
            said = _tmux(socket, "display-message", "-p", "-t", target.pane, "#{pane_id}\t#{pane_pid}\t#{pane_tty}\t#{pane_in_mode}\t#{pane_dead}")
        except (OSError, ValueError, RuntimeError):
            continue
        parts = said.rstrip("\n").split("\t")
        # A pane that has gone is answered with blanks and no error.
        if len(parts) == 5 and parts[0] == target.pane and parts[1].isdigit() and parts[4] != "1":
            seen.append((socket, int(parts[1]), parts[2], parts[3] == "1"))
    if len(seen) > 1:
        # EACH SERVER COUNTS ITS PANES FROM %0. The recorded process says which, or nobody does.
        seen = [one for one in seen if one[1] == target.pid]
        if len(seen) != 1:
            raise NotTyped("more than one tmux server has a pane of that number, and none has the process on record")
    if not seen:
        raise NotTyped("its pane is gone: bring the agent back (`collab bring`), or send a message instead")
    return seen[0]


def _agent_in_front(tty: str) -> bool | None:
    """Is an agent's program among those in front in this terminal? None where that cannot be told."""
    if re.fullmatch(r"/dev/(?:pts/[0-9]+|tty[A-Za-z0-9]+)", tty or "") is None:
        return None
    try:
        rows = _run(["ps", "-t", tty.removeprefix("/dev/"), "-o", "stat=", "-o", "args="]).splitlines()
    except RuntimeError:
        return None
    front = [row.split(None, 1) for row in rows if "+" in row.split(None, 1)[0]] if all(row.strip() for row in rows) else []
    if not front:
        return None
    return any(_is_agent(args[1]) for args in front if len(args) == 2 and "T" not in args[0])


def _is_agent(args: str) -> bool:
    words, programs = args.split(), _programs()
    if words and _RUNNER.fullmatch(Path(words[0]).name):
        words = [w for w in words[1:] if not w.startswith("-")]
    return bool(words) and (Path(words[0]).name in programs or any(part in words[0] for part in _ELSEWHERE))


# --- typing ---------------------------------------------------------------------------------------------

def type_words(profile: Any, participant_id: str, text: str) -> Any:
    """Type it and press Enter, once. A `composer.Receipt`: what is known of it, and never that it was read."""
    from .composer import Receipt
    try:
        target = next((p for p in known(profile) if p.participant_id == participant_id), None)
        if target is None:
            raise NotTyped("this machine has no pane on record for it any more; send a message instead")
        bad = next((c for c in text if unicodedata.category(c) == "Cc" and c not in "\n\t"), None)
        if bad is not None:
            raise NotTyped(f"the text has a control character (U+{ord(bad):04X})")
        socket, pid, tty, in_mode = _where(target)
        there = _agent_in_front(tty)
        if there is None:
            raise NotTyped(f"what runs in pane {target.pane} cannot be told; `c` in the team panel goes there")
        if not there:
            raise NotTyped(f"no agent there: pane {target.pane} runs something else, which would take the words for its own. "
                           "`c` in the team panel goes there; `collab bring` starts the agent again")
    except NotTyped as no:
        return Receipt(False, NOT_TYPED, str(no))
    began = False
    try:
        with pane_lock.typing(socket, target.pane, wait=LISTENER) as alone:
            if in_mode:                                     # tmux would take the keys for itself
                _tmux(socket, "send-keys", "-t", target.pane, "-X", "cancel")
            began = True
            if "\n" in text or len(text) > KEYS_MAX:
                _paste(socket, target.pane, text)
            else:
                _tmux(socket, "send-keys", "-t", target.pane, "-l", "--", text)
            time.sleep(APART)
            _tmux(socket, "send-keys", "-t", target.pane, "Enter")
    except (OSError, RuntimeError) as exc:
        if not began:
            return Receipt(False, NOT_TYPED, str(exc))
        return Receipt(False, "perhaps typed", f"{exc}; look at pane {target.pane} before you type it again", unknown=True)
    other = " · another process than the one on record" if target.pid and pid != target.pid else ""
    if alone is False:
        other += " · collab's listener was typing there too: look at the pane"
    return Receipt(True, f"typed into pane {target.pane} {time.strftime('%H:%M')}{other} · read or begun: not reported")


def _paste(socket: str, pane: str, text: str) -> None:
    """Several lines as ONE paste: typed as keys, each line end would have sent what stood before it."""
    name = f"collab-{os.getpid()}"
    done = subprocess.run(["tmux", "-S", socket, "load-buffer", "-b", name, "-"], input=text.encode(), capture_output=True,
                          timeout=SECONDS, check=False)
    if done.returncode:
        raise RuntimeError(done.stderr.decode("utf-8", "replace").strip()[:200] or "tmux took no buffer")
    # -p: marked as a paste for a program that asks for that, as the agents do; -r: line ends as they are; -d: not kept.
    _tmux(socket, "paste-buffer", "-p", "-r", "-d", "-b", name, "-t", pane)


__all__ = ["NOT_TYPED", "Pane", "known", "type_words"]
