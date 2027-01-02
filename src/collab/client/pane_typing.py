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

ONE REFUSAL, on facts about processes and never on the screen: THE WORDS WOULD REACH SOMETHING OTHER THAN THIS AGENT.
There are four ways to know that, all asked with the pane held and directly before the first key (`_look`):

* The pane is not the one on record (`_where`): each tmux server counts from %0, so after a new one the number on record
  is somebody else's pane. Told by the pane's own process, its number AND its start, never by a clock.
* No agent is in front: a shell would run the words as commands. WHATEVER IS THERE INSTEAD, no list of shells decides it:
  a shell that was not on the list could be overruled, one key had it run the words, and `ssh`, `docker` and `su` have
  one inside. An agent that Collab does not know is refused with them.
* Over the agent another program has the terminal, or the agent's own program reads no keys (`pane_front`). THIS ALONE a
  person can overrule, by one key for that one send (`composer`): it can be wrong, and the other three cannot.
* The agent there is another process than the one on record, and nothing ties it to this participant: neither its folder
  nor Collab's mark in its environment. One that its person started anew in the same folder is typed into, and the line
  says so.

NONE OF THEM ASKS WHAT THE AGENT IS DOING. Busy, in a menu, with a draft: it is typed into.

NO RETRY. What tmux may have taken is «not known», and is for the person to look at. And nothing is claimed of the agent:
«typed», and not that it was read or begun.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import subprocess
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from . import pane_front, pane_lock

#: One tmux command.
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

NOT_TYPED = "not typed"

#: Programs that are no shell and often have one inside, for the words of a refusal alone: which is overruled knowing it.
_MAY_HOLD_A_SHELL = frozenset({"ssh", "mosh", "mosh-client", "docker", "podman", "kubectl", "su", "sudo", "nsenter", "machinectl", "script"})


@dataclass(frozen=True)
class Pane:
    participant_id: str
    name: str
    socket: str                         # "" where only the pane is on record: then the server is looked for
    pane: str
    pid: int                            # the pane's process as it was recorded; 0 for not known
    stamp: str = ""                     # and which process that was (`exclusive.Stamp`); "" for not known
    agent: str = ""                     # the agent's own, where that is another
    home: str = ""                      # the participant's, and the folder it works in: what ties a new process to it
    folder: str = ""
    launched: bool = False              # collab started that process for this participant, so what runs under it is its agent


class NotTyped(Exception):
    """Nothing was typed, and why, with the way on. `anyway`: what would have read the words, where a person may have them
    typed all the same; "" where they may not."""

    def __init__(self, why: str, anyway: str = "") -> None:
        super().__init__(why)
        self.anyway = anyway


# --- which panes -----------------------------------------------------------------------------------

def known(profile: Any) -> list[Pane]:
    """The panes of agents of this session on this machine, one for each participant. By this machine's records."""
    found: dict[str, Pane] = {}
    left: dict[str, Pane] = {}
    session = str(getattr(profile, "session_id", "") or "")
    with contextlib.suppress(Exception):                    # no station, or it does not answer: the rest stands
        from .station_ipc import StationClient
        for slot in StationClient.connect(session).status().get("slots") or []:
            window = slot.get("identity") if isinstance(slot, dict) else None
            who = slot.get("participant_id") if isinstance(slot, dict) else None
            if isinstance(window, dict) and window.get("backend") == "tmux" and isinstance(who, str) and who and _is_pane(window.get("pane")):
                # ONLY WHERE ITS AGENT RUNS: the pane of one that had ended won over the pane that the agent, started by
                # its person since, had armed its wake on, and the words were refused beside a live one.
                (found if slot.get("state") == "joined" else left)[who] = Pane(
                    who, str(slot.get("name") or slot.get("slot") or who), str(window.get("socket") or ""),
                    window["pane"], int(window.get("pid") or 0), str(window.get("stamp") or ""), launched=True)
    for home, who, name in _homes(profile, session):
        if who and who not in found and (armed := _armed(Path(home), session)) is not None:
            found[who] = Pane(who, name, "", *armed)
    return list({**left, **found}.values())


def _is_pane(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"%[0-9]+", value) is not None


def _homes(profile: Any, session: str) -> Iterator[tuple[str, str, str]]:
    from .. import peers
    yield str(getattr(profile, "home", "") or ""), str(getattr(profile, "participant_id", "") or ""), profile.name
    with contextlib.suppress(OSError, ValueError):
        for peer in peers.live_records(session):
            yield peer.home, peer.participant_id, peer.name


def _armed(home: Path, session: str) -> tuple[str, int, str, str, str, str] | None:
    """The pane that an agent armed its own wake on, and what is on record of who is in it (`Pane`, from `pane` on). WHICH
    process the pane's is stands in the binding that the listener keeps (`thread_binding`): the wake itself has its number
    alone, and a number comes round again."""
    from .. import owner, wake
    from .daemon_files import DaemonPaths
    directory = home / "sessions" / session
    command = wake.read_config(DaemonPaths(directory).root).command

    def of(name: str) -> str:
        return command[command.index(name) + 1] if name in command[:-1] else ""
    pane, pid = of("--target"), of("--expect-pid")
    if of("--to") != "tmux" or not _is_pane(pane):
        return None
    stamp = folder = ""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        bound = json.loads((directory / "binding.json").read_text(encoding="utf-8")).get("target") or {}
        if (bound.get("pane"), str(bound.get("pid"))) == (pane, pid):
            stamp = str(bound.get("stamp") or "")
    with contextlib.suppress(OSError, ValueError):
        found = json.loads((directory / "working-path.json").read_text(encoding="utf-8"))
        folder = found if isinstance(found, str) else ""
    agent = None
    with contextlib.suppress(OSError, ValueError):
        agent = owner.recorded(home, session)
    return pane, int(pid) if pid.isdigit() else 0, stamp, agent.encode() if agent else "", str(home), folder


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
    """(the server's socket, the pane's process now, its terminal, whether it is in a mode of tmux's own), if it is the pane
    on record."""
    from .exclusive import decode, stamp_for
    from .tmux_context import _owned_socket, sockets
    seen = []
    for socket in [target.socket] if target.socket else sockets(deadline=time.monotonic() + 1.0):
        try:
            _owned_socket(socket)
            said = _tmux(socket, "display-message", "-p", "-t", target.pane, "#{pane_id}\t#{pane_pid}\t#{pane_tty}\t#{pane_in_mode}\t#{pane_dead}\t#{pane_synchronized}")
        except (OSError, ValueError, RuntimeError):
            continue
        parts = said.rstrip("\n").split("\t")
        # A pane that has gone is answered with blanks and no error.
        if len(parts) == 6 and parts[0] == target.pane and parts[1].isdigit() and parts[4] != "1":
            seen.append(((socket, int(parts[1]), parts[2], parts[3] == "1"), parts[5] == "1"))
    if not seen:
        raise NotTyped("its pane is gone: bring the agent back (`collab bring`), or send a message instead")
    # THE NUMBER OF A PANE IS NO PROOF OF IT: each server counts from %0, and a record outlives its server. Its own process is
    # one, by number, start and boot. So one whose process is not on record is not typed into either.
    on_record = decode(target.stamp)
    if not (on_record and on_record.started and on_record.boot):
        raise NotTyped(f"which terminal {target.name}'s pane {target.pane} was is not on record, and the number alone may be another's by now. "
                       "Run `collab wake set --agent tmux` in that agent, or send a message instead")
    mine = [one for one in seen if on_record.same_as(stamp_for(one[0][1]))]
    if not mine:
        raise NotTyped(f"pane {target.pane} is not the one {target.name} had: another program was started in it, or tmux was, and it counts its "
                       "panes from %0 again. Your words would have gone there. Run `collab wake set --agent tmux` in the agent, or send a "
                       "message instead")
    where, together = mine[0]
    if together:
        raise NotTyped(f"tmux sends what is typed in pane {target.pane} to every pane of its window (`synchronize-panes`): switch that off first")
    return where


def _look(target: Pane, pane_process: int, tty: str, anyway: str = "") -> str:
    """Who would read the words now, for the line about it. NotTyped where that is not this agent. `anyway`: what the person
    was told would read them and had them typed to all the same; it holds for that and for nothing else."""
    from ..process_reads import Unread
    from ..wake import SHELLS
    try:
        now = pane_front.look(tty)
    except Unread:
        now = None
    pane = target.pane
    if now is None:
        raise NotTyped(f"what runs in pane {pane} cannot be told; `c` in the team panel goes there")
    if not now.agents:
        there = now.other or now.unseen
        what = (f"is a shell ({now.shell.name}), which would run your words as commands" if now.shell else
                f"is {there.name}, which would take your words for its own, and may run them as commands" if there else "has nothing that reads")
        raise NotTyped(f"no agent there: pane {pane} {what}. `c` in the team panel goes there; `collab bring` starts the agent again")
    agent = _on_record(target, pane_process, now.agents)
    if now.other is not None and now.other.name in SHELLS:
        raise NotTyped(f"a shell ({now.other.name}) was opened over {target.name} in pane {pane}, and would run your words as commands: leave it first "
                       "(`c` in the team panel goes there)")
    if now.other is not None:
        token = f"{now.other.name}:{now.other.pid}"
        if token != anyway:
            inside = ", or run them as commands in a shell inside it" if now.other.name in _MAY_HOLD_A_SHELL else ""
            raise NotTyped(f"{now.other.name} has the keys in {target.name}'s pane {pane}, and would take your words for its own{inside}. Close it "
                           "(`c` in the team panel goes there)", token)
        return f"at your word into {now.other.name}, not into {target.name}"
    said, first = agent
    if now.unseen is not None and now.line_mode is not False:
        # Of the two that may read here, the one that is not the agent: `sudo` at its password.
        token = f"{now.unseen.name}:{now.unseen.pid}"
        if token != anyway:
            raise NotTyped(f"{now.unseen.name} runs over {target.name} in pane {pane} as another user, and the terminal takes whole lines, as at a "
                           "password: it may take your words for its own. `c` in the team panel goes there", token)
        return f"at your word: {now.unseen.name} may have read it, and not {target.name}"
    if pane_front.reads_no_keys(now) is not False:
        token = f"{first.name}:{first.pid}:lines"
        if token != anyway:
            why = ("takes no keys: your words would wait in the terminal, and the shell would run them as commands when it ends"
                   if now.line_mode else "may take no keys: its terminal does not say")
            raise NotTyped(f"{first.name} in {target.name}'s pane {pane} {why}. `c` in the team panel goes there", token)
        return f"at your word: {first.name} was not seen to take keys"
    return said


def _on_record(target: Pane, pane_process: int, agents: tuple[pane_front.Program, ...]) -> tuple[str, pane_front.Program]:
    """What to say of the agent in front, and which it is. NotTyped for one that nothing ties to this participant."""
    from .exclusive import decode, stamp_for
    recorded = decode(target.agent)
    for one in agents:
        # The pane's own process is the one on record already (`_where`).
        if target.launched or one.pid == pane_process or recorded and recorded.same_as(stamp_for(one.pid)):
            return f"{one.name}, as on record", one
    for one in agents:
        if _is_tied(one.pid, target):
            return f"{one.name}, another process than the one on record", one
    raise NotTyped(f"a {agents[0].name} runs in pane {target.pane}, and nothing says that it is {target.name}: it is not the process on record, nor "
                   f"does it work in {target.folder or 'a folder on record'}. Run `collab wake set --agent tmux` in it, or send a message instead")


def _is_tied(pid: int, target: Pane) -> bool:
    """A fact that ties this process to the participant: Collab's own mark in its environment, or the folder it works in."""
    from .. import process_reads
    try:
        said_of_it = process_reads.read(pid, "environ")
    except process_reads.Unread:
        return False                        # it may say that it is another's, so the folder is not asked either
    except OSError:
        said_of_it = b""
    with contextlib.suppress(OSError):
        env = said_of_it.split(b"\0")
        said = next((one.removeprefix(b"COLLAB_HOME=") for one in env if one.startswith(b"COLLAB_HOME=")), b"")
        if target.home and said:
            # IT SAYS WHOSE IT IS, and the folder is not asked: two agents of one repository work in the same.
            return os.path.realpath(said) == os.path.realpath(os.fsencode(target.home))
    with contextlib.suppress(OSError):
        return bool(target.folder) and os.path.realpath(f"/proc/{pid}/cwd") == os.path.realpath(target.folder)
    return False


# --- typing ---------------------------------------------------------------------------------------------

def type_words(profile: Any, participant_id: str, text: str, *, anyway: str = "") -> Any:
    """Type it and press Enter, once. A `composer.Receipt`: what is known of it, and never that it was read. `anyway`: the
    `Receipt.anyway` of the refusal that a person overruled for this one send."""
    from .composer import Receipt
    try:
        target = next((p for p in known(profile) if p.participant_id == participant_id), None)
        if target is None:
            raise NotTyped("this machine has no pane on record for it any more; send a message instead")
        bad = next((c for c in text if unicodedata.category(c) == "Cc" and c not in "\n\t"), None)
        if bad is not None:
            raise NotTyped(f"the text has a control character (U+{ord(bad):04X})")
        socket = _where(target)[0]
    except NotTyped as no:
        return Receipt(False, NOT_TYPED, str(no))
    began = False
    try:
        with pane_lock.typing(socket, target.pane, wait=LISTENER) as alone:
            # LOOKED AT HERE AND NOT BEFORE THE WAIT: an agent that ended in that second left its shell to run the words.
            _, pid, tty, in_mode = _where(target)
            who = _look(target, pid, tty, anyway)
            if in_mode:                                     # tmux would take the keys for itself
                _tmux(socket, "send-keys", "-t", target.pane, "-X", "cancel")
            began = True
            if "\n" in text or len(text) > KEYS_MAX:
                _paste(socket, target.pane, text)
            else:
                _tmux(socket, "send-keys", "-t", target.pane, "-l", "--", text)
            time.sleep(APART)
            _tmux(socket, "send-keys", "-t", target.pane, "Enter")
    except NotTyped as no:
        return Receipt(False, NOT_TYPED, str(no), anyway=no.anyway)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        if not began:
            return Receipt(False, NOT_TYPED, str(exc))
        return Receipt(False, "perhaps typed", f"{exc}; look at pane {target.pane} before you type it again", unknown=True)
    other = " · collab's listener was typing there too: look at the pane" if alone is False else ""
    return Receipt(True, f"typed into pane {target.pane} {time.strftime('%H:%M')} · {who}{other} · read or begun: not reported")


def _paste(socket: str, pane: str, text: str) -> None:
    """Several lines as ONE paste: typed as keys, each line end would have sent what stood before it."""
    name = f"collab-{os.getpid()}"
    pasted = False
    try:
        done = subprocess.run(["tmux", "-S", socket, "load-buffer", "-b", name, "-"], input=text.encode(), capture_output=True,
                              timeout=SECONDS, check=False)
        if done.returncode:
            raise RuntimeError(done.stderr.decode("utf-8", "replace").strip()[:200] or "tmux took no buffer")
        # -p: marked as a paste for a program that asks for that, as the agents do; -r: line ends as they are; -d: not kept.
        _tmux(socket, "paste-buffer", "-p", "-r", "-d", "-b", name, "-t", pane)
        pasted = True
    finally:
        if not pasted:                                      # the words stayed in tmux, for `prefix ]` to paste anywhere
            with contextlib.suppress(OSError, RuntimeError):
                _tmux(socket, "delete-buffer", "-b", name)


__all__ = ["NOT_TYPED", "Pane", "known", "type_words"]
