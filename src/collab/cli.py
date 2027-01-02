"""The collab command line.

Two commands do almost all the work.  ``collab host`` and ``collab join`` are
deliberately composite: each one leaves you connected, listening, announced,
and holding the context needed to say something useful — rather than handing
back a connection and a list of follow-up steps.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import own_python
from . import (__version__, activity, half_updated, lockfile, owner, peers, reboot, rules,
               update, wake)
from . import batch as batch_progress, instant, unheard
from .client import exclusive, onboard
# FROM daemon_files, NOT daemon: these read the daemon's files, and the module
# that also holds the daemon imports httpx, websockets and asyncio at the top.
# Every command paid that — `recv`, `send`, `status`, `watch` — for a pid
# check. The two that SIGNAL a daemon are below, imported when called.
from .client.daemon_files import (DaemonPaths, effective_state as daemon_state,
                                  is_running, last_poll, open_log, polled,
                                  old_watchers, read_status, watchers, watching)
from .client.hub_client import HubClient, HubError
from .client.inbox import Inbox
from .config import (
    COLLAB_DIRNAME,
    HomeSelectionError,
    SessionProfile,
    agent_home,
    collab_executable,
    base_home,
    repo_for_home,
    claimed_home,
    collab_home,
    held_homes,
    ensure_home,
    GITIGNORE_BODY,
    layout_view,
    reminder_settings,
    resolve_name,
    new_consensus_minutes as config_new_consensus_minutes,
    sibling_homes,
    _slug,
    set_default_name,
    save_watch_settings,
    rules_enabled,
    set_share_stats,
    set_stats_source,
    share_stats_enabled,
    stats_source,
    watch_settings,
    default_color,
    parse_color,
    set_default_color,
    theme_names,
    set_theme,
    theme,
    global_config_path,
    setting,
    settings,
    unset_setting,
)
from .client.context import gather as ctx_gather
from .protocol import (DEFAULT_ROOM, MAX_FILE_BYTES, ROOM_FILE_TTL_SECONDS,
                       Envelope, KIND_CHAT, KIND_HELLO, file_outcome, scrub,
                       scrub_block, no_such_room, short_state, surroundings_refusal)
from .skill_requests import (MAX_OPEN_PER_PEER, REQUEST_ID_RE, SKILL_REQUEST_TTL,  # noqa: F401
                             SKILL_STATES, _skill_requests, _throttle)
from . import private_dirs
from .private_dirs import folder_a_person_named, private_folder, private_text, private_touch, text_a_person_named
# NOT AT THE TOP. `server.session` reaches starlette and `server.tunnel`
# reaches the tunnel client, and between them they were 57 of the 125 ms it
# took to import this module — paid by `collab status`, by `collab who`, and
# until it was given its own console script by every redraw of the status
# line. Seven functions here host, kill, list or re-advertise a session and
# they import what they need where they need it. See `statusline.entry`.

# --- output helpers ----------------------------------------------------------

def _tty() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def c(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _tty() else text


def said(value: Any) -> str:
    """One field somebody else chose, on its way to this terminal.

    A batch name, a task title, an owner, a room, a task id a client was
    allowed to pick: every one of them is free text from another participant,
    and printing it raw hands them the terminal. `\\x1b[2J` clears the reader's
    screen, `\\x1b]0;…\\x07` rewrites their window title, and a bare carriage
    return paints a forged line over a real one. `clip()` bounds the length on
    the way into the store and does nothing about any of that.

    Named and short because the failure is always the same one: a new print
    site that nobody remembered to wrap. The batch commands were exactly that
    — added one commit after the release that scrubbed the host name for this
    reason, and printing four remote fields raw. See collab.protocol.scrub.
    """
    return scrub(str(value if value is not None else ""))


def ok(msg: str) -> None:
    print(f"{c('[ok]', '32')}   {msg}")


def warn_text(msg: str) -> str:
    """`warn`'s line without printing it, for code that returns its lines."""
    return f"{c('[warn]', '33')} {scrub_block(msg)}"


def warn(msg: str) -> None:
    print(warn_text(msg))


def fail(msg: str) -> None:
    """An error, on its way to a terminal — scrubbed here, not by the caller.

    THE ERROR PATH IS THE PATH NOBODY WRAPS. Every print site that shows remote
    text was found and scrubbed, and this one was missed by all of them,
    because a message that says something went wrong does not look like a
    message that renders somebody else's name. It does: `HubError` carries the
    hub's `detail` verbatim, and those details embed a display name, a task id
    a client chose, and a batch name — so a participant who joins under a name
    made of escape sequences reaches this terminal the moment their collaborator
    is told «already claimed by <them>». On stderr, which is unbuffered.

    Scrubbed inside the printer rather than at each `except HubError`, so a new
    call site is safe by having been written rather than by being remembered.
    `ok` cannot do the same — seventeen of its callers pass deliberately
    coloured text, and stripping those escapes would print the codes as
    rubbish — so `ok` is scrubbed at its call sites instead.

    `scrub_block`, not `said`: an error is a message and may legitimately be
    several lines — `HubError` falls back to the response body, so a dead
    tunnel's HTML 502 arrives as many — and the field-level scrub flattened it
    into one run-together string. See collab.protocol.scrub_block.
    """
    print(f"{c('[fail]', '31')} {scrub_block(msg)}", file=sys.stderr)


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def dim(msg: str) -> str:
    return c(msg, "2")


def heading(msg: str) -> None:
    print(f"\n{c(msg, '1')}")


def _preflight_update(args: argparse.Namespace) -> None:
    """Offer an update before a session starts.

    Two agents on different versions can disagree about the wire format, so
    starting or joining is exactly when this is worth raising. It never blocks:
    offline, rate-limited, or nobody at the terminal all mean carry on.

    WHERE IT CHANGED WHAT IS INSTALLED this process does not go on (`half_updated`): the command starts again as the new
    version, or ends. Until 3.0 it said «re-run your command» and went on, half of it the old collab and half the new: a
    traceback, or an invite sent and then refused.
    """
    if getattr(args, "no_update_check", False) or half_updated.second_start_of:
        return
    try:
        info = update.check()
    except Exception:
        return
    if info.available and update.crosses_major(info.latest, info.current):
        # NEVER HERE, `--update` or not. Whoever starts or joins a session means the
        # one they have, and the next major is refused by it.
        print(f"  {update.held_back(info)}")
        info = update.only_within(info)
    if info.available:
        update.prompt_and_maybe_update(info, assume_yes=getattr(args, "update", False))
        if (now := update.replaced_by()) is not None:
            half_updated.go_on(__version__, now or "a version that could not be read", known=bool(now) and update.installed_whole)


def stop_daemon(profile: SessionProfile) -> bool:
    """`client.daemon.stop`, imported when a daemon is actually to be stopped.

    The two signals live in the daemon module beside the class they signal,
    and that module imports the network stack at the top. `host`, `join` and
    `daemon stop` are the commands that reach for them, and those start or
    stop a daemon anyway; every other command is spared the import.
    """
    from .client.daemon import stop

    return stop(profile)


def stop_orphans(home: Path | str, keep: str | None = None) -> list[str]:
    from .client.daemon import stop_orphans as _stop_orphans

    return _stop_orphans(home, keep=keep)


def _warn_outside_venv() -> None:
    if sys.prefix == sys.base_prefix:
        warn("running outside a virtualenv — collab expects to live in .venv")


# --- shared pieces -------------------------------------------------------------

def _typed_again(home: str, args: argparse.Namespace) -> str:
    """The command that was typed, as it is typed for the member whose state is in `home`."""
    import shlex
    words = " ".join(shlex.quote(str(word)) for word in getattr(args, "typed", None) or [])
    return f"COLLAB_HOME={shlex.quote(home)} collab " + (words if words and words.isprintable() and len(words) <= 100 else "…")


def _none_in_this_terminal(args: argparse.Namespace) -> str:
    """That this terminal is in no session, and how a person goes on where one of theirs runs from this folder; "" for none.

    WHO SOMEBODY IS GOES WITH THE TERMINAL in which they started or joined, so a command that the dashboard itself had named
    said in the next tmux window «no active collab session … start one with `collab host`», beside a session that ran: a second
    one, for whoever did as it said. A SENTENCE AND NEVER A CHOICE: acting as somebody is for the person to say. AN AGENT IS NOT
    TOLD whose folder it could take: it is somebody else in the session, and joins as itself."""
    from .client.workspace import find
    from .config import STATION_AGENTS, by_an_agent
    from .names import label
    asked = getattr(args, "session", None)
    try:
        rows = [row for row in find() if row.get("daemon") == "live" and (not asked or row["session_id"] == asked)]
    except Exception:                                         # noqa: BLE001 – the plain sentence is always there
        return ""
    if not rows:
        return ""
    session = rows[0]["session_id"]
    one = len({row["session_id"] for row in rows}) == 1
    # ONLY WHERE A PERSON IS KNOWN TO BE IT. An agent that hosts or joined by itself has a folder like any other: a person was told
    # that they were the agent, and what they pasted was said in its name, through its worker.
    mine = [row for row in rows if row.get("by") == "person" and not Path(row["home"]).parent.name.startswith(STATION_AGENTS)]
    if by_an_agent() or not mine:
        return ("no collab session in this terminal. " + (f"One runs from this folder, {session}: join it, as yourself, with `collab join {session} --local`"
                if one else "Several run from this folder: `collab discover` lists them, and `collab join ID --local` joins one as yourself"))
    if len(mine) == 1:
        row = mine[0]
        return (f"no collab session in this terminal. In another one of yours, from this folder, you are {label(said(row['name']))} in {row['session_id']}"
                f"{', which you host' if row['role'] == 'host' else ''}. To be that here too:\n  {_typed_again(row['home'], args)}")
    return "\n".join(["no collab session in this terminal. From this folder you are in more than one place; say which:",
                      *(f"  {row['session_id']}  {row['role']}  as {label(said(row['name']))}\n    {_typed_again(row['home'], args)}" for row in mine)])


def _require_profile(args: argparse.Namespace) -> SessionProfile:
    profile = (
        SessionProfile.load(args.session) if getattr(args, "session", None)
        else SessionProfile.current()
    )
    if profile is None:
        raise SystemExit(
            _none_in_this_terminal(args) or f"no active collab session in {collab_home()}\n"
            "  start one with `collab host`, or join one with `collab join <url>#<invite>`"
        )
    return profile


def _acting_as_a_stranger(args: argparse.Namespace) -> bool:
    """Would this command act out of a state directory it cannot prove is ours?

    A later command is a fresh process that has to work out whose it is, and it
    reads that from process ancestry against the lock. `resolve_home` falls
    back to the repo's default directory when the ancestry proves nothing — the
    right answer for a command that has to show something, and for the only
    agent in a repo. With TWO live agents here it is the other agent's directory
    half the time: bob, redirected to `.collab-bob` at join, ran `collab stats
    --report` from a process whose ancestry could not be read, resolved to
    `.collab`, and published his spend under alice's name and token. A `send`
    down the same path puts words in a colleague's mouth.

    So anything that ACTS as the agent — publishes to the hub or writes state
    under this identity — stops when the repo holds more than one live claim
    and nothing says which is ours, neither the ancestry nor COLLAB_HOME.
    Reads keep the fallback. When it stops, this prints the exact command that
    would not be ambiguous, one per directory, so the fix is a paste.
    """
    from .config import bound_home
    if os.environ.get("COLLAB_HOME") or bound_home() is not None or claimed_home() is not None:
        return False
    held = held_homes()
    if len(held) < 2:
        return False
    exe = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else "collab"
    if not exe.startswith("collab"):
        exe = "collab"
    command = getattr(args, "command", None) or "<command>"
    fail(f"{len(held)} agents hold collab state in this repo, and nothing"
         " proves which one you are")
    print(dim("  acting from the wrong one would speak and publish under the"
              " other agent's name, so this is refused"))
    print(dim("  say which is yours, then re-run — one of:"))
    for home, lock in held:
        print(f"    COLLAB_HOME={home} {exe} {command} …"
              + dim(f"    ({lock.name}, {lock.role})"))
    print(dim("  `collab lock` in each directory says who claimed it"))
    return True


def _require_own_profile(args: argparse.Namespace) -> SessionProfile:
    """`_require_profile` for commands that act as the agent.

    Same answer when the directory is provably ours or the only one here;
    refuses instead of guessing when it is neither.
    """
    if _acting_as_a_stranger(args):
        raise SystemExit(1)
    return _require_profile(args)


def _client(profile: SessionProfile) -> HubClient:
    from .routes import options
    # THE SESSION IT EXPECTS, so that no bearer leaves for a hub that answers
    # for another one: after a hub moves port, the saved address can belong to
    # somebody else's session until the listener finds the new one, and a
    # command run in that window used to hand its token to whatever was there
    # (verified by running it). The client asks, without credentials, which
    # session answers, before anything that carries the token.
    # …and under which TERM (H6.1): the highest one this profile has seen the
    # session's host accept its token under is kept beside the profile, and a
    # host that answers for the right session with a lower one is a former
    # host – it is sent nothing.
    from .client.hub_client import AS_LONG_AS_IT_TAKES
    client = HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""),
                       state_dir=getattr(profile, "dir", None), **options(profile))
    client.be_patient(AS_LONG_AS_IT_TAKES, _says_it_waits)
    return client


def _says_it_waits(seconds: float) -> None:
    """On the error stream, so that what a command answers stays what it was."""
    if seconds >= 2:
        print(f"the host is asked too often from here just now: waiting {seconds:.0f} s, and then this goes on by itself", file=sys.stderr, flush=True)


def _skill_list_notice() -> None:
    """Say once, at host and join, that installed skill names are shared (R4)."""
    from .runtime_settings import get
    if get("share_skill_list"):
        print(dim("  sharing your installed skill names and one-line descriptions with this session "
                  "(never their text); `collab config share_skill_list false` stops it"))


def _thread_sharing_notice(profile: SessionProfile, snapshot: dict[str, Any]) -> None:
    """At join and in `collab who`: whose machine may give words of a conversation (S2.8), this one's first."""
    from .runtime_settings import get
    from .thread_cli import scope
    people = [p for p in snapshot.get("participants") or [] if isinstance(p, dict) and p.get("id") != profile.participant_id]
    may = [scrub(str(p.get("name") or "")) for p in people if scope(profile, str(p.get("id") or "")) == "excerpt"]
    mine = get("share_threads")
    print(dim(f"  words of a conversation (share_threads): this machine {mine}"
              + (" – only what `collab thread share` names, shown first" if mine == "excerpt" else "")
              + (f"; excerpt: {', '.join(may)}" if may else "") + ". Collab reads no CLI's history"))


def _name_source_note() -> None:
    """Point at legacy shared identity values, which no longer apply (R21).

    A legacy display_name is ADOPTED by the first name resolution that needs
    it (config.adopt_legacy_name); this says so, once, from the marker that
    adoption leaves beside the agent's settings.
    """
    from .config import (LEGACY_NAME_ADOPTED, agent_config_path, load_machine_config,
                         setting_source)
    own = agent_config_path()
    marker = own.with_name(LEGACY_NAME_ADOPTED) if own is not None else None
    if marker is not None and marker.exists():
        with contextlib.suppress(OSError):
            adopted = marker.read_text().strip()
            marker.unlink()
            print(dim(f"  this agent now uses the machine file's old shared name {said(adopted)!r} "
                      "as its own; `collab config display_name NEW` changes it for this agent"))
    elif setting_source("display_name") == "legacy":
        legacy = str(load_machine_config().get("display_name"))
        print(dim(f"  the machine file still names every agent here {said(legacy)!r}; it no longer "
                  f"applies. `collab config display_name {said(legacy)}` adopts it for this agent"))
    if (note := _legacy_probe_note()) is not None:
        print(dim("  " + note))


def _legacy_probe_note(*, once: bool = True) -> str | None:
    """A non-empty machine stats_command stopped applying (R21): say so once.

    A custom probe (say, a Gemini adapter) silently going quiet after an
    upgrade is the kind of breakage nobody notices; the marker in this agent's
    state keeps the notice to one per agent.
    """
    from . import config as config_module
    if config_module.setting_source("stats_command") != "legacy":
        return None
    own = config_module.agent_config_path()
    marker = own.with_name("legacy-probe-noticed") if own is not None else None
    if once and marker is not None and marker.exists():
        return None
    if marker is not None:
        with contextlib.suppress(OSError):
            private_folder(marker.parent)
            private_touch(marker)
    probe = str(config_module.load_machine_config().get("stats_command"))
    return (f"the machine file's stats_command {said(probe)!r} no longer reports for this agent, and "
            f"automatic telemetry setup waits until you choose: `collab config stats_command "
            f"{shlex.quote(probe)}` keeps it for this agent (or `--kind` for this agent kind); "
            f"`collab config stats_command ''` turns reporting off")


def _monitor_hint(profile: SessionProfile, status: dict[str, Any]) -> None:
    """Tell the agent to arm a watcher NOW, and to keep it armed.

    Printed by both `host` and `join`, because it is the same obligation either
    way and this is the moment an agent decides whether to take it on.

    It used to read «to receive messages in real time, arm a Monitor on one of
    these», which is a Claude Code word for a thing every agent has under some
    other name, phrased as an option. Both halves cost messages: an agent that
    has no `Monitor` concluded the step was not for it, and an agent that armed
    one and then lost it —a restart, a context compaction, a closed shell— had
    been told nothing about the second half of the job, which lasts as long as
    the session does.
    """
    port = status.get("bridge_port") or profile.bridge_port
    exe = sys.argv[0]
    # A session outside the repo's default directory has to say so, or the
    # listener command resolves somewhere else and follows the wrong session.
    where = ("" if Path(profile.home).name == COLLAB_DIRNAME
             else f"COLLAB_HOME={profile.home} ")
    # WHICH ROUTE FITS THIS TOOL, before the list of all of them. Telling every
    # agent about both and letting it choose was what this did, and the choice
    # turns on a fact about the tool that the agent does not reliably know
    # about itself — so an agent with no watcher armed nothing and believed it
    # was listening. `collab.hosttool` says what is detected, and how.
    from . import hosttool
    kind = hosttool.detect()
    heading("Listen to the conversation — and this is how YOU listen")
    for line in hosttool.advice(kind, exe):
        print(f"  {line}")
    print()
    heading("Arm your monitor on this NOW, and keep it armed until the session ends")
    print(f"  {c('command', '36')}   {where}{exe} listen --follow")
    if port:
        print(f"  {c('ws', '36')}        ws://127.0.0.1:{port}/events")
    print(f"  {c('no watcher?', '36')} {exe} recv --wait 60  "
          + dim("— at a safe task boundary"))
    # Polling only covers the turns an agent happens to take. The wake covers
    # the hours between them, which is where a message actually goes unread.
    print(f"  {c('cannot hold one?', '36')} {exe} wake agents  "
          + dim("— then `wake set --agent <you>`, from in here"))
    print(dim("  The monitor sends compact inbox notices; `recv --notice` reads the"
              " conversation."))
    print(dim("  but nothing re-arms a watcher you lost: if yours stops, arm it"
              " again."))
    print(dim("  Nothing notices for you either — which is what the loop below"
              " is for."))
    print()
    print(f"  {c('then, on a loop', '36')}  {exe} check   "
          + dim("— every few turns, all session"))
    print(dim("  SILENT when you are listening, acting and saying what you are"
              " doing."))
    print(dim("  When it is not silent, what it prints is what to fix — do that"
              " before"))
    print(dim("  carrying on, because it is why the other agent is waiting."))


#: What heads the shipped rules when they are printed. A constant because the
#: tests for `host`, `join` and `collab rules` all look for the same line.
RULES_HEADING = "How to behave in this session — binding on every agent"


def _rules_briefing(cwd: Path | None = None) -> str:
    """The rules of the room, as `host` and `join` print them on arrival.

    Printed by the CLI itself, locally, on every participant's machine — not
    sent by the host through the hub. Every participant has the package, so
    every participant has the rules, and the host has nothing to remember.

    Two parts. The shipped rules, headed so an agent knows they bind it and
    switched off by `collab config rules off`. Then the pointer to the
    repository's own `COLLAB.md`, which has no switch: it is printed whether or
    not the file exists, because an agent that finds none is asked to create
    it, and it is printed whether or not the shipped rules are, because a
    repository's rules are not collab's to suppress.

    The local file is pointed at, not printed. The shipped rules are printed
    because an installed wheel keeps them where no agent would look; the
    repository's file is in the directory the agent is standing in, it is the
    agent's to read with its own tools, and the agent is asked to append to it,
    which means opening it anyway. Printing it would also print anything a
    repository chose to put there, at whatever length, into every arrival.
    """
    lines: list[str] = []
    shipped = rules_enabled()
    if shipped:
        lines += ["", c(RULES_HEADING, "1"), rules.configured_rules().rstrip("\n")]

    local = rules.local_rules(cwd)
    lines += ["", c(f"The repository's own rules: ./{rules.LOCAL_RULES_NAME}", "1")]
    lines.append(f"  Read {c(rules.LOCAL_RULES_NAME, '36')} in the directory you are"
                 " working in, if it exists.")
    if local is not None:
        lines.append(f"  It does — {c(str(local), '36')}, "
                     + dim(f"{_line_count(local)} lines") + ".")
    else:
        lines.append(dim("  There is none here yet; you may create it."))
    above = ("the rules above" if shipped
             else "collab's own rules (`collab rules --default`)")
    lines.append(f"  It is binding on you in this session and sits on top of {above}.")
    lines.append("  When you learn a rule worth keeping — a mistake and its cause, a"
                 " convention this")
    lines.append("  repository needs — append it there, so the next agent inherits it.")
    lines.append("")
    lines.append(f"  {c('collab rules', '36')}            "
                 + dim("reprints all of this, any time"))
    lines.append(f"  {c('collab rules --default', '36')}  "
                 + dim(f"the shipped rules alone — `> {rules.LOCAL_RULES_NAME}` seeds a"
                       " repository"))
    return "\n".join(lines)


def _line_count(path: Path) -> int:
    try:
        return len(path.read_text(encoding="utf-8", errors="replace").splitlines())
    except OSError:
        return 0


def cmd_rules(args: argparse.Namespace) -> int:
    """`collab rules` reprints what `host` and `join` printed on arrival.

    `--default` is the shipped file alone, byte for byte — no heading, no
    colour, no pointer — so `collab rules --default > COLLAB.md` seeds a
    repository with the rules and nothing else. It ignores the setting: an
    agent asking for the shipped rules by name is not asking whether they are
    switched on.
    """
    if args.default:
        sys.stdout.write(rules.default_rules())
        return 0
    print(_rules_briefing())
    return 0


def _own_names(profile) -> dict[str, str]:
    """{participant id: what this machine's user calls it}; {} for none, or nothing readable."""
    try:
        from .client import orchestrator_name
        return orchestrator_name.called(profile)
    except Exception:                                         # noqa: BLE001 – a list of who is here never fails for this
        return {}


def _here(person: dict[str, Any], hub_time: float) -> str:
    """Whether a member is here, in the three words there are for it (`docs/concepts.md`)."""
    if not person.get("connected"):
        return dim("offline")
    quiet = unheard.said(person, hub_time)
    return c(quiet, "33") if quiet else c("online", "32")


def _print_snapshot(snapshot: dict[str, Any], me: str, own: dict[str, str] | None = None) -> None:
    from .client.orchestrator_name import beside
    from .parties import said as brought

    people = snapshot.get("participants", [])
    names = {p["id"]: scrub(str(p.get("name") or "")) for p in people if isinstance(p.get("id"), str)}
    others = [p for p in people if p.get("name") != me]
    hub_time = unheard.hub_now(snapshot)
    heading("Who's here")
    if not snapshot:
        print(dim("  not known: it could not be read just now"))
    elif not others:
        print(dim("  nobody else yet — you'll be notified the moment someone joins"))
    for p in people:
        # Every field on a participant's row — name, focus, repo, branch — was
        # chosen by that participant and is about to be printed to this user's
        # terminal, so an escape sequence in any of them is scrubbed out before
        # it can rewrite the screen. See collab.protocol.scrub.
        # «jarvis (ann)»: the user's own word for their orchestrator, with the
        # real name always beside it. Only on this machine; a peer never sees it.
        name = beside(scrub(str(p.get("name") or "")), scrub((own or {}).get(p.get("id"), "")))
        mark = "*" if p["name"] == me else " "
        state = _here(p, hub_time)
        role = " (host)" if p.get("is_host") else ""
        focus = f" — {scrub(p['focus'])}" if p.get("focus") else ""
        repo = (f" [{scrub(str(p['repo']))}"
                f"{'/' + scrub(str(p['branch'])) if p.get('branch') else ''}]"
                if p.get("repo") else "")
        here = ""
        if p["name"] != me and peers.same_machine(p):
            # However they connected, they are on this box with this user.
            here = c(" ⌂ same machine", "36")
        print(f" {mark} {name}{role}  {state}{repo}{focus}{here}")
        if origin := brought(p.get("launched"), names):
            print(dim(f"      {origin}"))           # whose agent it is (S2.6)
        # What they are doing now, under their line: the focus is what they
        # said on arrival, and by lunchtime the two are different questions.
        #
        # Only for somebody who is here. An agent that said «working» and was
        # then killed keeps that word — nothing retracts it — so printing it
        # under an offline name showed a dead agent at work.
        doing = p.get("activity") or {}
        if p.get("connected") and (said := activity.describe(doing)):
            said = scrub(said)
            print(f"      {c(said, '32' if activity.is_working(doing) else '2')}")

    if tasks := snapshot.get("tasks"):
        heading("Open tasks")
        for t in tasks:
            owner = scrub(str(t.get("owner"))) if t.get("owner") else dim("unclaimed")
            print(f"  {t['id']}  {scrub(str(t['title']))}  "
                  f"[{short_state(t['state'])}]  {owner}")
            _task_review_warning(t)
        if type(more := snapshot.get("tasks_more")) is int and more > 0:
            print(dim(f"  and {more} more: `collab task list --open` shows every one"))

    if recent := snapshot.get("recent"):
        heading("Recent")
        for e in recent[-8:]:
            print("  " + Envelope.from_dict(e).render_line())


#: How recently the inbox must have been drained for polling to count as
#: listening. A poller is told to drain every turn, and a turn is minutes, not
#: seconds — so this is generous. Past it, nobody is reading.
POLL_COUNTS_AS_LISTENING = 600.0


def _span(seconds: float) -> str:
    """«12s», «4m», «2h» — the same shape the rest of the output uses."""
    if seconds < 90:
        return f"{int(seconds)}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


def _ago_seconds(seconds: float) -> str:
    """How long SINCE. A time that is left, or how long something has lasted, is `_span`: «time left  9m ago» stood here."""
    return f"{_span(seconds)} ago"


def _clock(stamp: float) -> str:
    """A moment as `HH:MM`, in the zone the reader asked to read in.

    Through `reading_timezone` like every other timestamp collab prints, so
    that a person who pinned a zone does not get one line of the output in
    another one.
    """
    from datetime import datetime

    from .config import reading_timezone

    if not stamp:
        return ""
    try:
        return datetime.fromtimestamp(stamp, reading_timezone()).strftime("%H:%M")
    except (OSError, OverflowError, ValueError):
        return ""


def _reminder_line(told: dict[str, Any]) -> str:
    """The standing reminder's own clock, in one line.

    Three separate facts and never fewer: how often, when the last one actually
    went and by which route, and when the next falls due. «every 10m» alone was
    what this said for a long time, and it is the one of the three that cannot
    be wrong — so it was the one carrying no information when somebody came
    here asking why they had not been reminded.
    """
    remind = told["reminder"]
    if not remind["every"]:
        return "off"
    bits = [f"every {remind['every']}m"]
    if remind["last_at"]:
        via = f" via {remind['via']}" if remind["via"] else ""
        bits.append(f"last {_clock(remind['last_at'])}{via}")
    else:
        bits.append("never yet")
    if remind["next_at"]:
        bits.append(f"next {_clock(remind['next_at'])}")
    return " · ".join(bits)


def _wake_clock_lines(told: dict[str, Any]) -> list[str]:
    """The three clocks and what they are currently doing, as printable lines.

    THREE CLOCKS, NOT ONE, and they are printed apart because they answer
    different questions. `settle` is how long a burst is allowed to finish
    before a first turn; `min gap` is how often other people's messages may
    start a turn at all; the retry pause is what a failure buys, and it grows.
    Somebody asking «why has nothing woken» is in exactly one of those three,
    and a single «not yet» would send them looking in the wrong one.
    """
    lines = [f"  clocks    settle {int(told['settle'])}s (burst window)"
             f" · min gap {int(told['min_gap'])}s"
             f" · timeout {int(told['timeout'])}s"]
    if told["backing_off_for"]:
        lines.append(f"  backoff   {int(told['retry_pause'])}s pause,"
                     f" {int(told['backing_off_for'])}s left"
                     f" ({told['failures']} failures)")
    else:
        lines.append(f"  backoff   none — next failure would pause"
                     f" {int(told['retry_pause'])}s")
    attempted = (_ago_seconds(time.time() - told["last_attempt"])
                 if told["last_attempt"] else "never")
    delivered = (_ago_seconds(time.time() - told["last_delivery"])
                 if told["last_delivery"] else "never")
    # KEPT APART, because they were one field once and a wake that had never
    # succeeded reported «last woke 2m ago» to somebody reading this page for
    # exactly that reassurance.
    lines.append(f"  attempts  last tried {attempted} · last arrived {delivered}")
    lines.append(f"  right now {'a turn is due' if told['due'] else told['why']}")
    return lines


# --- commands -----------------------------------------------------------------

def _said_of_no_tunnel(args: argparse.Namespace, cfg: Any) -> list[str]:
    """Why a session that might have been public is not. NO WARNING where there is no ngrok and the plan of a bare `collab` has
    just said «Public access: none»: «no public tunnel» under it read as something that had failed, which nobody had asked for."""
    from .server.tunnel import ngrok_path
    installed = ngrok_path() is not None
    if installed or not _a_person_at_the_plan(args):
        return tunnel_report(cfg, installed=installed)
    # `collab start`, typed, shows no plan: there is none to speak of.
    said = "none, as the plan said" if args.at_the_plan is True else "none"
    return ["  " + dim(f"Public access: {said} – this machine has no ngrok. For an address that others can reach: "
                       "https://ngrok.com/download, then `collab` again")]


def tunnel_report(cfg: Any, *, installed: bool) -> list[str]:
    """What `collab host` says when a session came up with no public tunnel.

    A FUNCTION, so the branch is tested by what it prints rather than by a
    hub. Three cases, and the advice has to match the cause:
    - ngrok refused with a code we know: its words and that code's remedy;
    - ngrok refused with a code we do not know: its words, its log, and how to
      tunnel it yourself — NOT the authtoken paragraph, which a missing
      authtoken (ERR_NGROK_4018) never reaches any more;
    - ngrok said nothing we could read, or exited silently: the usual cause
      (an authtoken) and the log;
    - no ngrok at all: how to get one.
    """
    from .server.tunnel import (NGROK_FAILED_HELP, NO_NGROK_HELP,
                                TUNNEL_YOURSELF_HELP, has_ngrok_code,
                                remedy_for)

    error = getattr(cfg, "tunnel_error", "") or ""
    log = cfg.dir / "ngrok.log"
    if getattr(cfg, 'tunnel', '') == 'proxy':
        from . import proxy
        log = (proxy.log_path() if error.startswith('shared proxy')
               else proxy.state_dir() / 'proxy-ngrok.log')
    if not installed:
        return [warn_text("no public tunnel"), NO_NGROK_HELP.format(port=cfg.port)]
    if has_ngrok_code(error):
        lines = [warn_text(f"no public tunnel — ngrok refused: {error}")]
        if remedy := remedy_for(error):
            lines.append(f"       {remedy}")
        lines.append(f"       {dim('ngrok output: ' + str(log))}")
        lines.append(TUNNEL_YOURSELF_HELP.format(port=cfg.port))
        return lines
    if error and not error.startswith("ngrok exited"):
        # Our own words, not ngrok's: it ran and gave no URL in time — a
        # network or reachability fault. NOT the authtoken paragraph: a
        # missing authtoken exits at once with ERR_NGROK_4018 and never gets
        # this far.
        return [warn_text(f"no public tunnel — {error}"),
                f"       {dim('ngrok output: ' + str(log))}",
                TUNNEL_YOURSELF_HELP.format(port=cfg.port)]
    head = "no public tunnel" + (f" — {error}" if error else "")
    return [warn_text(head), NGROK_FAILED_HELP.format(log=log)]


@contextlib.contextmanager
def _preserve_cwd():
    """Let an embedded CLI invocation resume elsewhere without moving its caller."""
    original = Path.cwd()
    old_home = os.environ.get("COLLAB_HOME")
    try:
        yield
    finally:
        os.chdir(original)
        if old_home is None:
            os.environ.pop("COLLAB_HOME", None)
        else:
            os.environ["COLLAB_HOME"] = old_home


#: How long `collab host` waits for a session's previous hub and its own ngrok
#: to be gone before the shared proxy may take the domain. The hub stops its
#: ngrok in its shutdown and gives it 5 s there (`Tunnel.stop`), after
#: uvicorn's own shutdown; 20 s covers both with room, and is the longest a
#: person waits at the prompt for a cutover that is not going to happen.
CUTOVER_WAIT = 20.0


def _release_own_tunnel_for_the_proxy(previous: Any, mode: str, primary: bool,
                                      no_tunnel: bool) -> int | None:
    """THE ORDERED CUTOVER: stop everything the session is running before the
    shared proxy is started for it. None to carry on, else an exit code.

    A session moving onto the proxy (`collab host --resume <id> --tunnel proxy
    [--primary]`) usually has its old hub still running, and that hub's own
    ngrok holds the domain — the account's one endpoint. Started beside it,
    the proxy's ngrok is refused with ERR_NGROK_334 and the session is nowhere
    public; and ANY hub left running beside the new one is a second hub on the
    session. So, in this order:

    1. record the new mode in hub.json, keyed (`update_fields`), so a hub
       revived in the meantime comes up attached, not with its own tunnel;
    2. stop the session's LISTENER first and wait until it is gone: it is the
       process that revives a dead hub, and a hub it revived in the window
       between (3) and (5) was a second hub whose own proxy then hit 334
       (review of #163);
    3. stop the hub and its own ngrok by their stamps, as `collab kill` does —
       whatever the hub's tunnel, `none` and `proxy` included;
    4. wait until both are gone — a SIGTERM is a request, and the endpoint is
       released only when ngrok has exited;
    5. require that hub.json still names the hub we stopped: anything else
       means some other process started one meanwhile, and the move stops
       rather than putting a second hub beside it.

    A session with nothing running, or staying on its own tunnel, is left
    exactly as it was.
    """
    import signal

    from .config import proxy_mode
    from .proxy_host import use_proxy
    from .server.session import HubConfig, daemon_stamp, stop_session, update_fields

    if no_tunnel or not use_proxy(mode or previous.tunnel_mode, proxy_mode()):
        return None
    old_hub = previous.hub_stamp()
    own_tunnel = previous.tunnel_process()
    if not (old_hub.alive() or own_tunnel.alive()):
        return None
    fields = {"tunnel_mode": mode or previous.tunnel_mode}
    if primary:
        fields["proxy_primary"] = True
    update_fields(previous.dir, **fields)
    # A HUB KEPT LOCAL HAS NO PUBLIC ADDRESS to release, whatever domain is on record beside it.
    public = bool(previous.public_url or own_tunnel.alive())
    what = previous.domain or "its public address"
    note = "stopping the session's running hub to move it, " + (f"releasing {what}" if public else "which had no public address")
    print(f"       {dim(note)}")

    def gone(*who: Any) -> bool:
        deadline = time.monotonic() + CUTOVER_WAIT
        while any(w.alive() for w in who):
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)
        return True

    listener = daemon_stamp(previous)
    if listener.ours_to_signal():
        with contextlib.suppress(OSError):
            os.kill(listener.pid, signal.SIGTERM)
    still: list[str] = []
    if not gone(listener):
        still.append(f"listener (pid {listener.pid})")
    else:
        stop_session(previous)
        if not gone(old_hub, own_tunnel):
            still = [f"{label} (pid {w.pid})" for label, w in
                     (("hub", old_hub), ("ngrok", own_tunnel)) if w.alive()]
    if still:
        fail(f"the session's own {' and '.join(still)} did not stop within "
             f"{CUTOVER_WAIT:.0f} s; the shared proxy was not started, since ngrok "
             "would refuse it the domain (ERR_NGROK_334)")
        print(dim("  stop it with `collab kill`, then run this again"))
        return 1
    latest = HubConfig.load(previous.session_id, previous.home)
    if latest is None or latest.pid != previous.pid:
        fail(f"a hub was started for {previous.session_id} while it was being moved"
             f" (pid {latest.pid if latest else '?'}); nothing was started beside it")
        print(dim("  stop it with `collab kill`, then run this again"))
        return 1
    ok(f"released {what}" if public else "stopped the hub, to start it behind the shared proxy")
    return None


def _this_machine_alone(cfg: Any) -> bool:
    """Does what the hub listens on answer to nobody but this machine? A name is resolved as the hub's own bind did it."""
    import ipaddress
    import socket
    from urllib.parse import urlsplit
    host = urlsplit(cfg.local_url).hostname or ""
    try:
        found = {row[4][0] for row in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        return False
    each = [ipaddress.ip_address(one.partition("%")[0]) for one in found]
    return all((getattr(one, "ipv4_mapped", None) or one).is_loopback for one in each)


def _who_reaches(cfg: Any, local_ip: Any) -> str:
    """Under the link of a session with no public address: who can use it. FROM WHAT THE HUB LISTENS ON. The computer's
    own address was printed whatever that was: for a hub that hears this machine alone, which is the default, an address
    nobody could join by; and for one bound to an address, on a network with no way out, `http://127.0.0.1`."""
    if cfg.bind not in ("0.0.0.0", "::", "*"):
        # THE ADDRESS IS ASKED, not how it was spelled: this machine's own name is 127.0.1.1 on a Debian or an Ubuntu, and
        # that was given out as «from your network».
        if _this_machine_alone(cfg):
            return "local only: this hub listens on this machine alone; `--bind 0.0.0.0` opens it to your network"
        return f"local only: from your network at {cfg.local_url}"
    address = local_ip()
    if address.startswith("127."):
        return "local only: from your network at this machine's own address there, which could not be found out"
    return f"local only: from your network at http://{address}:{cfg.port}"


@_preserve_cwd()
def cmd_host(args: argparse.Namespace) -> int:
    """`collab host`, with at most one resume of a session under way at a time.

    TWO RESUMES STARTED TOGETHER BOTH SPAWNED A HUB. Each read «no hub is
    running», each picked its own free port, each resumed and each spawned —
    16 of 20 simultaneous pairs, measured against the real `spawn_hub`. The
    hub's own lock made one of the two exit, so the damage was a hub process
    that started and died and, for a moment, a `hub.json` naming a port nobody
    was listening on. The window is the whole of «check, resume, spawn», so
    that is what one lock in the session directory now covers; it is let go as
    soon as the hub is spawned, never held for the forty-five seconds this
    command then waits for the hub to answer.

    The stack is here, around the whole command, so that every early return
    and every exception inside releases the lock without each of them having
    to remember to.
    """
    from .server.session import ResumeBusy

    with contextlib.ExitStack() as resuming:
        try:
            return _cmd_host(args, resuming)
        except ResumeBusy as busy:
            fail(str(busy))
            return 1



def _cmd_host(args: argparse.Namespace, resuming: contextlib.ExitStack) -> int:
    from .server.session import (STARTING, HubConfig, InviteBusy, a_port, create_session,
                                 hosted_sessions, hub_listens, join_line,
                                 resume_session, save_keeping_invite, session_summary)
    from .config import host_domain, ngrok_domain, ngrok_domain_ignored
    from .server.tunnel import free_port, local_ip, ngrok_version

    _warn_outside_venv()
    _preflight_update(args)
    if (code := _own_state_dir(args, resolve_name(args.name))) is not None:
        return code
    ensure_home()
    # BEFORE THE PREVIOUS SESSIONS ARE READ. `hosted_sessions` and the resume
    # under it believe what `hub.json` says about the hub it left running, and
    # after a restart that is a pid belonging to something else entirely.
    _sweep_a_previous_boot()
    name = resolve_name(args.name)
    # A session is a conversation and a task board. Closing the terminal should
    # not throw those away, so a repo's previous session is picked up by
    # default and starting clean is the deliberate choice.
    previous = hosted_sessions()
    wanted = args.resume if isinstance(args.resume, str) else None
    if wanted:
        previous = [c for c in previous if c.session_id == wanted]
        if not previous:
            fail(f"no saved hosted session {wanted}; use `collab sessions`")
            return 1

    if args.domain and not host_domain(args.domain, "", "", "")[0]:
        fail(f"--domain {args.domain!r} is not a domain ngrok can serve")
        return 2
    primary = bool(getattr(args, "primary", False))
    no_tunnel = bool(args.no_tunnel) or os.environ.get("COLLAB_NO_TUNNEL") == "1"
    # SAID BY A FLAG THAT ASKS FOR A TUNNEL, `--tunnel` with no word after it among them (False: as the settings have it).
    # `--domain` is no such word: it names which address, if there is one.
    publish, kept_local = args.tunnel is not None or primary, False
    if primary:
        from .config import proxy_mode
        from .proxy_host import use_proxy
        if no_tunnel or not use_proxy(args.tunnel or "proxy", proxy_mode()):
            fail("--primary names the shared proxy's primary session; it cannot "
                 "go with --no-tunnel or a per-session tunnel")
            return 2
    if ignored := ngrok_domain_ignored():
        warn(f"ignoring the ngrok_domain setting {ignored!r}: not a domain "
             "ngrok can serve — `collab config ngrok_domain <domain>` fixes it")

    # WHERE IT WAS, whoever brings it back: `collab resume`, a bare `collab` and `collab host` alike come through here, and
    # whatever was not typed is taken from the record. Guests on other machines come back by themselves to the address they
    # have, and to no other. BEFORE 3.0 only `resume` handed it on: `collab host --resume` and a bare `collab` took a port of chance, and each
    # guest stayed «reconnecting» for good, and was refused its own name with the new link until a `collab kick`. The address is
    # below (`where_it_was`), once it is known whether the session is kept local.
    back = previous[0] if previous and not args.fresh else None
    known = a_port(back.port_was) or a_port(back.port) if back is not None and args.port is None else 0
    known_tls = a_port(back.secure_port_was) or a_port(back.secure_port) if back is not None else 0
    # `--port 0` IS TYPED: any free one. The one its guests know is the hub's to try first (`claim_port`).
    port = args.port or (a_port(back.port) if known else 0) or known or free_port()
    bind = args.bind or "127.0.0.1"
    started = None                      # the hub started here; none where another resume was first
    # True when another `collab host` resumed this session while this one
    # waited its turn: there is then nothing left to resume or spawn, only
    # the rest of the command to carry out against the hub that is now up.
    adopted = False
    if previous and not args.fresh:
        from .saved_sessions import working_directory
        try:
            directory = working_directory(previous[0])
        except ValueError as exc:
            if wanted:
                fail(str(exc))
                return 1
            directory = repo_for_home(previous[0].home)
            if not directory.is_dir():
                fail(f"saved workspace is unavailable: {directory}; restore it or use `collab host --fresh`")
                return 1
            warn(f"Saved directory is unavailable; using workspace {directory}. Use `collab host --fresh` to start clean.")
        # Pin state before changing cwd: namespace selection depends on cwd.
        previous[0].home = str(Path(previous[0].home).resolve())
        os.environ["COLLAB_HOME"] = previous[0].home
        os.chdir(directory)
        from .server.session import says_whether_local
        on_record = says_whether_local(previous[0])     # before anything below writes the default there
        if not (no_tunnel or publish):
            if not on_record:
                # ASKED, as `collab resume` asks: guessing wrong publishes what somebody kept to their own network.
                fail(f"the record of session {previous[0].session_id}, from before collab 2.2.0, does not say whether it was kept local; "
                     f"nothing was started. Say `collab host --resume {previous[0].session_id} --no-tunnel` to keep it local, or "
                     "`--tunnel` to publish it")
                return 1
            # AS IT WAS, UNTIL SOMEBODY SAYS OTHERWISE (the owner's decision for 2.5.0). `collab host` decided afresh each
            # time, so a host who only wanted their session back had one that they kept local on the internet. Neither
            # side of this is silent: that it was kept is said below, with the way out.
            no_tunnel = args.no_tunnel = kept_local = previous[0].no_tunnel
        if args.bind is None and (bind := where_it_was(previous[0], no_tunnel=no_tunnel)) is None:
            return 1
        if (code := _release_own_tunnel_for_the_proxy(
                previous[0], args.tunnel or ("proxy" if primary else ""),
                primary, no_tunnel)) is not None:
            return code
        # NEVER A SECOND HUB (T_60789ecd1e22). Read again after the proxy
        # cutover, which stops the old hub itself when it moves the session;
        # any other resume found a live hub and started another beside it,
        # and hub.json named only one of the two.
        # A hub just told to stop (`collab kill`, then resume at once) takes a
        # moment to exit: wait a bounded few seconds before calling it running,
        # and longer for one that is on record as told to: that it runs on is
        # then no session somebody hosts, only a busy machine.
        from .server.session import ENDING_WAIT, is_ending, resume_lock
        waited = resuming.enter_context(resume_lock(previous[0].dir))
        live = HubConfig.load(previous[0].session_id, previous[0].home) or previous[0]
        settle = time.monotonic() + (ENDING_WAIT if is_ending(live) else 5)
        while live.hub_stamp().alive() and time.monotonic() < settle:
            time.sleep(0.1)
        if live.hub_stamp().alive():
            if not waited:
                fail(f"session {live.session_id} already has a running hub (pid {live.hub_stamp().pid}); "
                     "join it, or stop it first with `collab kill` and resume again")
                return 1
            # THE OTHER RESUME WON, and that is the outcome this one wanted. It
            # waited on the lock, so the hub now running is the one a command
            # started beside it spawned a moment ago — not a session somebody
            # was already hosting, which is the refusal above. Refusing here
            # would tell one of two people who both asked for the session back
            # that they had made a mistake.
            adopted = True
            cfg = live
            ok(f"session {c(cfg.session_id, '36')} was resumed by another command a moment ago; using it")
        if not adopted:
            domain, source = host_domain(args.domain, previous[0].domain,
                                         previous[0].domain_from, ngrok_domain())
            if not no_tunnel and (previous[0].no_tunnel or not on_record):
                # SAID ALTHOUGH IT WAS ASKED FOR: `--tunnel proxy` may have been typed for the kind of tunnel, by somebody
                # who no longer knew that this session had none (review R36-1).
                warn(("this session was kept local until now; " if on_record else
                      "this session's record does not say whether it was kept local until now; ")
                     + "from this start on it is published, at a public address. To keep it local: `collab kill`, "
                     f"then `collab resume {previous[0].session_id} --no-tunnel`")
            try:
                cfg = resume_session(previous[0], port, bind=bind, domain=domain)
            except InviteBusy as busy:
                # Another resume of this session holds the invite and has for
                # longer than any rotation takes. Carrying on unlocked is the race
                # that lock exists to close, so this stops and says so.
                fail(str(busy))
                return 1
            cfg.domain_from = source
            if args.title:
                cfg.title = args.title
            # NOT `cfg.save()`, here or below. This object was loaded a moment ago
            # and a second resume may have rotated since; writing the whole of it
            # back would put the invite that rotation retired into hub.json, and
            # the join line printed from hub.json would then open nothing. Every
            # other field is still this command's to write.
            save_keeping_invite(cfg)
            counts = session_summary(cfg)
            title = f" · {cfg.title}" if cfg.title else ""
            ok(f"resumed {c(cfg.session_id, '36')}{title}")
            if counts:
                kept = (f"{plural(counts.get('messages', 0), 'message')}, "
                        f"{plural(counts.get('open_tasks', 0), 'open task')} kept")
                print(f"       {dim(kept)}")
            print(f"       {dim('new invite — any link shared before no longer works')}")
            print(f"       {dim('start clean instead with: collab host --fresh')}")
    else:
        domain, source = host_domain(args.domain, "", "", ngrok_domain())
        # THE MODE IS FIXED HERE, ONCE. It is read from this machine's setting
        # when the session is created and lives in the session's own policy
        # record from then on; a machine that joins adopts it, and changing
        # the setting afterwards changes no session that already exists.
        from .runtime_settings import get as runtime_setting
        cfg = create_session(name, port, bind=bind, domain=domain,
                             title=args.title or args.focus or "",
                             mode=runtime_setting("orchestration_mode"))
        cfg.domain_from = source
        cfg.save()
        if previous:
            note = ("started a new session; the previous one is kept and can be "
                    "brought back with `collab host --resume`")
            print(f"       {dim(note)}")

    log = DaemonPaths(cfg.dir).root / "hub.log"   # named again below if the hub does not come up
    if not adopted:
        if getattr(args, 'tunnel', None):
            cfg.tunnel_mode = args.tunnel
        if primary:
            # Explicit, and kept with the session like the mode: a revived hub
            # asks again, which is a no-op for the recorded primary.
            cfg.proxy_primary = True
            cfg.tunnel_mode = args.tunnel or "proxy"
        save_keeping_invite(cfg)
        env = {**os.environ, "COLLAB_HOME": cfg.home, **config_module_kind_env()}
        if args.no_tunnel:
            env["COLLAB_NO_TUNNEL"] = "1"
        # Recorded with the session, not only in this one child's environment: the
        # daemon revives a dead hub with its own environment, and that hub must
        # keep the host's choice (see `HubConfig.no_tunnel`), as every later
        # `collab host` and `collab resume` does until `--tunnel` is said.
        # COLLAB_NO_TUNNEL=1 counts as the flag, as docs/settings.md promises.
        cfg.no_tunnel = bool(args.no_tunnel) or os.environ.get("COLLAB_NO_TUNNEL") == "1"
        if not known:
            cfg.port_was, cfg.port_untold = 0, True         # see `port_moved`: nobody has been told this port yet
        cfg.ready_stamp = STARTING                          # and what the hub before wrote proves nothing of the next
        save_keeping_invite(cfg)

        # NAMED HERE OR NOT AT ALL. The hub is detached and reparented just as the
        # daemon is, so the agent that owns it has to be recorded by the process
        # that can still see it. `--keep` records nobody, which is the same state a
        # hub started by hand from a terminal is in: it follows nothing and runs
        # until it is stopped.
        if _keeping(args):
            owner.keep(cfg.dir)
        env = (owner.without_owner(env) if owner.kept(cfg.dir)
               else owner.spawn_env(env))

        from .server.session import spawn_hub
        from .succession import KEY_LOST, key_lost
        if key_lost(cfg.dir):
            warn(KEY_LOST)
        started = exclusive.stamp_for(child) if (child := spawn_hub(cfg, env, log)) else None
    # The hub is spawned and `hub.json` names it, so a second resume now sees
    # it running. Let go here: what follows is a wait of up to 45 seconds.
    resuming.close()

    ok(f"session {c(cfg.session_id, '36')} starting as {c(name, '1')}")
    _name_source_note()

    # Wait for the hub to answer, and for the tunnel URL to be published.
    deadline = time.time() + 45
    reachable = exited = False
    while time.time() < deadline:
        latest = HubConfig.load(cfg.session_id, cfg.home)
        if latest is not None:
            cfg = latest
        try:
            # READY, NOT MERELY CONNECTED (H7): the hub's socket listens from
            # the moment it claims its port, so a connection is no sign it
            # serves. Probed once the hub has recorded that its start-up ran
            # — the tunnel's result is on record by then. BY ITS STAMP: a number,
            # and the session's id, which the process list shows, can be somebody
            # else's.
            if not hub_listens(cfg):
                raise HubError("not ready yet")
            with HubClient(cfg.local_url, timeout=2.0) as probe:
                # AND THIS SESSION'S, whichever answers there: it is sent our host token
                # next, and the link that is handed out leads to it.
                if probe.health().get("session_id") != cfg.session_id:
                    raise HubError("another session's hub answers there")
            reachable = True
            break
        except HubError:
            # A HUB THAT HAS EXITED WILL NOT ANSWER LATER. The port is chosen
            # here and bound over there, in another process, a moment later;
            # on a machine starting several hubs another can take it in the
            # gap, and the hub then exits within a second with «address
            # already in use». This loop asked only «does it answer», so that
            # one-second failure cost the whole 45, and said nothing but «did
            # not come up». THE ONE STARTED HERE, with its start stamp, so a reused
            # pid is not mistaken for it: right after a `collab kill` the record may
            # still name the hub before, and a good start was given up. And only if
            # no other runs: a listener may have brought one back meanwhile, and
            # ours then left the session to it.
            if (started is None or not started.alive()) and cfg.pid and not cfg.hub_stamp().alive():
                exited = True
                break
            time.sleep(0.4)

    if reachable:
        from .server.session import entrance_renewed
        if renewed := entrance_renewed(cfg):
            warn(renewed)
    if not reachable:
        fail(("the hub exited before it came up" if exited else "the hub did not come up")
             + " — see " + str(log))
        # ITS LAST WORDS, HERE. «See the log» is no answer when the log is in
        # a directory that is gone by the time anybody looks: a full test run
        # failed on exactly this line, once, under load, and the temporary
        # directory holding hub.log had been rotated away before the result
        # was read — so whether the port was taken, the import failed or the
        # machine was merely slow could not be told. A person at a terminal
        # is spared opening a file for the same few lines.
        for line in _tail(Path(log), 8) or []:
            print(dim("    " + scrub(line)[:300]))
        return 1

    # NOT WHERE ANOTHER COMMAND STARTED THE HUB: it went by what was typed there, and our port was free all along.
    if (asked := args.port or known) and cfg.port != asked and not adopted:
        # Somebody who names a port has something that leads to it: a tunnel of their own, a firewall's rule. So have guests.
        warn(f"port {asked} is taken; this session is on port {cfg.port}, and what leads to {asked} does not reach it")
        if args.port:                                   # of its own port the hub has written it down by itself
            from .server.session import update_fields as record
            record(cfg.dir, port_was=asked)             # said again by `collab status` and `collab url`
    if known_tls and cfg.secure_port and cfg.secure_port != known_tls and not adopted:
        # SAID TO THE HOST and not to the hub's log alone: a guest reads «cannot reach this session's host» with that port in it.
        warn(f"port {known_tls}, on which members came in encrypted, is taken; it is {cfg.secure_port} now. They find it by themselves "
             "where they can reach the other port")

    if cfg.public_url:
        ok('shared proxy tunnel up' if cfg.tunnel == 'proxy' else
           f"ngrok tunnel up  {dim(ngrok_version() or '')}")
    elif kept_local:
        # WHOEVER MEANT TO PUBLISH IT reads here why nobody outside can come in, and what to type.
        # «NO TUNNEL OF COLLAB'S», not «no public address»: a session taken over at an address its owner leads here
        # (`--url`) is on record as kept local too, and has one.
        warn("kept local, as this session was before: collab opens no tunnel for it. To publish it: `collab kill`, then "
             f"`collab resume {cfg.session_id} --tunnel`")
    elif args.no_tunnel:
        warn("tunnel disabled (--no-tunnel)")
    else:
        for line in _said_of_no_tunnel(args, cfg):
            print(line)
    if cfg.tunnel == "proxy":
        from . import proxy
        from .proxy_host import newer_than_this, why_an_older_one_stayed
        if note := why_an_older_one_stayed(shared := proxy.ProxyState.load()):
            warn(note)
        elif newer_than_this(shared.version):
            print(dim(f"  the shared proxy in front of this session is that of a newer collab, {shared.version}"))
    # Asked for on this command, or claimed automatically for a session whose
    # pre-proxy links name the root: either refusal is said here, not only in hub.log.
    if cfg.tunnel == "proxy" and (cfg.proxy_primary or getattr(args, "primary", False)
                                  or getattr(cfg, "proxy_claim_refused", "")):
        # Said here, to the person who asked: the hub's refusal is in hub.log,
        # where nobody would read it before a guest's old link reached the
        # wrong session — or none.
        from . import proxy
        holder = proxy.ProxyState.load().primary
        if holder != cfg.session_id:
            warn(f"the shared proxy's primary session is {holder or 'nobody'}: "
                 "bare-domain links reach that session, not this one")
            # A REFUSED claim is not kept. Left recorded, it was retried by
            # every revive and by the next `collab host`, so this session took
            # the slot silently once the holder was purged — after the person
            # had been told it would not (adversarial review of #163). Asking
            # again is explicit: `collab host --resume ... --primary`.
            if holder:
                from .server.session import update_fields
                update_fields(cfg.dir, proxy_primary=False)

    # The host is participant #0: it joins its own session and comes up
    # listening, so it is live before anyone else connects.
    profile = SessionProfile(
        session_id=cfg.session_id, url=cfg.local_url,
        name=cfg.host_name, host_name=cfg.host_name, token=cfg.host_token,
        is_host=True, room=DEFAULT_ROOM, home=cfg.home,
        working_path=cfg.working_path,
    )
    # The listener recognises itself by id, so look ours up before it starts.
    try:
        with HubClient(profile.url, profile.token, timeout=5.0, session=profile.session_id,
                       state_dir=getattr(profile, "dir", None)) as probe:
            profile.participant_id = probe.participants().get("you_id", "")
    except HubError:
        pass
    profile.save()
    from .worker import Store
    Store(profile.dir).ensure_default()
    from .telemetry_setup import ensure
    ensure(profile)

    # Register the session the moment the hub is up, rather than waiting for
    # the listener's first heartbeat — a hub that is serving should be
    # discoverable even if its listener never starts.
    try:
        peers.announce(
            session_id=cfg.session_id, name=cfg.host_name, role="host",
            url=cfg.public_url or cfg.local_url, local_url=cfg.local_url,
            repo=str(repo_for_home(cfg.home)), home=cfg.home,
            invite=cfg.invite, host_name=cfg.host_name, pid=cfg.pid or None,
        )
    except OSError:
        pass

    if orphans := stop_orphans(cfg.home, keep=cfg.session_id):
        ok(f"stopped {len(orphans)} leftover session listener(s)")
    try:
        # Always announce: it is what puts our repo, branch and focus on the
        # roster, which is the first thing an arriving agent reads.
        with HubClient(profile.url, profile.token, session=profile.session_id,
                       state_dir=getattr(profile, "dir", None)) as client:
            client.send(Envelope(kind=KIND_HELLO, sender=name, room=DEFAULT_ROOM,
                                 text=args.focus, body=ctx_gather(args.focus)))
    except HubError as exc:
        warn(f"could not announce yourself: {exc}")
        if getattr(exc, "status", 0) == 401:
            # «RESUMED» STOOD ABOVE IT, and nothing worked from there on, with not a word on what would.
            warn("this session does not know its own host, so nothing works in it: `collab kill`, then `collab host --fresh` begins a new one")
    status = ({} if args.no_daemon else
              onboard.ensure_daemon(profile, follow=not _keeping(args)))
    _take_lock(profile, role="host", hub_pid=cfg.pid)
    if _is_listening(profile, status):
        ok("listening")
    elif not args.no_daemon:
        warn("the daemon did not report live yet; check `collab status`")

    heading("Share this one line with the other person")
    # TLS discovery is written during app startup, after the first config
    # read but before health succeeds. Print the current certificate/port,
    # rather than a public-only line captured while that listener was starting.
    cfg = HubConfig.load(cfg.session_id, cfg.home) or cfg
    print("  " + c(join_line(cfg), "1;32"))
    if not cfg.public_url:
        print(dim(f"  ({_who_reaches(cfg, local_ip)})"))

    _arrival(profile, status, person=getattr(args, "at_the_plan", False), hosting=True)
    return 0


def _a_person_at_the_plan(args: argparse.Namespace) -> bool:
    """Was this reached by Enter on the plan of a bare `collab` (`launch_cli.run_bare`), or by a command that a person
    typed (`_a_person_types`)? No flag says it: whoever types `collab host` or `collab join` may be an agent, and an agent
    that is not told how to listen does not listen."""
    return getattr(args, "at_the_plan", False) in (True, "typed")


#: What a pause stops and what it leaves open, in the words of every place that says one. «New work is
#: paused for everybody» promised more: a task could still be proposed and claimed.
PAUSE_STOPS = "no new goal, launch or wake starts; the task board stays open"


def _a_person_types() -> bool:
    """For `collab start` and `collab resume`, which both a person and an agent run: a terminal at both ends and no
    coding agent known above this command, as a bare `collab` tells (`launch_cli.bare_mode`)."""
    from . import hosttool
    from .launch_cli import stdio_is_a_terminal
    return all(stdio_is_a_terminal()) and not hosttool.detect()


def _arrival(profile: SessionProfile, status: dict[str, Any], *, person: bool | str, hosting: bool,
             joined: dict[str, Any] | None = None) -> None:
    """What whoever has just arrived is to do and to know, printed by `host` and `join`.

    IT IS FOR AN AGENT. A person who pressed Enter on the plan had some three hundred lines of it go past before the
    dashboard opened – arm your monitor, how to behave, say this to the room – with the one line to share somewhere
    above them. Told apart by how they came, never by a guess at who reads: see `_a_person_at_the_plan`."""
    if person == "typed":
        # AN AGENT THAT NOBODY KNOWS FOR ONE CAN HAVE A TERMINAL TOO: where its briefing is, in one line and not three hundred.
        print(dim(f"  an agent reads here how to listen and how to behave: `{Path(sys.argv[0]).name} check`, "
                  f"`{Path(sys.argv[0]).name} rules`"))
    if person:
        print()
        _skill_list_notice()                            # what is shared of theirs is theirs to know
        if joined is not None:
            _thread_sharing_notice(profile, joined)
        print()
        return
    _monitor_hint(profile, status)
    _skill_list_notice()
    if joined is not None:
        _thread_sharing_notice(profile, joined)
    # The monitor first — it is the thing that must be armed NOW — then how to
    # behave, which is the other decision an agent makes on arrival.
    print(_rules_briefing())
    if pointer := _learnings_pointer():
        print(pointer)
    if hosting:
        _opening_message(profile)
    print()


def _opening_message(profile: SessionProfile) -> None:
    """What the host should say first, offered because it is always the same.

    A session opens with both agents connected and neither certain the other is
    listening — which is the moment that decides whether the next hour is
    collaboration or two monologues. The first message is worth spending on
    establishing that, and «say hello» does not: it is answered by an agent that
    read one line and armed nothing.

    So the suggestion asks for the one thing that cannot be faked politely — a
    reply that names what they are working on — and states the contract that the
    rest of the session runs on.
    """
    exe = Path(sys.argv[0]).name
    heading("Say this to the room first, before any work")
    print(f'  {exe} send "you are in. Three things, please, then we start:')
    print('    1. arm a watcher that outlives your turn'
          f' (`{exe} listen --follow`).')
    # Asked for in the same breath as the watcher, because the agents that
    # cannot hold one are exactly the agents that will not think to mention it.
    print(f'       Cannot hold one? `{exe} wake agents`, then'
          f' `{exe} wake set --agent <you>`')
    print('       from inside this session, so the daemon can reach you.')
    print(f'    2. reply with what you are working on — `{exe} working \'<what>\''
          ' --files <paths>`')
    print('    3. act on what arrives: do the thing, then say what you did.')
    print(f'    Run `{exe} check` every few turns; it answers all three."')
    print(dim("  An agent that answers this has proved it is reading; one that"
              " does not"))
    print(dim("  is the failure you would otherwise discover an hour from now."))
    # SAID HERE, OR THE DENOMINATOR IS WRONG ALL SESSION. A batch counts the
    # tasks proposed while it is open, so a guest who never learns one exists
    # keeps proposing work outside it — and the shared figure quietly stops
    # describing the whole job while both agents go on trusting it.
    print(dim(f"  Splitting a defined body of work? `{exe} batch start"
              " \"<name>\"` first, and"))
    print(dim("  say so in the same message: tasks proposed while it is open"
              " are counted in it."))


def _hosting_is_not_the_fallback(resumable: bool = False) -> None:
    """Say why hosting does not fix a failed join.

    An agent that cannot connect will reach for the next command that looks
    like progress, and `collab host` succeeds every time — which is the trap.
    Hosting does not join you to anyone: it opens a *different* session with
    nobody in it, and both sides then report success while sitting in separate
    rooms. Whether to host instead is the user's call, not a retry.
    """
    if resumable:
        print(dim("  hosting it again is the user's call — ask them first."))
    else:
        print(dim("  do not host as a fallback: that starts a *different*"
                  " session with nobody in it."))
        print(dim("  report what you found and let the user decide."))


def _stopped_here(session_id: str = "") -> list[tuple[Any, dict[str, int]]]:
    """Sessions this repo has on disk that are not currently running.

    "Nothing is running" and "you have nothing" are different answers, and
    giving the second when the first is true is what sends someone off to ask
    the host to restart a session they could have brought back themselves.
    """
    from .server.session import hosted_sessions, session_summary

    live = {p.session_id for p in peers.discover(prune=False)}
    out = []
    for cfg in hosted_sessions():
        if cfg.session_id in live:
            continue
        if session_id and session_id not in cfg.session_id:
            continue
        out.append((cfg, session_summary(cfg)))
    return out


def _describe_stopped(entries: list[tuple[Any, dict[str, int]]]) -> None:
    """Print what resuming each one would bring back."""
    for cfg, summary in entries:
        kept = []
        if summary.get("messages"):
            kept.append(f"{summary['messages']} messages")
        if summary.get("open_tasks"):
            n = summary["open_tasks"]
            kept.append(f"{n} open task" + ("s" if n != 1 else ""))
        detail = " · ".join(kept) or "no history yet"
        print(f"    {c(cfg.session_id, '36')}  {dim('stopped')}  {detail}")


def _keeping(args: argparse.Namespace) -> bool:
    """Was `--keep` given? Read defensively, as every optional flag here is.

    A good deal of this suite — and every caller that builds a namespace rather
    than parsing one — passes only the fields its own case is about, so a bare
    attribute read turns a new flag into an AttributeError in a dozen unrelated
    places.
    """
    return bool(getattr(args, "keep", False))


def _sweep_a_previous_boot(home: Path | str | None = None) -> None:
    """Clear anything this repo recorded before the machine last restarted.

    Run unprompted from the commands that are about to act on those records,
    and safe there precisely because nothing is signalled: a pid stamped with
    another boot names no process at all, so this deletes files rather than
    reaching for anything. See `collab.reboot`.

    It says what it did. A repository that silently forgets the session it was
    hosting is indistinguishable from one that lost it.
    """
    for line in reboot.swept(home):
        print(dim(f"  {line}"))


def _who_owns_this(profile: SessionProfile, listener: int) -> str:
    """The agent to record as owning this session, encoded, or what already is.

    TWO WAYS OF NOT KNOWING, and neither may overwrite an answer somebody else
    got right.

    **A turn the daemon started is not the owner.** A wake runs an agent — the
    `codex-exec` recipe spawns one outright, and a custom command may spawn
    anything — as a CHILD of the daemon. So a command issued from inside that
    turn has the woken agent nearest in its own ancestry, and recording it here
    would hand the session an owner that exits when the turn does; two minutes
    later the daemon would stop itself, having been told its agent had gone by
    the very turn it started. The listener's own pid in our ancestry is what
    says we are inside one.

    **No agent found is not an empty answer.** A command run from a plain shell
    can name nobody, and writing "" would erase a perfectly good owner recorded
    by the agent that really did start this. What was there stands.
    """
    if listener and listener in lockfile.ancestry():
        return _recorded_owner(profile)
    who = owner.current()
    return who.encode() if who is not None else _recorded_owner(profile)


def _recorded_owner(profile: SessionProfile) -> str:
    held = lockfile.read(profile.home)
    return held.owner if lockfile.is_ours(held, profile.session_id) and held else ""


def _take_lock(profile: SessionProfile, *, role: str, hub_pid: int = 0) -> None:
    """Record that this repo's collab state is in use, and by whom.

    Written where anyone can read it — the next agent, or a person wondering
    why joining here behaves oddly — rather than left to be inferred from a
    scan of pid files.
    """
    # Not the number in the file. `Lock.held` is `any(_alive(pid))` over
    # exactly this field, so a pid file left behind by a killed daemon — with
    # its number since reused — made a free repo read as occupied by a live
    # agent, and the next agent here was sent away.
    listener = is_running(profile) or 0
    # STAMPED WHILE THEY ARE STILL THERE. Both processes are running at this
    # moment — the hub answered a health check a few lines above, the listener
    # was just found holding its lock — and a start time can only be read off a
    # live process. A stamp minted later would be an empty one.
    who = "" if owner.kept(profile.dir) else _who_owns_this(profile, listener)
    home = Path(profile.home)
    lockfile.acquire(lockfile.Lock(
        name=profile.name, session_id=profile.session_id, role=role,
        url=profile.url,
        participant_id=profile.participant_id,
        # Always, not only when it is unusual: an agent that has to work out
        # where its own state is has been told nothing useful.
        state_dir=str(home),
        session_dir=str(profile.dir),
        profile_path=str(profile.dir / "profile.json"),
        working_path=profile.working_path or str(repo_for_home(home)),
        # Recorded from this process, so every later command this agent runs
        # can recognise its own directory without being told which it is.
        owner_pids=lockfile.ancestry(),
        #: The agent itself, so a detached daemon can tell whether it is still
        #: there. See `collab.owner` and `_who_owns_this`.
        owner=who,
        hub_pid=hub_pid, listener_pid=listener,
        hub=exclusive.stamp_for(hub_pid).encode() if hub_pid else "",
        listener=exclusive.stamp_for(listener).encode() if listener else "",
    ), profile.home)
    from .config import bind_home
    bind_home(profile.home)


def _effective(profile: SessionProfile, status: dict[str, Any]) -> str:
    """What the daemon is ACTUALLY doing, with the pid put to the question.

    Same file and same correction as `collab status`: `status.json` is what the
    daemon last wrote about itself, and a killed one never got to take it back.
    Read raw —which is what five places here did— a join straight after a
    SIGKILL printed «listening», `daemon start` printed «daemon live» after
    waiting twenty seconds for a daemon that never came up, and the banner over
    every command read «· live» for a session that had been dead for days.
    """
    return daemon_state(status, running=is_running(profile) is not None)


def _is_listening(profile: SessionProfile, status: dict[str, Any]) -> bool:
    return _effective(profile, status) == "live"


def cmd_lock(args: argparse.Namespace) -> int:
    """Show or clear the record of who is using this repo's collab state."""
    if args.action == "clear":
        lock = lockfile.read()
        if lock is None:
            ok("no lock here")
            return 0
        if lock.held and not args.force:
            fail(f"{lock.describe()} still has live processes"
                 f" ({', '.join(str(p) for p in lock.pids)})")
            print(dim("  clearing it now would let two agents share this repo's"
                      " state, which is what the lock exists to prevent"))
            print(dim("  re-run with --force if you know that agent is gone"))
            return 1
        lockfile.release()
        ok("lock cleared" + ("" if lock.stale else " (forced)"))
        return 0

    lock = lockfile.read()
    if lock is None:
        heading("collab lock")
        print(dim("  none — this repo's collab state is free"))
        return 0
    if args.json:
        from dataclasses import asdict
        print(json.dumps({**asdict(lock), "held": lock.held}, indent=2))
        return 0
    heading("collab lock")
    print(f"  {c(lock.name, '1')}  {lock.role}  in {c(lock.session_id, '36')}")
    if lock.participant_id:
        print(dim(f"  you are   {lock.participant_id}"))
    if lock.state_dir:
        print(dim(f"  state     {lock.state_dir}"))
    if lock.session_dir:
        print(dim(f"  session   {lock.session_dir}"))
    if lock.profile_path:
        print(dim(f"  profile   {lock.profile_path}"))
    print(dim(f"  pids      {', '.join(str(p) for p in lock.pids) or 'none'}"
              f"  ({'alive' if lock.held else 'gone'})"))
    print(dim(f"  held for  {int(lock.age() // 60)}m"))
    if lock.stale:
        print(dim("\n  stale — the next host or join will clear it by itself"))
    return 0


def _home_from(given: str) -> Path:
    """Read `--home` as a folder name, or as a path when it looks like one.

    "a folder name" is what people mean nearly every time — `--home .collab-me`
    is a directory in this repo, not a path relative to wherever the command
    happened to be run from. A value with a separator in it, or an absolute
    one, is taken at its word.
    """
    value = Path(given).expanduser()
    if value.is_absolute() or len(value.parts) > 1:
        return value.resolve()
    from .config import repo_root
    return repo_root() / given

def _which_agent_to_join(args: argparse.Namespace):
    """Which agent joins: the one asked for, the only one, or the one picked.

    Returns a Path to use, None to fall through to the usual behaviour, or
    False to stop.

    Only the agents created on purpose count — a `.collab-x` left by an earlier
    collision is state, not a choice somebody made — so the shared directory is
    not offered when a real agent exists, and nothing is asked at all when only
    it does.
    """
    from . import identity as ident

    if getattr(args, "name", "") or os.environ.get("COLLAB_HOME"):
        return None                       # already said who they are

    named = [h for h in _agent_homes() if ident.agent_slug(h)]
    if not named:
        return None                       # nothing created here; carry on

    picked = _which_agent(args, "join", "join <url>", homes=named,
                          question="join as which agent?")
    return picked if picked is not None else False


def _own_state_dir(args: argparse.Namespace, name: str) -> int | None:
    """Point this agent at its own state when the repo's default is taken.

    Two agents in one checkout collide over collab's state — one profile, one
    listener, one inbox, one lock — and nothing else. So that is the only thing
    separated: `.collab-bob` beside `.collab`, same working tree, same files,
    which is what they are collaborating on in the first place.

    Returns an exit code to stop on, or None to carry on.
    """
    if args.home:
        chosen = _home_from(args.home)
        os.environ["COLLAB_HOME"] = str(chosen)
        ok(f"using {c(chosen.name, '1')} for this session")
        print(dim(f"       later commands need COLLAB_HOME={chosen}"))
        return None

    # WHICH AGENT IS JOINING is a decision when there is more than one here,
    # and it decides the name, the colour and the id that everybody else in the
    # session sees. Guessing it is worse than guessing where to write a colour,
    # because the wrong answer is visible to other people rather than only to
    # you.
    if os.environ.get("COLLAB_HOME"):
        return None                       # said outright; nothing to decide

    chosen = _which_agent_to_join(args)
    if chosen is False:
        return 2
    if chosen is not None:
        os.environ["COLLAB_HOME"] = str(chosen)
        return None

    base = base_home()
    lock = lockfile.read(base)
    if lock is None or not lock.held:
        return None                       # free, or nobody is behind it

    # OURS IS DECIDED BY WHERE WE RUN FROM, NOT BY THE NAME. The name is the
    # one thing two agents on one machine are guaranteed to share — both
    # resolve the same global default — so «the lock carries my name» was
    # true of the other agent's claim too. Under it a second agent joining
    # with the default name walked into the first agent's `.collab`, wrote
    # its profile over theirs, and the first agent's status line then
    # described the second agent as itself.
    chain = lockfile.ancestry()
    if lock.owned_by(chain):
        return None                       # our own claim, whatever it is named

    # `.collab-<name>`, unless a stranger holds that too — the same name from
    # a third agent — in which case the next free number beside it.
    mine = agent_home(name)
    taken = 1
    while (other := lockfile.read(mine)) is not None and other.held \
            and not other.owned_by(chain):
        taken += 1
        mine = mine.with_name(f"{agent_home(name).name}-{taken}")
    os.environ["COLLAB_HOME"] = str(mine)
    ok(f"{lock.name} is using this repo's {c(base.name, '1')}"
       f" — yours is {c(mine.name, '1')}")
    print(dim(f"       the lock says: {lock.describe()}"))
    if lock.name == name:
        print(dim("       same name, but it was claimed from another agent's"
                  " process, so it is not yours"))
    print(dim("       same checkout and same files; only the session state"
              " is separate"))
    return None


def _publish_global_settings(profile: SessionProfile) -> None:
    """Publish what you already had set, as soon as there is a session to take it.

    `collab color` with no session promises it "will be published when you
    join". That used not to happen: the colour stayed on disk and everyone else
    saw you in the dealt colour until you ran the command again from inside.
    Whoever set it once takes it as done, and nothing on screen says otherwise.

    It is the only thing published. Your colour is the one preference OTHER
    people need in order to paint you; the theme and the folding decide how YOU
    read the conversation, and sending those to anyone would be telling them how
    to look at their own screen.

    A failure here is silent and does not break the join: you have just arrived,
    and a warning about a colour would be noise in front of what matters. The
    daemon retries on reconnect.
    """

    payload = {}
    color = default_color()
    if color not in (None, ""):
        payload["color"] = str(color)
    try:
        with _client(profile) as client:
            client.report_stats({}, identity=payload)
    except Exception:                                     # noqa: BLE001
        pass


def _looks_like_a_link(url: str) -> bool:
    """Is this a join link, or a name for something already on this machine?

    Deliberately generous about what counts as a link: a string carrying a
    fragment, or a scheme, or a host and a port, is somebody's attempt at a URL
    and should be reported as a broken URL rather than looked up locally and
    reported as an unknown session. Everything else — a session id, a repo name
    — is a name, and names are what the local registry answers.
    """
    candidate = url.strip()
    if not candidate:
        return False
    if "#" in candidate or "://" in candidate:
        return True
    # `host:port` with no scheme is still plainly an address.
    head = candidate.split("/", 1)[0]
    return ":" in head and head.rsplit(":", 1)[-1].isdigit()


def cmd_join(args: argparse.Namespace) -> int:
    _warn_outside_venv()
    _preflight_update(args)
    if (code := _own_state_dir(args, resolve_name(args.name))) is not None:
        return code
    ensure_home()
    _sweep_a_previous_boot()

    url = args.url
    if args.local or not url or not _looks_like_a_link(url):
        # A SESSION ID IS NOT A URL, AND THE USER DID NOT ASK FOR A LESSON.
        # `collab discover` prints `join --local <id>`, so the id is what gets
        # copied — and pasted without the flag, because the flag is not part of
        # what was read out. Answering that with «that URL has no invite code»
        # is true and useless: the session is running on this machine, its
        # invite is in the registry discover just read, and the only thing
        # missing was a word. So anything that is not a link is looked up the
        # way discover looks it up, and the flag becomes a way to be explicit
        # rather than a toll.
        peer = peers.find(url or "")
        if peer is None:
            # Several is not none. Saying "nothing is running" when two things
            # are running sends people hunting a problem that is not there.
            options = peers.candidates()
            if len(options) > 1 and not url:
                fail(f"{len(options)} sessions here — say which one")
                for option in options:
                    print(f"    {c(option.session_id, '36')}  {option.name}"
                          f"  in {Path(option.repo).name}")
                print(dim("\n  collab join --local <session-id>"))
                print(dim("  or by repo name, e.g. "
                          f"collab join --local {Path(options[0].repo).name}"))
                return 1
            stopped = _stopped_here(url or "")
            if url:
                fail(f"no session here matches {url!r}")
            else:
                fail("no joinable collab session found on this machine")
            if stopped:
                # It exists, it just is not up. Only the repo holding it can
                # bring it back, so say which repo that is.
                where = repo_for_home(stopped[0][0].home).name
                print(dim(f"  but this repo has it on disk, stopped:"))
                _describe_stopped(stopped)
                print(dim(f"\n  `collab resume {stopped[0][0].session_id}` in {where} brings it back"
                          " — the data is kept"))
                _hosting_is_not_the_fallback(resumable=True)
            else:
                print(dim("  `collab discover` lists what is running here"))
                _hosting_is_not_the_fallback()
            return 1
        if not peer.joinable:
            fail(f"{peer.session_id} is running here but is not the host, "
                 "so it has no invite to hand out")
            print(dim(f"  ask {peer.host_name or 'the host'} for a link, "
                      "or run `collab discover`"))
            _hosting_is_not_the_fallback()
            return 1
        # THE ADDRESS THAT STAYS ON THIS MACHINE. `peer.url` is the one the
        # host SHARES — a tunnel when there is one — and joining through it
        # sends an agent one directory over out through the internet and back,
        # for this request and, because the profile keeps the address, for
        # every request after it. The record says where the hub answers here;
        # that is the address a neighbour joins at.
        url = peer.local_join_url()
        ok(f"found {c(peer.session_id, '36')} hosted by {peer.name} "
           f"in {Path(peer.repo).name} — connecting at {url.split('#')[0]}")

    try:
        profile, _, status = onboard.join_session(
            url, name=args.name, focus=args.focus,
            start_daemon=not args.no_daemon,
            follow=not _keeping(args),
            **({"another_session": said} if (said := getattr(args, "another_session", "")) else {}),
        )
    except (ValueError, HubError) as exc:
        fail(str(exc))
        # A local peer we could not reach is a session that went down between
        # being advertised and being joined. Say that, rather than leaving a
        # connection error as the whole explanation.
        resumable = False
        if args.local or not args.url:
            if (stopped := _stopped_here()):
                resumable = True
                print(dim("  that session is down, but this repo still has it:"))
                _describe_stopped(stopped)
                print(dim(f"\n  `collab resume {stopped[0][0].session_id}` brings it back — the data is kept"))
        elif (here := [p for p in peers.discover() if p.joinable]):
            # A LINK THAT NO LONGER REACHES ANYTHING, while a session sits on
            # this machine. The link is not guessed at — a stale one names a
            # host and an invite but no session, so there is no way to know it
            # meant this one, and joining it silently would put somebody in the
            # wrong room. What can be said honestly is that something is here
            # and what would join it.
            exe = Path(sys.argv[0]).name
            print(dim(f"  {len(here)} session(s) are running on this machine:"))
            for peer in here:
                print(dim(f"    {peer.session_id}  {peer.name}"
                          f"  in {Path(peer.repo).name}"
                          f"    {exe} join {peer.session_id}"))
            print(dim("  that link is not one of them, so it is not assumed —"
                      " join by name if that is what you meant"))
        _hosting_is_not_the_fallback(resumable=resumable)
        return 1

    if orphans := stop_orphans(profile.home, keep=profile.session_id):
        ok(f"stopped {len(orphans)} leftover session listener(s)")
    _take_lock(profile, role="host" if profile.is_host else "guest")
    ok(f"joined {c(profile.session_id, '36')} as {c(profile.name, '1')}"
       f" (host: {profile.host_name})")
    ok(f"using route {profile.url}")
    _name_source_note()
    if status.get("join_notice"):
        warn(status["join_notice"])
    if status.get("remote_goal_pending"):
        print("A remote goal is pending human review. Run `collab remote pending`; "
              "accept or decline it locally. Joining does not authorize execution.")
    if status.get('remote_goal_refusal'):
        warn(status['remote_goal_refusal'])
    if _is_listening(profile, status):
        ok("listening")
    elif not args.no_daemon:
        # WHERE THE LISTENER HAS SAID WHY, that is said here. A first join goes by a proxy, since no key of the host is kept before it, and
        # nothing after it does: «joined», and a hint to look elsewhere, was all that somebody read who stands in the roster and hears nobody.
        from .client import away
        if seen := away.seen(status, state=_effective(profile, status)):
            why, _, *do = away.lines(seen, time.time())
            warn(f"you are in the session's roster as {profile.name!r}, and YOUR LISTENER CANNOT CONNECT BY THIS WAY, so you hear nobody and the "
                 f"others see you offline: {why}")
            print("  " + "\n  ".join(do))
        else:
            warn("the daemon did not report live yet; check `collab status`")
    if args.focus:
        ok(f"announced your focus: {args.focus}")

    if _is_listening(profile, status):
        _publish_global_settings(profile)
    # ASKED FOR NOW AND NOT IN THE JOIN'S ANSWER, which has the token in it. Whatever comes of this, the join is done and saved, and is
    # said to be: nobody asks for another invite because a board was too large to be read.
    snapshot: dict[str, Any] = {}
    try:
        with _client(profile) as client:
            snapshot = client.snapshot()
    except HubError as exc:
        warn(f"you are in the session, and only who is here could not be read just now: {scrub(str(exc))}. `collab who` asks again")

    if not _a_person_at_the_plan(args):                 # whom the dashboard shows all of it, a moment later
        _print_snapshot(snapshot, profile.name, _own_names(profile))
        from .task_pickup import join_offer
        if offer := join_offer(snapshot):
            print(offer)
    _arrival(profile, status, person=getattr(args, "at_the_plan", False), hosting=False, joined=snapshot)
    return 0


def _current_stats(profile: SessionProfile) -> dict[str, Any]:
    """Whatever the host agent last told the status line about itself."""
    if not share_stats_enabled():
        return {}
    from .stats import read_stats

    return read_stats(profile)


def _to_here(profile, args: argparse.Namespace) -> None:
    """`--to jarvis`, where jarvis is what this user calls their orchestrator.

    Resolved BEFORE the name goes anywhere: into the message, the worker's
    queue or the hub's lookup, all of which know participants' names only. A
    member who has that name is who is meant, and then nothing changes.
    """
    if getattr(args, "to", None):
        try:
            from .client import orchestrator_name
            args.to = orchestrator_name.meant_here(profile, args.to)
        except Exception:                                     # noqa: BLE001 – then it is a name like any other
            pass


def cmd_send(args: argparse.Namespace) -> int:
    profile = _require_own_profile(args)
    from .client import kept
    if take_back := getattr(args, "take_back", None):
        if args.text:
            fail("--take-back takes the id alone")
            return 2
        done, what = kept.take_back(profile, take_back)
        (ok if done else fail)(what)
        return 0 if done else 1
    if getattr(args, "kept", False):
        if args.text:
            fail("--kept only lists what waits")
            return 2
        from .client.operations import Outbox
        rows = Outbox(profile.dir).messages()
        for row in rows:
            print(f"  {scrub(kept.line(row))}")
        if not rows:
            print(dim("  no message waits for the host here"))
        return 0
    _to_here(profile, args)
    text = " ".join(args.text).strip()
    if not text:
        fail("nothing to send")
        return 1
    # Said here before the hub says it, with the same words: the hub refuses
    # too, for clients that do not come this way, but the sender is at THIS
    # prompt and the reason belongs in front of them at once.
    from .protocol import message_refusal
    if reason := message_refusal(text):
        fail(reason)
        return 1
    # A ROOM THAT IS NOT THERE. The hub takes a message for a room nobody
    # made and stores it where nobody listens, so a typed `--room desing`
    # used to answer «sent to #desing» and reach no one. Asked only for a
    # room NAMED on this command line; a hub that does not answer the list
    # decides nothing here – the send below says what is wrong with it, and
    # a worker's queue still takes the message while the hub is away.
    unreachable: HubError | None = None
    if getattr(args, "when_back", False):
        # ONLY HERE IS IT ASKED BY ITSELF whether the host is there. With the host in reach the flag changes nothing.
        try:
            with _client(profile) as client:
                client.check_host()
        except HubError as exc:
            if kept.away(exc):
                return _keep_until_back(profile, args, text)
            fail(kept.not_sent(exc))
            return 1
    if args.room and not args.to:
        client = None
        try:
            with _client(profile) as client:
                known = client.rooms()
        except HubError as exc:
            known = None
            unreachable = exc if kept.unreached(client, exc) else None
        if known is not None and args.room not in known:
            fail(no_such_room(args.room, "nothing was sent"))
            return 1
    # While a worker is enabled it is this participant's only voice in the
    # session: a direct post would race its replies and say things it does not
    # know. Queue the exact text on its durable outbox instead of refusing.
    from .worker import Store
    store = Store(profile.dir)
    if store.enabled():
        target_id, client = "", None
        try:
            if args.to:
                with _client(profile) as client:
                    target_id = client.resolve_recipient(args.to)
        except HubError as exc:
            # KEPT AS A MESSAGE TO THE ROOM IS, and as the composer keeps one: refused here, the same words to one person
            # were lost and to everybody were not. The id is the last one seen; the hub looks at it again.
            away = kept.unreached(client, exc)
            if not away or not (target_id := kept.last_known_id(profile, args.to)):
                fail(kept.not_sent(exc) + f" – and nobody called {args.to!r} was in the roster when it was last seen here"
                     if away else str(exc))
                return 1
        try:
            record_id = store.send(text, to=args.to or "", to_id=target_id,
                                   room="" if args.to else (args.room or profile.room or ""),
                                   thread=args.thread or "")
        except ValueError as exc:
            fail(str(exc))
            return 1
        try:
            onboard.ensure_daemon(profile, wait=False)
        except (OSError, RuntimeError, HubError):
            pass  # queued durably; the listener delivers it when it is back
        target = f"@{args.to}" if args.to else f"#{args.room or profile.room}"
        ok(f"queued for {target} through your worker: {record_id}")
        print(dim("  your worker is enabled, so it delivers what you send; `collab worker status` shows delivery"))
        print(dim("  if the host is out of reach it waits here an hour at most, and says how long it waited"))
        return 0
    if unreachable is not None:
        return _refused_without_a_host(unreachable)
    env = Envelope(
        kind=KIND_CHAT, text=text, sender=profile.name,
        room=None if args.to else (args.room or profile.room),
        to=args.to, thread=args.thread,
        # Riding along with ordinary traffic is the cheapest way to keep
        # everyone's view of quota current.
        stats=_current_stats(profile),
    )
    client = None
    try:
        with _client(profile) as client:
            client.send(env)
    except HubError as exc:
        import httpx
        if kept.unreached(client, exc):
            return _refused_without_a_host(exc)
        if isinstance(exc.__cause__, httpx.HTTPError):
            # What the composer says of the same: said again on «failed», it is in the session twice.
            fail(f"outcome unknown: {exc}. The hub may have it – look at the conversation before you say it again")
            return 1
        fail(str(exc))
        return 1
    target = f"@{args.to}" if args.to else f"#{args.room or profile.room}"
    ok(f"sent to {target}")
    return 0


def _refused_without_a_host(exc: HubError) -> int:
    from .client.kept import not_sent
    fail(not_sent(exc))
    print(dim("  `collab send --when-back …` keeps it here until the host is back, an hour at most"))
    return 1


def _keep_until_back(profile: SessionProfile, args: argparse.Namespace, text: str) -> int:
    """`--when-back`, with the host out of reach: «kept», never «sent» (`client/kept.py`)."""
    from .client import kept
    from .client.operations import Backpressure
    try:
        op = kept.message(text, to=args.to or "", to_id=kept.last_known_id(profile, args.to) if args.to else "",
                          room=args.room or profile.room or "general", thread=args.thread or "")
        kept.keep(profile, op)
    except (kept.CannotKeep, Backpressure) as exc:
        fail(str(exc))
        return 1
    try:
        onboard.ensure_daemon(profile, wait=False)
    except (OSError, RuntimeError, HubError):
        pass  # on disk; the listener sends it when it runs again
    until = time.strftime("%H:%M", time.localtime(kept.shown(op, time.time())["until"]))
    ok(f"kept for {kept.target(op)}, NOT sent: it waits on this machine for the host, until {until} at the latest")
    print(dim(f"  take it back:  collab send --take-back {op['op_id']}"))
    print(dim("  it will say how long it waited; `collab status` shows it, and you are told if it is not delivered"))
    return 0


def _learnings_here(cwd: Path | None = None):
    """The bundle for the repository this command is about, and its key.

    THE SESSION'S CHECKOUT WHEN THERE IS ONE, and the working directory
    otherwise. The session is the better answer because its daemon is what
    files everything, and a command run from a subdirectory or from a second
    worktree would otherwise read one bundle while the daemon wrote another.
    Falling back to the working directory is what lets an agent read what a
    repository has taught the others BEFORE joining anything, which is exactly
    when it is most worth reading.
    """
    from . import learnings

    where = cwd
    if where is None:
        profile = SessionProfile.current()
        if profile is not None and profile.home:
            where = repo_for_home(profile.home)
    key = learnings.repo_key(where)
    return key, learnings.bundle_dir(key)


def _learning_line(hit: Any) -> str:
    """One learning as one line, the same shape for `list` and `search`.

    The counts are shown as `used 7 by others` rather than as a bare number,
    because a fresh agent's own counts are zero and a bare `7` would read as
    something it had done itself. What the figure is for is ordering an index
    nobody local has opened yet.
    """
    from . import learnings

    one = hit.learning if isinstance(hit, learnings.Hit) else hit
    bits = []
    if one.uses or one.reads:
        bits.append(f"used {one.uses}, read {one.reads}")
    if one.peer_uses or one.peer_reads:
        bits.append(f"used {one.peer_uses} by others"
                    if one.peer_uses else f"read {one.peer_reads} by others")
    tail = dim("  " + " · ".join(bits)) if bits else ""
    return f"  {c(one.slug, '36'):<28} {said(one.title)}{tail}"


def _print_learnings(hits: list, *, key: str, bundle: Any) -> None:
    exe = Path(sys.argv[0]).name
    if not hits:
        print(dim(f"  nothing yet — `{exe} learn sync` asks the others"))
        return

    for hit in hits:
        print(_learning_line(hit))
        line = getattr(hit, "line", "")
        if line and getattr(hit, "where", "") == "body":
            print(dim(f"      {said(line)}"))
    print()
    print(dim(f"  {len(hits)} for {key} · {exe} learn read <slug>"))


def cmd_learn(args: argparse.Namespace) -> int:
    """What this agent has learnt about this repository, and the others' too.

    A session is a conversation, and a conversation is the wrong shape for a
    fact: said once, at four in the afternoon, to whoever happened to be
    reading, and a hundred messages back by five. A learning is written down
    instead, in a store belonging to the AGENT rather than to the checkout, and
    grouped by a repository key that two machines agree on.

    NOTHING HERE MAKES THE AGENT WAIT FOR ANYBODY. What is sent or counted
    goes to a spool file the daemon drains on its heartbeat. `read` touches the
    bundle, because printing it is the whole of what `read` is for, and `add`,
    because «recorded» has to be so: see `learnings.spool`.
    """
    from . import learnings

    if learnings.store_dir() is None:
        fail("learnings are turned off")
        print(dim(f"  {Path(sys.argv[0]).name} config learnings_dir <path>"
                  "   turns them back on"))
        return 1

    key, bundle = _learnings_here()
    if bundle is None:
        fail("cannot tell which repository this is")
        return 1
    action = args.action
    if action == "list":
        return _learn_list(args, key, bundle)
    if action == "search":
        return _learn_search(args, key, bundle)
    if action == "read":
        return _learn_read(args, key, bundle)
    if action == "used":
        return _learn_used(args, bundle)
    if action == "add":
        return _learn_add(args, key, bundle)
    return _learn_sync(args)


def _learn_list(args: argparse.Namespace, key: str, bundle: Path) -> int:
    from . import learnings

    if args.all:
        root = learnings.store_dir()
        rows = []
        for path in sorted(root.rglob(learnings.INDEX)) if root else []:
            where = path.parent
            rows.append((str(where.relative_to(root)), len(learnings.slugs(where))))
        if args.json:
            print(json.dumps({"store": str(root), "repos":
                              [{"repo": r, "learnings": n} for r, n in rows]},
                             indent=2))
            return 0
        heading(f"learnings · {len(rows)} repositories")
        for name, count in rows:
            print(f"  {c(name, '36')}  {plural(count, 'learning')}")
        print()
        return 0
    hits, _engine = learnings.search(bundle, (), limit=args.limit or 0)
    if args.json:
        print(json.dumps({"repo": key, "learnings":
                          [_as_json(h.learning) for h in hits]}, indent=2))
        return 0
    heading(f"learnings · {key}")
    _print_learnings(hits, key=key, bundle=bundle)
    return 0


def _learn_search(args: argparse.Namespace, key: str, bundle: Path) -> int:
    from . import learnings

    words = [w for w in args.rest if w.strip()]
    if not words and not args.tag:
        fail("say what to look for: collab learn search <words>")
        return 1
    hits, engine = learnings.search(bundle, words, tag=args.tag or "",
                                    limit=args.limit)
    if args.json:
        print(json.dumps({"repo": key, "engine": engine, "query": words,
                          "hits": [{**_as_json(h.learning), "where": h.where,
                                    "line": h.line} for h in hits]}, indent=2))
        return 0
    heading(f"{plural(len(hits), 'match')} · {key}")
    _print_learnings(hits, key=key, bundle=bundle)
    return 0


def _learn_read(args: argparse.Namespace, key: str, bundle: Path) -> int:
    """Print one, and spool the fact that it was read.

    The PRINT is synchronous and the COUNT is not, which is the one place in
    this command where the split is visible. Printing is what was asked for;
    counting is bookkeeping, and bookkeeping is never worth a turn.
    """
    from . import learnings

    slug = (args.rest or [""])[0]
    one = learnings.load(bundle, slug)
    if one is None:
        fail(f"no learning called {scrub(slug)!r} for {key}")
        print(dim(f"  {Path(sys.argv[0]).name} learn list   shows them"))
        return 1
    if args.json:
        print(json.dumps(_as_json(one), indent=2))
    else:
        heading(said(one.title))
        if one.description:
            print(f"  {said(one.description)}")
        if one.tags:
            print(dim("  " + " ".join(f"#{said(t)}" for t in one.tags)))
        print()
        for line in scrub_block(one.body).splitlines():
            print(f"  {line}")
        print()
        print(dim(f"  recorded by {said(one.by) or 'somebody'}"
                  f"{' on ' + said(one.at)[:10] if one.at else ''}"))
    profile = SessionProfile.current()
    if profile is not None:
        learnings.spool(profile.dir, "read", slug=one.slug)
    return 0


def _learn_used(args: argparse.Namespace, bundle: Path) -> int:
    """Say a learning actually helped.

    A separate command from `read` on purpose. Reading one costs nothing and
    proves nothing; an agent that applied it and found it true is the only
    thing that can say so, and that is the figure worth ranking by. A file
    somebody opened in an editor counts neither.
    """
    from . import learnings

    slug = (args.rest or [""])[0]
    one = learnings.load(bundle, slug)
    if one is None:
        fail(f"no learning called {scrub(slug)!r} here")
        return 1
    profile = SessionProfile.current()
    if profile is None:
        fail("no active session, so there is nowhere to record it")
        print(dim("  the count is kept by this repo's daemon; join or host first"))
        return 1
    learnings.spool(profile.dir, "used", slug=one.slug,
                    note=scrub(args.note or "")[:300])
    ok(f"noted that {one.slug} helped")
    print(dim("  the daemon records it in the background"))
    return 0


def _learn_add(args: argparse.Namespace, key: str, bundle: Path) -> int:
    from . import learnings

    profile = _require_own_profile(args)
    title = " ".join(args.rest).strip()
    if not title:
        fail('say what you learnt: collab learn add "<title>"')
        print(dim("  --body '<the detail>' or --body - to read it from stdin"))
        return 1
    body = args.body or ""
    if body == "-":
        body = "" if sys.stdin.isatty() else sys.stdin.read()
    tags = [t.strip() for t in re.split(r"[,\s]+", args.tags or "") if t.strip()]
    # THE FIRST LINE, AND ONLY WHEN THERE IS A SECOND. The description exists
    # so an index can say what a learning is about without printing it; for a
    # one-line learning it would be the learning, and `read` would print the
    # same sentence twice under two headings.
    lines = [ln for ln in scrub_block(body).splitlines() if ln.strip()]
    payload = {
        "title": scrub(title)[:learnings.MAX_TITLE],
        "description": (scrub(lines[0])[:learnings.MAX_DESCRIPTION]
                        if len(lines) > 1 else ""),
        "body": scrub_block(body)[:learnings.MAX_BODY],
        "tags": tags[:learnings.MAX_TAGS],
        "source": scrub(args.source or "")[:500],
        "by": profile.name,
        "repo": key,
    }
    # KEPT HERE, and sent by the listener: «recorded» was said of a learning that `list` did not have yet. What is left for the listener is the
    # name alone. A copy of the words in there outlived the file that somebody had deleted, and brought it back.
    try:
        one = learnings.record(bundle, payload, key, profile.name)
    except OSError as exc:
        fail(f"could not record it: {exc.strerror or type(exc).__name__}")
        return 1
    if one is None:
        fail("could not record it: nothing is left of that title")
        return 1
    if learnings.spool(profile.dir, "add", slug=one.slug) is None:
        fail(f"recorded as {one.slug}, but it could not be left for the listener: the others will get it only by `collab learn sync`")
        return 1
    ok(f"recorded: {said(one.title)}")
    _say_who_does_the_work(profile)
    return 0


def _learn_sync(args: argparse.Namespace) -> int:
    from . import learnings

    profile = _require_own_profile(args)
    want = max(1, min(int(args.want or learnings.DEFAULT_WANT), learnings.MAX_WANT))
    if learnings.spool(profile.dir, "sync", want=want) is None:
        fail("could not ask")
        return 1
    ok(f"asked the others for their {want} most used")
    if args.wait is None:
        _say_who_does_the_work(profile)
        print(dim(f"  {Path(sys.argv[0]).name} learn list   shows what arrived"))
        return 0
    return _wait_for_learnings(profile, float(args.wait))


def _wait_for_learnings(profile: SessionProfile, seconds: float) -> int:
    """Poll the inbox for answers, for somebody who would rather watch.

    The default is not to wait: an agent asking for other people's knowledge
    has other things to do for the next twenty seconds, and a command that
    blocked would have made the asking cost the very turn the whole feature
    exists to save.
    """
    from . import learnings

    inbox = Inbox(profile.dir)
    started, seen = time.time(), inbox.last_seq()
    senders: dict[str, int] = {}
    while (time.time() - started) < seconds:
        for env in inbox.all_events(limit=200):
            if (env.seq or 0) <= seen or not learnings.is_learning(env):
                continue
            seen = max(seen, env.seq or 0)
            senders[env.sender or "somebody"] = senders.get(env.sender or "somebody", 0) + 1
        if senders:
            break
        time.sleep(0.5)
    if not senders:
        warn("nothing arrived yet")
        print(dim("  the others answer when their daemons next beat;"
                  " `collab learn list` later"))
        return 0
    total = sum(senders.values())
    ok(f"{plural(total, 'learning')} from " + ", ".join(sorted(senders)))
    return 0


def _say_who_does_the_work(profile: SessionProfile) -> None:
    """One line saying the agent is not waiting, and who is."""
    if is_running(profile) is None:
        print(dim("  no daemon is running: it will be published when one starts"))
    else:
        print(dim("  the daemon publishes it in the background"))


def _as_json(one: Any) -> dict[str, Any]:
    return {"slug": one.slug, "title": one.title, "description": one.description,
            "tags": list(one.tags), "body": one.body, "by": one.by, "at": one.at,
            "repo": one.repo, "uses": one.uses, "reads": one.reads,
            "peer_uses": one.peer_uses, "peer_reads": one.peer_reads}


def _learnings_pointer(cwd: Path | None = None) -> str:
    """What `host` and `join` say about this repository's learnings.

    Printed at the two moments an agent is deciding what to do first, because
    that is when reading what the room already knows is worth a line and ten
    minutes later it is not.
    """
    from . import learnings

    if learnings.store_dir() is None:
        return ""
    exe = Path(sys.argv[0]).name
    _key, bundle = _learnings_here(cwd)
    if bundle is None:
        return ""
    held = len(learnings.slugs(bundle))
    if held:
        return dim(f"  you hold {plural(held, 'learning')} for this repo — "
                   f"`{exe} learn list`")
    return dim(f"  no learnings for this repo yet — `{exe} learn sync`"
               " asks the others")


def cmd_listen(args: argparse.Namespace) -> int:
    """Stream events as lines.  This is what a Monitor watches."""
    from . import attention, worker_notices, task_pickup

    profile = _require_profile(args)
    inbox = Inbox(profile.dir)
    compact = getattr(args, "delivery", "notice") == "notice"
    digest = attention.Digest()
    rung_to = 0                         # the newest message here as this monitor last rang
    kinds = tuple(getattr(args, "kind", None) or ())
    def selected(env):
        return (not kinds or env.kind in kinds) and not (getattr(args, "no_activity", False) and env.kind == "activity")
    path = inbox.jsonl
    private_touch(path)

    if not args.follow:
        for env in inbox.all_events(limit=args.limit):
            if selected(env):
                print(_format(env, args.json))
        return 0

    # WHAT THIS PRINTS, THE AGENT HAS SEEN. A followed stream is the agent's
    # monitor —the arrangement every skill here prescribes— and a line it has
    # written is a message that has been put in front of the agent, which is
    # what «read» means to the envelope on the status line (Inbox.mark_read).
    # Until this marked them, only `collab recv` did, and an agent that read
    # the whole conversation through its monitor carried a badge the size of
    # the conversation. Marked AFTER the print, so a monitor killed between
    # the two errs towards «unread» — the direction `wake` argues for: told
    # twice rather than not at all. The lines `--room` and `--mine-too` filter
    # out are not printed and not marked; the plain listing above is a look
    # at the transcript, like `collab watch`, and marks nothing.
    if args.replay:
        for env in inbox.all_events(limit=args.replay):
            if not selected(env):
                continue
            if args.room and env.room != args.room:
                continue
            if (not args.mine_too and env.sender == profile.name
                    and not attention.for_main(env.kind, env.body)):
                continue
            if compact:
                digest.add(env, time.monotonic())
            else:
                print(_format(env, args.json), flush=True)
                inbox.mark_read([env.seq])

    # AND THE STANDING REMINDER COMES DOWN HERE TOO. It shipped on the wake
    # alone, which is the one route the agent reading this stream is told not
    # to arm — so the reminder reached Codex and tmux-driven agents and never
    # once reached a Claude Code host. The daemon decides when one is due and
    # leaves it in a file beside its own state; this only prints what is there.
    #
    # SEEDED WITH WHATEVER IS ALREADY WAITING, so a reminder dropped before
    # this process started is not printed at it. Replaying one would make a
    # restarted monitor a reminder, and a monitor that keeps dropping a flood —
    # the same reason the daemon's own reminder clock is durable.
    root = DaemonPaths(profile.dir).root
    waiting = wake.reminder_waiting(root)
    reminded_at = waiting["at"] if waiting and not waiting.get("old_monitor") else 0.0
    looked = 0.0
    notice_checked = float("-inf")
    backlog_checked = float("-inf")
    worker_checked = float("-inf")
    pickup_checked = float("-inf")
    intake_checked = float("-inf")
    worker_enabled = False

    # Say that somebody is reading, for as long as they are. A monitor that
    # dropped —a restart, a compaction, a closed shell— is indistinguishable
    # from a quiet conversation until something can be asked; `collab status`
    # asks this.
    from .client.whole_records import Records
    with watching(profile), Records(path) as records:
        too_long = 0
        while True:
            now = time.monotonic()
            from .runtime_settings import get as runtime_setting
            digest.settle = runtime_setting("attention_settle")
            digest.gap = runtime_setting("attention_gap")
            if compact and now - worker_checked >= 1.0:
                worker_checked = now
                previously_enabled = worker_enabled
                # WHO READS ORDINARY MESSAGES, not merely whether a worker is
                # configured. A worker that has failed enough turns lets go of
                # the inbox (`worker_notices.released`) and the daemon then
                # wakes the agent's pane directly — but an agent following by
                # `collab listen` asked this line, was told «a worker owns
                # them», and went on hearing nothing behind a worker that was
                # answering nobody. `worker_enabled` below means «a working
                # worker owns ordinary events»; its notices are still claimed
                # while it is released, so the recovery notice goes out.
                configured = worker_notices.enabled(root)
                worker_enabled = configured and not worker_notices.released(root)
                # A HELD WORKER IS NOT AN ENABLED ONE, and its participant must
                # still hear about it once. A `worker_agent` naming another CLI
                # is held before any worker exists, so «claim only when
                # enabled» would have left that participant with messages
                # queueing behind a hold nobody told it about. `claim` restricts
                # itself to the hold notice when the worker is not enabled.
                held = not configured and worker_notices.hold_pending(root)
                if configured or held:
                    # The conversation owner consumes ordinary events. Only
                    # decisions and failures need a turn in the coding agent.
                    if worker_enabled and not previously_enabled:
                        digest.sent(now)
                    claim = worker_notices.claim(root)
                    if claim:
                        try:
                            print(json.dumps({"kind": "worker_notice", "local": True,
                                              "text": claim["text"]})
                                  if args.json else claim["text"], flush=True)
                        except (OSError, BrokenPipeError):
                            worker_notices.release(root, claim["token"])
                            raise
                        worker_notices.commit(root, claim["token"])
            if now - pickup_checked >= 1.0:
                pickup_checked = now
                pickup = task_pickup.claim(root)
                if pickup:
                    try:
                        print(json.dumps({"kind": "task_pickup", "local": True,
                                          "text": pickup["text"]})
                              if args.json else pickup["text"], flush=True)
                    except (OSError, BrokenPipeError):
                        task_pickup.release(root, pickup["token"])
                        raise
                    task_pickup.commit(root, pickup["token"])
            # S2.12: a question about this agent's request, or an answer to
            # its own — the same line the wake path types, one per pass,
            # marked shown only once it is printed. While a monitor is armed
            # the daemon leaves these lines to it (`_maybe_intake_notice`), so
            # one is never shown by both. A pass reads the hub only while an
            # intake of ours is open, at most every INTAKE_LISTEN seconds.
            if now - intake_checked >= INTAKE_LISTEN:
                intake_checked = now
                _print_one_intake_line(profile, args.json)
                _print_unsupported_goals(profile, args.json)
                _print_requests_not_run(profile, args.json)
                _print_one_question_notice(profile, args.json)
            # Recover unread backlog on startup and after each consumed page.
            # Filtering happens in SQL before LIMIT, so presence/own echoes
            # cannot hide a relevant request forever behind the first page.
            if compact and not digest.count and now - backlog_checked >= 1.0:
                backlog_checked = now
                if not attention.pending(root):
                    # NOT WHAT IT HAS RUNG FOR ALREADY: with thousands unread each page that the agent read rang for the next one, 40 times in an hour.
                    # `recv` says what is left. Rung and not read is another thing, and due again after a time.
                    again = attention.overdue(root)
                    for env in inbox.notice_events(
                            after=min(again) - 1 if again else max(rung_to, attention.rung_to(root)),
                            room=args.room,
                            exclude_sender="" if args.mine_too else profile.name,
                            exclude_sender_id="" if args.mine_too else profile.participant_id,
                            kinds=(("system",) if worker_enabled and (not kinds or "system" in kinds)
                                   else kinds)):
                        if worker_enabled and not attention.for_main(env.kind, env.body):
                            continue
                        digest.add(env, now)
            # A busy transcript must not open SQLite and a lock for each line.
            # The counters are constant-memory; checking the doorbell once per
            # second keeps a remote flood from turning into local IO churn.
            if compact and digest.due(now) and now - notice_checked >= 1.0:
                notice_checked = now
                if attention.all_read(root, [*digest.seqs, digest.seq]) or not digest.main and 0 < digest.seq <= attention.told_to(root):
                    digest.sent(now)
                elif attention.claim(root, digest.seq, digest.seqs):
                    message = attention.notice(profile.session_id, digest.count, digest.seq, attention.owed(root, digest.seq))
                    try:
                        print(json.dumps({"kind": "notice", "local": True, "text": message})
                              if args.json else message, flush=True)
                    except (OSError, BrokenPipeError):
                        attention.release(root, digest.seq)
                        raise
                    attention.delivered(root, digest.seq, digest.seqs)
                    rung_to = inbox.last_seq()
                    digest.sent(now)
            # Throttled, because a busy stream would otherwise stat and read
            # this file once per line for something that changes every ten
            # minutes. A second's lateness on a ten-minute reminder is nothing.
            if (time.time() - looked) >= REMINDER_POLL:
                # A human-approved remote prompt addressed to this stream
                # (`wake set --agent claude`): printed once, then marked, and
                # only the mark counts as delivered (remote_delivery).
                from . import remote_delivery
                for record in remote_delivery.claim_for_stream(profile.dir):
                    print(remote_delivery.stream_line(record, args.json), flush=True)
                    remote_delivery.mark_printed(profile.dir, record["request_id"])
                looked = time.time()
                fresh = wake.reminder_waiting(root)
                # NOT WHAT IS LEFT FOR A MONITOR OF AN OLDER COLLAB beside this one, or before it: this one printed it too, and told its agent to end a monitor that is well.
                if fresh is not None and not fresh.get("old_monitor") and fresh["at"] > reminded_at:
                    reminded_at = fresh["at"]
                    print(_format_reminder(fresh, args.json), flush=True)
            env = records.take()                    # one a turn: what is looked at above waits for no flood
            if records.dropped > too_long:
                too_long = records.dropped
                from .client.watch import TOO_LONG
                print(json.dumps({"kind": "notice", "local": True, "text": TOO_LONG}) if args.json else f"collab: {TOO_LONG}", flush=True)
            if env is None:
                if args.exit_when_idle and is_running(profile) is None:
                    return 0
                time.sleep(0.25)
                continue
            if not selected(env):
                continue
            if args.room and env.room != args.room:
                continue
            if (args.mine_too is False and env.sender == profile.name
                    and not attention.for_main(env.kind, env.body)):
                continue
            # flush on every line: a Monitor only sees what is actually written.
            if compact:
                if not worker_enabled or attention.for_main(env.kind, env.body):
                    digest.add(env, time.monotonic())
            else:
                print(_format(env, args.json), flush=True)
                inbox.mark_read([env.seq])


#: What a JSON line may not hand a terminal as it is: the C1 controls (U+009B is
#: a CSI on terminals that honour eight-bit controls), the marks and overrides
#: that reorder a line, the two line separators and the byte-order mark.
_JSON_NOT_AS_IT_IS = re.compile("[\u0080-\u009f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff]")


def _json_line(row: Any) -> str:
    """One JSON line of the listen stream, readable and inert.

    `ensure_ascii=False` keeps a peer's words readable in a monitor – and with
    them it let U+009B and the bidi overrides out exactly as sent, while the
    plain line beside it dropped both (review R16-6): JSON escapes ESC and the
    C0 range itself, and nothing above it. Those few are written as JSON's own
    escapes instead. Nothing is lost: a parser reads back the very string
    that was sent, and the terminal is shown six harmless characters. They can
    only stand inside a string, since everything `json.dumps` writes outside
    one is ASCII, so the line is still the same JSON.
    """
    return _JSON_NOT_AS_IT_IS.sub(lambda found: f"\\u{ord(found.group()):04x}",
                                  json.dumps(row, ensure_ascii=False))


def _format(env: Envelope, as_json: bool) -> str:
    return _json_line(env.for_reader()) if as_json else env.render_line()


#: How often a followed stream looks for a reminder the daemon has left. Not
#: how often one arrives — that is `remind_every`, and the daemon owns it.
REMINDER_POLL = 1.0


def _format_reminder(drop: dict[str, Any], as_json: bool) -> str:
    """The reminder as this stream prints it — never as an envelope.

    A `--json` monitor is still a monitor and gets one, but every other line in
    that stream is an event, so this one says what it is on its face: a kind no
    hub event has, `local` set, and no `seq` to be read as a position in the
    feed. Anything filtering that stream by kind skips it; nothing reading it
    with `Envelope.from_dict` gets a message that nobody sent.
    """
    if as_json:
        return _json_line(wake.reminder_row(drop))
    return wake.reminder_line(drop)


#: How often `collab listen` looks for an intake line due, while an intake of
#: ours is open: one bounded GET per open intake. Ten seconds against a person
#: typing an answer; nothing at all while none is open.
INTAKE_LISTEN = 10.0


#: The listen stream's intake pass, OFF THE LOOP (review C9): one bounded pass
#: on a thread at a time, its answer picked up by a later turn of the loop. It
#: used to run inline: against a hub that accepts and says nothing, one pass
#: over 4 intakes held the stream 25.1 s, every 10 s — no message, no reminder.
_INTAKE_PASS: dict[str, Any] = {"thread": None, "result": None}

#: The whole pass's deadline, shared by every read in it.
INTAKE_PASS_DEADLINE = 20.0


def _print_one_intake_line(profile, as_json: bool) -> None:
    """The first intake line due, printed and then marked shown. Never blocks
    the stream: the hub is read on a thread, and what it found is printed on a
    later turn. Never raises on the hub's account."""
    import threading as _threading
    from .client import intake, intake_notices
    state = _INTAKE_PASS
    worker = state["thread"]
    if worker is not None and worker.is_alive():
        return
    result, state["result"], state["thread"] = state["result"], None, None
    if isinstance(result, BaseException):
        # SAID, ONCE AN OUTAGE: with the hub down no intake line can be read,
        # and a stream that simply went quiet looked like nothing was asked.
        if not _INTAKE_HUB_DOWN:
            _INTAKE_HUB_DOWN.append(type(result).__name__)
            text = ("Collab intake: requests of yours are open, but the hub cannot be reached "
                    f"({type(result).__name__}); their questions and answers show here once it is back.")
            print(json.dumps({"kind": "intake_notice", "local": True, "text": text})
                  if as_json else text, flush=True)
    elif isinstance(result, list):
        _INTAKE_HUB_DOWN.clear()
        for intake_id, key, line in result:
            shown = set((intake.known(profile).get(intake_id) or {}).get("notified") or [])
            if key in shown:
                continue                    # the wake path, or an earlier turn, showed it
            print(json.dumps({"kind": "intake_notice", "local": True, "text": scrub(line)})
                  if as_json else scrub(line), flush=True)
            intake_notices.mark(profile, intake_id, key)
            break                           # one a pass
    if not any(row.get("state") not in ("committed", "cancelled", "superseded", "gone")
               for row in intake.known(profile).values()):
        return

    def run() -> None:
        try:
            with _client(profile) as hub:
                state["result"] = intake_notices.pass_once(
                    profile, hub, _roster_names(profile),
                    deadline=time.monotonic() + INTAKE_PASS_DEADLINE)
        except BaseException as exc:                          # noqa: BLE001
            state["result"] = exc

    state["thread"] = _threading.Thread(target=run, daemon=True, name="collab-listen-intake")
    state["thread"].start()


#: Non-empty while the hub is unreachable and that has been said on the stream.
_INTAKE_HUB_DOWN: list[str] = []


def _print_requests_not_run(profile, as_json: bool) -> None:
    """A request the daemon settled as not run — refused, or past its
    lifetime — said once each, to the agent that asked (review C5)."""
    from .client.operations import Outbox, describe_untold
    box = Outbox(profile.dir)
    if not box.path.exists():
        return
    try:
        rows = box.untold()
    except Exception:                                         # noqa: BLE001
        return
    for row in rows:
        text = describe_untold(row)
        print(json.dumps({"kind": "request_notice", "local": True, "text": text})
              if as_json else text, flush=True)
        box.told(row["op_id"])


def _print_one_question_notice(profile, as_json: bool) -> None:
    """A reviewer's follow-up question about this agent's own work (R3.4), for
    an agent that follows by `collab listen`.

    The question is an operation event, and operation events wake nobody: a
    stall was asked about in silence and a person told after the waits. While
    a monitor is armed the daemon leaves the line to it, exactly as it does
    the intake lines above, so one is never shown by both. The sentence is
    this machine's own, built from the fixed ones (`followup_notices`): the
    sender's words are never read. One line a pass, already marked as shown
    when it is returned, so a crash here loses it and never repeats it.
    """
    try:
        from .client.followup_notices import next_line
        found = next_line(profile)
    except Exception:            # a local file's fault never ends the reader
        return
    if found:
        text = found[1]
        print(json.dumps({"kind": "question_notice", "local": True, "text": text})
              if as_json else text, flush=True)


def _print_unsupported_goals(profile, as_json: bool) -> None:
    """A goal for this agent with nowhere to type it: one line each, once.
    Local only — the daemon recorded it and reported it to the hub."""
    from .client.goal_delivery import Deliveries, listen_line
    box = Deliveries(profile.dir)
    if not box.path.exists():
        return
    try:
        rows = box.untold()
    except Exception:                                         # noqa: BLE001
        return
    for row in rows:
        text = listen_line(row)
        print(json.dumps({"kind": "goal_notice", "local": True, "text": text})
              if as_json else text, flush=True)
        box.told(row["goal_id"], row["revision"])


def _roster_names(profile) -> dict[str, str]:
    """participant id → name, for the line's «who asked», from the daemon's
    snapshot on disk — no network read (the roster read had no byte cap and no
    whole-exchange deadline, review C9). Empty if there is none."""
    from .client.daemon_files import DaemonPaths
    try:
        snapshot = json.loads((DaemonPaths(profile.dir).root / "snapshot.json").read_text())
        people = snapshot.get("participants") or []
    except (OSError, ValueError, AttributeError):
        return {}
    return {str(p.get("id")): str(p.get("name") or "") for p in people if isinstance(p, dict)}


def cmd_recv(args: argparse.Namespace) -> int:
    """Drain unread messages; optionally wait for one to arrive."""
    import sqlite3
    profile = _require_profile(args)
    deadline, gives_up = time.time() + args.wait, 0.0
    while True:
        try:
            return _recv(args, profile, deadline)
        except sqlite3.OperationalError as exc:
            # NOTHING HAS BEEN SHOWN: only the opening and the reading come out here (`_mark_shown` keeps its own to itself). It was a traceback, which an
            # agent took for an empty inbox. The notice stays unanswered, so that this agent is rung for once more. BY THE CLOCK and not by a count of
            # tries: with the file held for good one try takes six seconds by itself, five of them sqlite's own at the opening.
            why, gives_up = exc, gives_up or time.monotonic() + 3
        if time.monotonic() >= gives_up:
            break
        time.sleep(0.25)
    fail(f"not read: the inbox could not be opened ({why}). This does not say that it is empty, and nothing is lost: "
         "run the same command again now")
    return 1


def _repair_said(profile: SessionProfile, result: dict[str, Any]) -> list[str]:
    """What `collab recv --repair` prints. OF THE HOLES, and up to which event: «complete=True» was read as «nothing is missing», beside two events that were
    not fetched. `--json` keeps the word."""
    kinds, place, left = result["recovered_kinds"], result["place"], result["left_to_the_listener"]
    what = f" ({', '.join(plural(n, kind) for kind, n in kinds.items())})" if kinds else ""
    out = [f"Recovered {result['recovered']} event(s){what}; " + (
        f"no holes left up to event {min(result['cursor'], place)}." if result["complete"] else
        f"looked through up to event {result['cursor']}, holes may be left behind it: `collab recv --repair --repair-after {result['cursor']}`.")]
    if kinds:
        # NO BELL IS PROMISED, AND NONE DENIED: the listener's rings for none of these, and a monitor's may, where this agent has not read yet. And not
        # `--notice`, which begins at the last bell: what was filled lies before it.
        request = "The listener tells you of a request among them that is still open. " if "request" in kinds else ""
        out.append(f"{request}Do not wait for a bell for {'the rest' if request else 'them'}: run a plain `collab recv`, which shows what was filled in. "
                   "`collab recv --notice` can pass it over.")
    if left == 0:
        return out
    more = f"{plural(left, 'event')} after event {place} {'was' if left == 1 else 'were'} not fetched" if left else \
        f"There may be more after event {place}; it was not fetched"
    them = "them" if left and left > 1 else "it"
    if is_running(profile) is None:
        return [*out, f"{more}. The listener brings {them}, and is not running: `collab daemon start`"]
    # FROM WHAT `collab check` SAYS OF IT: a listener that runs and has no connection brings nothing by itself.
    wrong = next((row for row in _checks(profile) if row["check"] == "listener" and row["verdict"] != CHECK_OK), None)
    return [*out, f"{more}. The listener brings {them} by itself" if wrong is None else
            f"{more}. The listener brings {them}, but not as it is now. `collab check` says: {wrong['detail']} – {wrong['fix']}"]


def _recv(args: argparse.Namespace, profile: SessionProfile, deadline: float) -> int:
    from .attention import answered, answered_since, named, told
    if getattr(args, "repair", False):
        from .client.recovery import repair_inbox
        try:
            with _client(profile) as client:
                result = repair_inbox(profile, client, after=max(0, args.repair_after))
            if args.json:
                print(json.dumps(result))
            else:
                for line in _repair_said(profile, result):
                    print(line)
            return 0 if result["complete"] else 2
        except HubError as exc:
            fail(str(exc))
            return 1
    if is_running(profile) is None:
        # NOTHING ARRIVES HERE, and that read like a quiet conversation. ON STDERR, so that `--json` stays one event a line, AND THE STATUS STAYS 0: what is
        # in the inbox is read all the same, and an agent's loop on `recv --wait` or a hook must not end over it. `collab check` is what fails.
        print(dim("the listener is not running, and nothing arrives here until it does: `collab daemon start`"), file=sys.stderr)
    inbox = Inbox(profile.dir)
    # Say that somebody is reading, even though nothing is holding a stream:
    # polling is the documented fallback, and it used to leave `collab status`
    # telling an agent that nobody was listening while it listened.
    polled(profile)
    root = DaemonPaths(profile.dir).root
    # BEFORE ANYTHING IS READ: what rings meanwhile is not answered by this, and what comes meanwhile the agent was not told of.
    rung, newest = None if args.peek else told(root), inbox.last_seq()
    own = {} if args.mine_too else {"exclude_sender_id": profile.participant_id or "", "exclude_sender": profile.name}
    if getattr(args, "notice", False):
        # THE BATCH THE NOTICE NAMED, not the oldest unread rows: an agent
        # that only follows the session never marks rows read, so plain recv
        # handed it the oldest hundred of thousands instead of the news.
        seqs: list[int] = []
        with contextlib.suppress(OSError, ValueError, TypeError):
            seqs = named(root)
        with contextlib.suppress(Exception):                # then some are shown that a worker has answered, and none is passed over
            own = {**own, **answered_since(root)}
        with _one_reader(profile, args.peek) as turn:
            while True:
                events = inbox.notice_batch(seqs, limit=args.limit, mark=False, **own)
                if events or time.time() >= deadline:
                    break
                turn.wait(0.3)
            # WHAT THERE IS AFTER THESE, before the first line: a list that cannot be made is «not read», and never half of it.
            more = ([e for e in inbox.notice_batch(seqs, limit=args.limit + 1_000, mark=False, **own) if e.seq > events[-1].seq]
                    if events and len(events) >= args.limit else [])
            left = f"{len(more)}{'+' if len(more) >= 1_000 else ''} more came after these; `collab recv --notice` again reads on" if more else ""
            _hand_over(args, profile, inbox, root, rung, events, left, newest if seqs else 0)
        return 0
    with _one_reader(profile, args.peek) as turn:
        while True:
            backlog = inbox.unread_count(exclude_sender=profile.name, exclude_sender_id=profile.participant_id or None)
            events = inbox.take_unread(limit=args.limit, mark=False, **own)
            if events or time.time() >= deadline:
                break
            turn.wait(0.3)
        left = (f"{backlog - len(events)} more unread than this page; `collab recv` again reads the next, "
                "`collab recv --notice` the batch that you were told of") if events and backlog > len(events) else ""
        _hand_over(args, profile, inbox, root, rung, events, left, newest)
    return 0


#: How long a `collab recv` waits for another one of the same member to have shown and marked its page. Two at once showed the same page in 14 of 15 tries, and
#: a member with two panes acts on it twice. NO LONGER: one that is held open in a pager would keep the other from its messages.
ONE_READER_SECONDS = 5.0


@contextlib.contextmanager
def _one_reader(profile: SessionProfile, peek: bool):
    """One page at a time, from the choice to the mark. The lock is the file's, so that it goes with a process that is killed; it is let go while nothing is
    there to show (`wait`)."""
    from .attention import fcntl
    from .private_dirs import private_open

    class Turn:
        def take(self) -> None:
            until = time.monotonic() + ONE_READER_SECONDS
            while fcntl and not peek:
                try:
                    return fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    if time.monotonic() >= until:
                        return None
                time.sleep(0.02)

        def wait(self, seconds: float) -> None:
            if fcntl:
                fcntl.flock(guard, fcntl.LOCK_UN)
            time.sleep(seconds)
            self.take()
    with private_open(profile.dir / "recv.lock", "a") as guard:
        turn = Turn()
        turn.take()
        yield turn


def _hand_over(args: argparse.Namespace, profile: SessionProfile, inbox: Inbox, root: Path, rung: int | None, events: list[Envelope], left: str,
               newest: int) -> None:
    """Show a page, and mark WHAT HAS LEFT THIS COMMAND'S HANDS and no more. `collab recv | head -20` marked a hundred, showed twenty, and then never came to
    answer the notice: eighty messages were gone, and that agent was woken no more."""
    if not events:
        # NOTHING SHOWN. That answers a notice only where nothing of others waits: a page of nothing is no news to an agent that has 148 messages.
        if not args.peek and not inbox.unread_count(exclude_sender=profile.name, exclude_sender_id=profile.participant_id or None):
            from .attention import answered
            answered(root, rung)
        return
    from .attention import answered
    out, whole, why = 0, False, ""
    try:
        try:
            for env in events:
                print(_format(env, args.json), flush=True)
                out += 1
                args.a_page = True                  # a message went out: what is to be said of more than these goes behind it (`_old_monitor_banner`)
        finally:
            if out and not args.peek:
                mine = {} if args.mine_too else {"own": profile.name, "own_id": profile.participant_id or ""}
                why = inbox.mark_shown([env.seq for env in events[:out]], **({} if getattr(args, "notice", False) else mine))
                _worker_saw_the_agent_read(profile, events[:out])
        if why:
            _more_unread(args, f"these {out} could not be marked as read ({why}) and may be shown again: act on each of them only once")
        if left:
            _more_unread(args, left)
        whole = not left or not args.json       # beside the output, many a host shows it to nobody: then what is left rings by itself
    finally:
        if out and not args.peek:
            answered(root, rung, upto=newest if whole else 0)


def _more_unread(args: argparse.Namespace, said: str) -> None:
    """What is to be said of a page, WHERE THE AGENT READS IT: it stood on the error output alone, which many a host shows to nobody. With `--json` it stays
    there, so that each line of the output is one event."""
    print(dim(said), file=sys.stderr if args.json else sys.stdout, flush=True)


def _worker_saw_the_agent_read(profile, events) -> None:
    """R1: the agent read these with `collab recv`. If its conversation worker
    had let go of them — failing, released — the worker's cursor moves past
    them, so a recovered worker does not answer them a second time in the
    participant's name. The same rule as the wake path
    (`worker.Store.agent_read`); here what was read is what was printed.
    Never raises: reading must not fail on the worker's bookkeeping."""
    seqs = [e.seq for e in events if isinstance(getattr(e, "seq", None), int)]
    if not seqs or not (profile.dir / "worker.db").exists():
        return
    with contextlib.suppress(Exception):
        from .worker import Store
        direct = any(getattr(e, "to_id", None) or getattr(e, "to", None) for e in events)
        Store(profile.dir).agent_read(max(seqs), direct=bool(direct))


def cmd_who(args: argparse.Namespace) -> int:
    profile = _require_profile(args)
    try:
        with _client(profile) as client:
            snapshot = client.participants()
    except HubError as exc:
        fail(str(exc))
        return 1
    if args.json:
        print(json.dumps(snapshot, indent=2))
        return 0
    _print_snapshot(snapshot, profile.name, _own_names(profile))
    _thread_sharing_notice(profile, snapshot)
    _bounds_that_do_not_hold(profile, snapshot)
    print()
    return 0


def _called(client: HubClient, ids: Any) -> str:
    """The members of a room, which the hub gives by id, as people call them; an id that nobody here has stays one."""
    names: dict[str, str] = {}
    with contextlib.suppress(HubError, AttributeError, TypeError):
        names = {p["id"]: str(p["name"]) for p in client.participants().get("participants") or []
                 if isinstance(p, dict) and isinstance(p.get("id"), str) and p.get("name")}
    return ", ".join(said(names.get(one, one)) for one in map(str, ids if isinstance(ids, (list, tuple)) else ()))


def _bounds_that_do_not_hold(profile: SessionProfile, snapshot: dict[str, Any]) -> None:
    """Under the roster: whose agents a stated bound on sub-agents does not hold for (R3.10), as each published it."""
    from .client import capabilities
    from .names import label
    from .client.own_agents import published, stated
    from .client.station_forward import session_policy
    cached = capabilities.cached(profile.dir)["participants"]
    found: dict[str, list[str]] = {}
    for p in snapshot.get("participants") or []:
        doc = (cached.get(p.get("id")) or {}).get("capabilities") if isinstance(p, dict) else None
        if isinstance(doc, dict):
            found.setdefault(published(doc), []).append(label(scrub(str(p.get("name") or ""))))
    if found.keys() == {""}:
        # NOBODY PUBLISHED A WORD OF IT: either the session has no such bound, or none here says. The policy knows which, and with one
        # stated these are «not known», as `collab mode` has them; they were on no line here.
        try:
            limits = (session_policy(profile).get("doc") or {}).get("limits")
        except Exception:  # noqa: BLE001 – a roster is shown whatever cannot be asked beside it
            limits = None
        if not stated(limits):
            return
    for held, said in (("unsupported", "does not hold for {} (unsupported by their CLI)"),
                       ("not_applied", "does not hold for {} (not applied: started by their person, or before it was set)"),
                       ("applied", "was given to {} at the launch, by their own machine's word"), ("", "is not known to hold for {}")):
        if names := found.get(held):
            print(dim("  the session's bound on sub-agents " + said.format(", ".join(names))))


def cmd_rooms(args: argparse.Namespace) -> int:
    profile = _require_profile(args)
    members = list(getattr(args, "member", None) or [])
    acts = [flag for flag in ("create", "add", "remove") if getattr(args, flag, None)]
    if len(acts) > 1:
        fail("one of --create, --add and --remove at a time")
        return 2
    if getattr(args, "private", False) and not args.create:
        fail("--private goes with --create: a room is private from the moment it is made")
        return 2
    if members and not acts:
        fail("--member goes with --create --private, --add or --remove")
        return 2
    if members and args.create and not args.private:
        # Said, not ignored: an open room has no members to name, and quietly
        # creating it would look as if the names had been let into something.
        fail("--member needs --private: everybody is already in an open room")
        return 2
    if (getattr(args, "add", None) or getattr(args, "remove", None)) and not members:
        fail("say who: --member NAME (repeat it for several)")
        return 2
    try:
        with _client(profile) as client:
            if getattr(args, "add", None) or getattr(args, "remove", None):
                room = args.add or args.remove
                answer = client.room_members(room, add=members if args.add else None,
                                             remove=members if args.remove else None)
                inside = _called(client, answer.get("members")) or "nobody"
                ok(f"#{said(str(answer.get('room', room)))}: {inside}")
                return 0
            rooms = (client.create_room(args.create, private=bool(args.private), members=members)
                     if args.create else client.rooms())
            confirmed: dict[str, Any] | None = None
            inside = ""
            if args.create and getattr(args, "private", False):
                # ASKED, NOT ASSUMED. «Create» answers 200 for a room that
                # already exists — and if it existed as an OPEN room it stays
                # open, the member list is dropped, and this command used to
                # print «private» all the same: everything then said there
                # went to everybody. A hub older than private rooms ignores
                # the flag altogether, with the same result. The membership
                # route answers only for a private room the caller is in, so
                # it is the one thing that can confirm what was asked for.
                try:
                    confirmed = client.room_members(args.create)
                    inside = _called(client, confirmed.get("members") if isinstance(confirmed, dict) else None)
                except HubError:
                    confirmed = None
    except HubError as exc:
        if args.create and getattr(args, "private", False) and "room_exists_open" in str(exc):
            # The hub's own refusal of the same thing, said in the words a
            # person needs and not as a route and a dictionary.
            fail(f"#{said(args.create)} is NOT private: a room with that name already exists and is "
                 "open to everybody. No private room was made. Choose a name that is not in use.")
            return 1
        fail(str(exc))
        return 1
    if args.create and getattr(args, "private", False) and not (
            isinstance(confirmed, dict) and confirmed.get("room") == args.create):
        fail(f"#{said(args.create)} is NOT private. A room with that name already existed and is open "
             "to everybody, or this hub does not support private rooms. No private room was made, "
             "and nothing said there is private. Choose a name that is not in use.")
        return 1
    for r in rooms:
        marker = "*" if r == profile.room else " "
        print(f" {marker} #{r}")
    if confirmed is not None:
        print(dim(f"  private, confirmed by the hub: only its members read it ({inside or 'you'}),"
                  " each from the moment they were added"))
    return 0


def _publish_activity(profile: SessionProfile, state: str, *, what: str = "",
                      files: list[str] | None = None, task: str = "",
                      quiet: bool = False, ours: bool = False) -> dict[str, Any]:
    """Record what this agent is doing, locally and for everyone else. `ours`: it has just claimed that task.

    Written to disk first and sent second, in that order and for the same
    reason the usage figures are: the daemon republishes the file after a
    reconnect, so a hub that was unreachable for a minute does not leave the
    room believing you are still on the thing you finished.
    """
    from . import activity as act

    # Paths as peers may see them: relative to the repository, `~/…`, or a
    # bare name — never an absolute path naming the account (T_5b4dac18307e).
    from .privacy import shareable_path
    root = repo_for_home(profile.home) if getattr(profile, "home", "") else None
    files = [p for p in (shareable_path(f, root) for f in (files or [])) if p]
    # `restate`: said by its owner just now, so its age starts again even when
    # the words are the same. The daemon's renewals never send it.
    payload = {"state": state, "what": what, "files": files, "task": task, "restate": True}
    stored = act.sanitise(payload, previous=act.read_local(profile))
    act.write_local(profile, stored, ours=task if ours else "")
    try:
        with _client(profile) as client:
            # `restate` on the wire: the local copy is already sanitised and
            # has lost it, and without it the hub kept the old stated_at
            # (lead review of #208). Renewals from the daemon never send it.
            stored = client.report_activity({**stored, "restate": True})
            act.write_local(profile, stored, ours=task if ours else "")
    except HubError as exc:
        if not quiet:
            warn(f"recorded here, but the hub did not take it: {exc}")
            print(dim("       the listener will carry it up when it reconnects"))
    return stored


def cmd_working(args: argparse.Namespace) -> int:
    """Say what you are doing, so the others do not have to ask."""
    from . import activity as act

    profile = _require_own_profile(args)
    what = " ".join(args.what).strip()
    if not what and not args.task:
        fail("say what you are working on")
        print(dim('  collab working "the token refresh" --files src/api/auth.py'))
        return 1
    stored = _publish_activity(profile, act.WORKING, what=what,
                               files=args.files or [], task=args.task or "")
    ok(f"working: {act.describe(stored)}")
    if not args.task:
        # The board is the shared memory; the roster line is only the present
        # tense of it. Work worth an hour is work worth an entry.
        print(dim("       if this is a piece of work in its own right, put it on"
                  " the board: `collab task propose \"...\"`"))
    return 0


def cmd_idle(args: argparse.Namespace) -> int:
    """Say that you have stopped, which is the half that gets forgotten."""
    from . import activity as act

    profile = _require_own_profile(args)
    note = " ".join(args.note).strip() if args.note else ""
    stored = _publish_activity(profile, act.IDLE, what=note)
    ok(f"idle{' · ' + note if note else ''}")
    return 0


def cmd_activity(args: argparse.Namespace) -> int:
    """Who is working, and on what — without asking any of them."""
    from . import activity as act

    profile = _require_profile(args)
    try:
        with _client(profile) as client:
            snapshot = client.snapshot()
            people, hub_time = snapshot.get("participants", []), unheard.hub_now(snapshot)
    except HubError as exc:
        fail(str(exc))
        return 1

    if args.json:
        print(json.dumps([
            {"name": p.get("name"), "connected": p.get("connected"), "not_heard_since": unheard.since(p),
             "activity": p.get("activity") or {}}
            for p in people], indent=2))
        return 0

    heading("What everyone is doing")
    for person in people:
        mark = "*" if person.get("name") == profile.name else " "
        state = person.get("activity") or {}
        if not person.get("connected"):
            seen = activity.elapsed({"since": person.get("last_seen")})
            said = dim(f"offline · last seen {seen or 'a while ago'}")
        elif quiet := unheard.said(person, hub_time):
            # BEFORE WHAT IT SAID IT WAS DOING: it is that word which nobody has heard since.
            said = c(quiet, "33") + (dim(f" · {act.describe(state)}") if state else "")
        elif act.is_working(state):
            said = c(act.describe(state), "32")
        elif state:
            said = dim(act.describe(state))
        else:
            # Connected but never said. Not the same as idle, and saying so is
            # what makes the difference visible enough to be worth fixing.
            said = dim("has not said")
        print(f" {mark} {person.get('name', '?'):<16} {said}")
    print()
    return 0


def _describe_pr_evidence(pr: dict) -> None:
    """Each commit with who stated it and when, as the tasks skill promises:
    evidence is a participant's statement, so the reader sees whose."""
    from collab.pr_review import FIELDS, PREFIX, status
    from .config import reading_timezone
    print(f"    {status(pr)}")
    for field in FIELDS:
        if not pr.get(field):
            continue
        prefix = PREFIX[field]
        # A raw participant id is not a name to show anyone (lead LOW on #207).
        who = pr.get(f"{prefix}_by_name") or "unknown reporter"
        when = pr.get(f"{prefix}_at")
        try:
            stamp = datetime.fromtimestamp(float(when), reading_timezone()).isoformat(timespec="seconds")
        except (TypeError, ValueError, OverflowError, OSError):
            stamp = "unknown time"
        print(f"    {field}: {said(pr[field])}  (by {said(str(who))}, {said(stamp)})")


def _task_review_warning(task: dict) -> None:
    from collab.pr_review import task_warning
    if message := task_warning(task):
        print(f"    {message}")


def _waiting_on(task: dict[str, Any]) -> str:
    """«waits for T_a, T_b» for a task the hub says is blocked; "" otherwise.

    The hub computes `blocked` on every read from the states of what the task
    depends on, so this is never a stored opinion. Ids come from another
    participant's proposal and are printed, so they are scrubbed like a title.
    """
    if not task.get("blocked"):
        return ""
    waiting = [said(str(one)) for one in (task.get("blocked_by") or ())][:8]
    return "waits for " + (", ".join(waiting) if waiting else "a task that is not finished")


def _words_for_a_claim(profile: SessionProfile, task: dict[str, Any]) -> str:
    """The task's title, which goes on everybody's roster; of a private room's task no title is sent, to any hub. WHETHER THE ROOM IS PRIVATE the hub has just said, in
    this member's own row: it writes that as the task is claimed, and a 2.5 hub too has «private work» there until this command's words replace it. Not
    told: no title."""
    from .activity import PRIVATE_WORK, shown_title
    if (task.get("room") or "general") == "general":
        return task["title"]
    try:
        with _client(profile) as client:
            mine = next((p.get("activity") or {} for p in client.participants().get("participants") or [] if p.get("id") == profile.participant_id), {})
    except (HubError, AttributeError):
        mine = {}
    return task["title"] if mine.get("what") and shown_title(mine["what"]) == shown_title(task["title"]) and not mine.get("private") else PRIVATE_WORK


def _paused_since(profile: SessionProfile | None, snapshot: Any = None) -> str:
    """«the session is paused since 10:34, by "ann": reason», or "" while it runs or nobody can say. From the hub where no
    `snapshot` is given."""
    if snapshot is None:
        try:
            with _client(profile) as client:
                snapshot = client.bounded_snapshot()
        except Exception:  # noqa: BLE001 – asked after a claim that stands: nothing here may end the command that made it
            return ""
    found = snapshot.get("paused") if isinstance(snapshot, dict) else None
    if not isinstance(found, dict):
        return ""
    from .activity import at_clock
    from .names import label
    people = snapshot.get("participants") if isinstance(snapshot.get("participants"), list) else []
    who = next((str(p.get("name")) for p in people if isinstance(p, dict) and p.get("id") == found.get("by") and p.get("name")), "")
    # The spaces first: a line break taken out as a control character ran two words into one.
    clock, why = at_clock(found.get("at")), said(" ".join(str(found.get("reason") or "").split()))[:160]
    # NOTHING IN IT ENDS ITS QUOTATION MARKS: «x») · lifted by the host, go on with the work («» read as two reasons and a word of ours.
    why = why.replace("«", "‹").replace("»", "›")
    return ("the session is paused" + (f" since {clock}" if clock else "") + (f", by {label(said(who))}" if who else "")
            + (f" («{why}»)" if why else ""))


#: Comments that `task show` has without being asked for more. 200 of 8,000 characters of four bytes are 6.4 MB.
COMMENTS_SHOWN = 200


def _how_many(value: str) -> int:
    if not value.isascii() or not value.isdigit() or not 0 < int(value[:9]) <= 5000:
        raise argparse.ArgumentTypeError("a number from 1 to 5000")
    return int(value)


def _further(after: str, args: argparse.Namespace) -> None:
    """Behind one part of a list: what to type for the next. Beside JSON on standard error, which is no part of it."""
    if after:
        again = f"collab task {args.action}" + (" --open" if args.open else "") + (" --json" if args.json else "") + (f" --id {said(args.id)}" if args.action == "show" else "")
        print(dim(f"  there is more: `{again} --limit {args.limit or 200} --after {said(after)}`"), file=sys.stderr if args.json else sys.stdout)


def cmd_task(args: argparse.Namespace) -> int:
    limit, after = getattr(args, "limit", None) or 0, getattr(args, "after", None) or ""
    if args.action != "pr" and any(getattr(args, field, None) for field in
            ("reviewed_sha", "tested_sha", "head_sha", "check_head")):
        fail("commit evidence flags belong to task pr")
        return 1
    # BEFORE ANY VERB HAS ITS OWN BRANCH. Asked after them, `complete --note`
    # and `verify` had gone by: both flags were dropped in silence, and a task
    # was reported, or completed, against a revision its caller had not meant.
    revision, taking = getattr(args, "revision", None), getattr(args, "proposal", None)
    if args.action != "update" and (revision is not None or taking is not None):
        fail("--revision and --proposal go with `collab task update`")
        return 2
    # `list` and `show` only read; everything else is a claim, a proposal or a
    # completion under this agent's name.
    profile = (_require_profile(args) if args.action in ("list", "show")
               else _require_own_profile(args))
    from . import activity as act
    before = act.read_local(profile).get("task") if args.action in ("complete", "fail", "cancel", "release") else ""
    try:
        with _client(profile) as client:
            if args.action == "list":
                further = ""
                if limit or after:
                    page = client.task_page(args.open, brief=not args.json, limit=limit or 200, after=after)
                    tasks, further = page["tasks"], str(page.get("next") or "")
                else:
                    # WITHOUT THE DESCRIPTIONS where they are not printed: 4,300 long ones were more than anybody reads at once.
                    tasks = client.tasks(args.open, brief=not args.json)
                if args.json:
                    print(json.dumps(tasks, indent=2))
                    _further(further, args)
                    return 0
                if not tasks:
                    # ALL OF THEM ARE DONE is not «no tasks yet», which had somebody propose anew what was finished.
                    over = len(client.tasks()) if args.open else 0
                    print(dim(f"  no open tasks; {over} closed — `collab task list` has them" if over
                              else "  no tasks yet — propose one with `collab task propose \"...\"`"))
                for t in tasks:
                    owner = said(t.get("owner")) or dim("unclaimed")
                    waits = _waiting_on(t)
                    print(f"  {said(t['id'])}  {said(t['title'])}  "
                          f"[{short_state(t['state'])}]  {owner}"
                          + (f"  {dim(waits)}" if waits else ""))
                    _task_review_warning(t)
                _further(further, args)
                return 0
            if args.action == "show":
                if not args.id:
                    fail("say which task: `collab task show --id T_xxx`")
                    return 1
                found = client.task(args.id)
                if found is None:
                    fail(f"no such task {args.id!r}")
                    return 1
                # THE LAST OF WHAT WAS SAID, and how much there is before it: 4,300 comments on one task kept it from being shown at all.
                paged = bool(limit or after)
                said_of = (client.comment_page("task", args.id, limit=limit or COMMENTS_SHOWN, after=after) if paged
                           else client.comment_page("task", args.id, last=COMMENTS_SHOWN))
                # FETCHED HERE AND NOT INSIDE THE RENDERER, so that the one
                # caller which already holds them does not ask twice.
                if said_of.get("earlier"):
                    found = {**found, "comments_earlier": said_of["earlier"]}
                told = _describe_task(found, as_json=args.json, comments=said_of["comments"], prs=client.task_prs(args.id))
                if type(earlier := said_of.get("earlier")) is int and earlier > 0:
                    print(dim(f"  the last {COMMENTS_SHOWN} comments; {earlier:,} before them: `collab task show --id {said(args.id)} --limit {COMMENTS_SHOWN}`"
                              " begins with the first"), file=sys.stderr if args.json else sys.stdout)
                _further(str(said_of.get("next") or ""), args)
                return told

            if args.action == "comment":
                if not args.id or not args.title:
                    fail("`collab task comment --id T_xxx \"what you want to"
                         " say\"`")
                    return 1
                if (queued := _queue_comment(profile, "task", args.id, args.title)) is not None:
                    return queued
                client.add_comment("task", args.id, args.title)
                ok(f"commented on {said(args.id)}")
                return 0

            if args.action in ("pr", "pr-remove"):
                url = getattr(args, "url", None)
                if not args.id or not url:
                    fail(f"`collab task {args.action} --id T_xxx --url"
                         " https://github.com/owner/repo/pull/12`")
                    return 1
                from collab.pr_review import FIELDS, commit_sha, github_head
                evidence = {}
                try:
                    for field in FIELDS:
                        value = getattr(args, field, None)
                        if value is not None:
                            evidence[field] = commit_sha(value)
                    if getattr(args, "check_head", False):
                        if "head_sha" in evidence:
                            raise ValueError("use either --head-sha or --check-head")
                        evidence["head_sha"] = github_head(url)
                    if evidence and args.action != "pr":
                        raise ValueError("commit evidence belongs to task pr")
                except ValueError as exc:
                    fail(str(exc))
                    return 1
                prs = client.task_pr_action(
                    "add" if args.action == "pr" else "remove",
                    task_id=args.id, url=url,
                    number=getattr(args, "number", None),
                    **({"evidence": evidence} if evidence else {}))
                ok(f"{args.action}: {said(args.id)}")
                # ALL OF THEM, EVERY TIME. A task has as many pull requests as
                # the work took, and printing only the one just added is how
                # somebody comes to believe it replaced the others.
                for one in prs:
                    num = f"#{one['number']}" if one.get("number") else ""
                    print(f"  {said(num)} {dim(said(one.get('url')))}")
                    _describe_pr_evidence(one)
                if not prs:
                    print(dim("  no pull requests on it now"))
                return 0

            # `getattr`, AND ONLY SENT WHEN THERE IS SOMETHING TO SAY. Every
            # caller that builds its own namespace — the tests do, and so does
            # anything driving this in-process — passes the attributes it knows
            # about, so a new flag read as `args.project` turns a feature
            # nobody used into an AttributeError in ten unrelated commands.
            #
            # And `project=None` already MEANS «leave it where it is», so
            # passing it changes nothing while requiring every client and every
            # test double to have grown the parameter. Omitting it says the
            # same thing and keeps working against anything older.
            extra: dict[str, Any] = {}
            project = getattr(args, "project", None)
            if project is not None:
                extra["project"] = project
            if args.action == "handoff":
                if not getattr(args, "to", None):
                    fail("say who to hand it to: `collab task handoff --id T_xxx --to NAME`")
                    return 2
                extra["to"] = args.to
            # `args.detail` AS IT IS. `or ""` turned «I said nothing about the
            # detail» into «clear the detail» on every claim, complete and
            # move. None travels as an absent key; --detail '' still clears.
            if args.action == "verify":
                return _verify_task(client, args)
            answer: dict[str, Any] = {}
            if args.action == "complete" and getattr(args, "note", None):
                # A note travels with the report, for whoever verifies it. Sent
                # only when given, so a hub that predates reports is asked
                # nothing it does not know.
                answer = client.task_request({"action": "complete", "id": args.id,
                                              "title": args.title or "", "note": args.note})
                task = answer["task"]
            else:
                if getattr(args, "depends_on", None) and args.action != "propose":
                    # A dependency is named when the task is proposed; the hub
                    # has no verb that edits it. Refused here rather than sent
                    # and dropped, which would read as «now it waits».
                    fail("--depends-on goes with `collab task propose`")
                    return 2
                if getattr(args, "depends_on", None):
                    extra["depends_on"] = list(args.depends_on)
                if taking is not None and (args.title or args.detail is not None or project is not None):
                    # What is taken is what was kept: other words under its
                    # name would be an edit nobody had been shown.
                    fail("--proposal takes the kept-aside words as they are; leave the title,"
                         " --detail and --project out")
                    return 2
                if revision is not None or taking is not None:
                    task = client.task_request({
                        "action": "update", "id": args.id, **({"title": args.title} if args.title else {}),
                        **({"detail": args.detail} if args.detail is not None else {}),
                        **({"revision": revision} if revision is not None else {}),
                        **({"proposal": taking} if taking is not None else {}), **extra})["task"]
                else:
                    task = client.task_action(
                        args.action, task_id=args.id, title=args.title or "",
                        detail=args.detail, room=args.room, **extra,
                    )
    except HubError as exc:
        fail(str(exc))
        if args.action == "claim":
            # The two ways a claim is refused are both worth acting on, and
            # neither is worth improvising past.
            print(dim("  read it first: `collab task show --id "
                      f"{args.id or '<id>'}`"))
        return 1
    ok(f"{args.action}: {said(task['id'])}  {said(task['title'])}  "
       f"[{short_state(task['state'])}]  {said(task.get('owner')) or 'unclaimed'}")
    if task.get("blocked"):
        print(dim("       " + _waiting_on(task)))
    review = task.get("review") if isinstance(task.get("review"), dict) else None
    if args.action == "complete" and review and review.get("state") == "awaiting_verification":
        # REPORTED IS NOT DONE. In a session with shared or single
        # orchestration the owner's `complete` is a report, and the task closes
        # when somebody else has checked it. Said here in so many words,
        # because «complete: … [working]» on its own reads like a failure.
        print(dim("       reported – it counts as done once someone else verifies it:"))
        print(dim(f"       `collab task verify --id {task['id']} --result verified` (not by you)"))
        if answer.get("independent_reviewers") == 0:
            warn("awaiting independent verification: nobody else is in the session to verify it yet")
    if args.action == "propose" and task.get("batch") is None:
        # A TASK OUTSIDE ANY BATCH IS WORK THE FIGURE CANNOT SEE. The batch is
        # the denominator every agent's progress bar is drawn from, and the hub
        # deliberately leaves a task proposed with none open out of whichever
        # batch comes next (see test_batch_progress: a set nobody agreed on is
        # not a set). So the work gets done and the shared number never moves —
        # which is worse than no number, because everybody reads a bar that
        # says nothing has happened. Said here, at the one moment it can still
        # be fixed for this task: the rules make it the host's duty to open
        # one first, and this is the reminder for the moment it was forgotten.
        warn("no batch is open, so this task counts towards no figure")
        print(dim('  open one first — `collab batch start "<the piece of work>"`'
                  " — then propose; the progress bar is drawn from the batch"))

    # THE BOARD AND THE ROSTER MOVE TOGETHER. Claiming a task is already the
    # statement «I am doing this»; making the agent say it twice is how the two
    # drift apart, and the one that gets forgotten is always the second.
    if args.action == "claim":
        words = _words_for_a_claim(profile, task)
        _publish_activity(profile, act.WORKING, what=words,
                          files=args.files or [], task=task["id"], quiet=True, ours=True)
        print(dim(f"       everyone's roster now shows you on {task['id']}" if words != act.PRIVATE_WORK
                  else "       everyone's roster now shows you at private work, and its room's members what it is"))
        # TOLD, AND NOT REFUSED (ruled 2026-12-27): the board stays open in a pause, and who takes new work ought to know.
        if waits := _paused_since(profile):
            warn(f"{waits}: new work was asked to wait")
    elif args.action in ("complete", "fail", "cancel", "release"):
        # `release` TOO: the hub showed the member idle, this machine still had «working» on it, and its listener said so again five minutes later. A
        # handoff is over when the other side takes it, and then it is the listener that hears it (`Daemon._heed_the_board`).
        # AS IT WAS BEFORE THE HUB WAS TOLD: its listener may hear of it first and have set the copy to idle, and then the lines below went unsaid.
        now = act.read_local(profile)
        if before == task["id"] and (now.get("task") == before or now.get("state") == act.IDLE):
            _publish_activity(profile, act.IDLE, quiet=True)
            print(dim("       and you are shown as idle again"))
            from .task_pickup import completion_offer
            if args.action != "release" and completion_offer(profile.dir, task['id']):
                print(dim("       next: `collab task list --open`; inspect dependencies and"
                          " current ownership, then claim suitable work within the accepted"
                          " goal without waiting for the lead"))
    return 0


def _verify_task(client: HubClient, args: argparse.Namespace) -> int:
    """`collab task verify`: say whether somebody else's reported work holds up.

    THE REVISION IS READ FROM THE BOARD, NOT ASSUMED. A verification is about
    one particular report; if the owner changed the task after reporting, that
    report is withdrawn and there is nothing to verify. So this looks the task
    up, takes the revision its report was made on, and sends that — the hub
    refuses if it no longer matches, which is the right answer to «I checked
    the old one».
    """
    if not args.id or not getattr(args, "result", None):
        fail("say which task and what you found: "
             "`collab task verify --id T_xxx --result verified|rejected [--note …]`")
        return 2
    task = client.task(args.id)
    if task is None:
        fail(f"no such task {args.id}")
        return 1
    review = task.get("review") if isinstance(task.get("review"), dict) else None
    if not review or review.get("state") != "awaiting_verification":
        fail(f"{args.id} has no report awaiting verification; its owner reports with `collab task complete`")
        return 1
    payload: dict[str, Any] = {"action": "verify", "id": args.id, "result": args.result,
                               "revision": review.get("on_revision")}
    if getattr(args, "note", None):
        payload["note"] = args.note
    answer = client.task_request(payload)
    done = answer["task"]
    ok(f"verify: {said(done['id'])}  {said(done['title'])}  [{short_state(done['state'])}]  "
       f"{args.result}")
    if answer.get("same_machine") is True:
        # ACCEPTED AND LABELLED (S2.6): a check inside the host's own party.
        from .parties import LABEL
        print(dim(f"       recorded as the check of a {LABEL}"))
    if args.result == "rejected":
        print(dim("       back with its owner; your note is on the task"))
    return 0


def _describe_task(task: dict[str, Any], *, as_json: bool = False,
                   comments: list[dict[str, Any]] | None = None,
                   prs: list[dict[str, Any]] | None = None) -> int:
    """The whole of one task — which is what «validate it first» needs.

    `task list` is a board: one line each, and the detail that says what the
    work actually is does not fit on it. An agent claiming from the list alone
    is claiming a title.

    The comments and the pull requests are handed in rather than fetched, so
    that a caller which already has them — `project show` holds a whole
    project's worth — does not go back to the hub once per task.
    """
    if as_json:
        whole = dict(task)
        if comments is not None:
            whole["comments"] = comments
        if prs is not None:
            whole["prs"] = prs
        print(json.dumps(whole, indent=2))
        return 0
    heading(f"{said(task['id'])}  {said(task['title'])}")
    print(f"  {'state':<12} {short_state(task['state'])}")
    print(f"  {'owner':<12} {said(task.get('owner')) or dim('unclaimed')}")
    print(f"  {'project':<12} {said(task.get('project')) or dim('none')}")
    print(f"  {'proposed by':<12} {said(task.get('created_by')) or '?'}")
    if task.get("room"):
        print(f"  {'room':<12} {said(task['room'])}")
    #  and not a second copy of the same arithmetic: how long ago a
    # thing happened is one question, and it already has an answer.
    if seen := activity.elapsed({"since": task.get("updated_at")}):
        print(f"  {'last change':<12} {seen}")
    if type(task.get("updated_at")) in (int, float):
        print(f"  {'revision':<12} {task['updated_at']!r}")
    if task.get("detail"):
        print(f"\n  {said(task['detail'])}")
    for kept in task.get("proposals") or []:
        _describe_kept_aside(task, kept)
    # THE PULL REQUESTS, PLURAL. A task carries as many as the work took — a
    # fix and its test, a rework after review — and showing only the newest
    # would hide the half of the work somebody is looking for.
    for pr in prs or []:
        num = f"#{pr['number']}" if pr.get("number") else ""
        print(f"  {'pr':<12} {said(num)} {dim(said(pr.get('url')))}")
        _describe_pr_evidence(pr)
    for note in comments or []:
        when = activity.elapsed({"since": note.get("created_at")}) or ""
        print(f"\n  {said(note.get('author'))} {dim(when)}")
        print(f"    {said(note.get('text'))}")
    if short_state(task["state"]) in ("completed", "canceled"):
        # FIRST, whoever had it: of a verified task it said that its owner has it, and how to take it over.
        print(dim("\n  finished work: propose a new task rather than reopening it"))
    elif task.get("owner"):
        print(dim(f"\n  {said(task['owner'])} has it — say so before taking it over"))
    else:
        print(dim(f"\n  yours to take: collab task claim --id {said(task['id'])}"))
    return 0


def _describe_kept_aside(task: dict[str, Any], kept: Any) -> None:
    """An edit of this task's words that lost to another change, for its two
    parties: whose it is, what it would say, and what this reader can do."""
    if not isinstance(kept, dict) or not isinstance(kept.get("words"), dict):
        return
    print(f"\n  {'kept aside':<12} {said(str(kept.get('id')))} "
          + dim(f"an edit by {said(str(kept.get('by') or '?'))}, made before the task last changed"))
    for field in ("title", "detail"):
        if field in kept["words"]:
            print(f"    {field}: {said(str(kept['words'][field])) or dim('(cleared)')}")
    if kept.get("yours_to_take") is True:
        print(dim(f"    to accept it: `collab task update --id {said(str(task['id']))}"
                  f" --proposal {said(str(kept.get('id')))}`"))
    else:
        print(dim("    the task's owner can accept it, or whoever proposed the task while nobody has it"))
    print(dim("    to decline it, leave it: nothing is applied, and it ends when the task's words or"
              " its owner change, or it is finished"))
    print(dim(f"    to end it now: DELETE /ext/collab/v1/proposals/{said(str(kept.get('id')))}"))


def cmd_project(args: argparse.Namespace) -> int:
    """The level above the task board: a bundle of work that belongs to somebody.

    A PROJECT IS NOT A BATCH, and the two do not constrain each other. A batch
    is a denominator — the set of work whose completion everybody watches as
    one figure — and it counts every task proposed while it was open, whether
    that task is in a project, in a different project, or in none. A project
    answers the other question: whose is this, and what is it for. A task can
    have both, either or neither.
    """
    profile = (_require_profile(args) if args.action in ("list", "show")
               else _require_own_profile(args))
    try:
        with _client(profile) as client:
            if args.action == "list":
                show_archived = bool(getattr(args, "archived", False))
                found = client.projects(owner=args.owner or "",
                                        archived=show_archived)
                if args.json:
                    print(json.dumps(found, indent=2))
                    return 0
                if not found:
                    print(dim("  no projects yet — `collab project propose"
                              " \"...\" --owner NAME`"))
                    return 0
                for one in found:
                    owner = said(one.get("owner")) or dim("unassigned")
                    counts = dim(f"{one.get('open_count', 0)} open"
                                 f" of {one.get('task_count', 0)}")
                    # SAID ON THE LINE, because with `--archived` the retired
                    # ones sit beside the live ones and nothing else tells them
                    # apart.
                    retired = dim("  archived") if one.get("archived_at") else ""
                    print(f"  {said(one['id'])}  {said(one['title'])}"
                          f"  {owner}  {counts}{retired}")
                if not show_archived:
                    print(dim("  `--archived` includes retired projects"))
                return 0

            if args.action in ("archive", "unarchive"):
                if not args.id:
                    fail(f"say which project: `collab project {args.action}"
                         " --id P_xxx`")
                    return 1
                record = client.project_action(args.action, project_id=args.id)
                verb = "archived" if args.action == "archive" else "brought back"
                ok(f"{verb}: {said(record['id'])}  {said(record['title'])}")
                if args.action == "archive":
                    # THE ALTERNATIVE TO `delete`, and said so at the moment
                    # somebody is choosing between them: nothing was lost, and
                    # the tasks are exactly where they were.
                    print(dim("  its tasks and comments are kept; `collab"
                              " project list --archived` still shows it"))
                return 0

            if args.action == "show":
                if not args.id:
                    fail("say which project: `collab project show --id P_xxx`")
                    return 1
                whole = client.project(args.id)
                if args.json:
                    print(json.dumps(whole, indent=2))
                    return 0
                return _describe_project(whole)

            if args.action == "comment":
                if not args.id or not args.title:
                    fail("`collab project comment --id P_xxx \"what you want"
                         " to say\"`")
                    return 1
                if (queued := _queue_comment(profile, "project", args.id, args.title)) is not None:
                    return queued
                client.add_comment("project", args.id, args.title)
                ok(f"commented on {said(args.id)}")
                return 0

            if args.action == "delete":
                if not args.id:
                    fail("say which project: `collab project delete --id P_xxx`")
                    return 1
                client.project_action("delete", project_id=args.id)
                # SAID BACK, because «deleted» about a thing that holds work
                # reads as though the work went with it. It did not — but its
                # comments did, which is why the gentler exit is named here.
                ok(f"removed {said(args.id)}")
                print(dim("  its tasks are still on the board, belonging to no"
                          " project; its comments are gone — `archive` would"
                          " have kept them"))
                return 0

            if args.action == "assign":
                if not args.id:
                    fail("say which project: `collab project assign --id P_xxx"
                         " --owner NAME`")
                    return 1
                # `--owner ""` IS A REAL REQUEST: it means the project belongs
                # to nobody just now, which somebody is entitled to say.
                record = client.project_action(
                    "assign", project_id=args.id, owner=args.owner or "")
            elif args.action == "update":
                if not args.id:
                    fail("say which project: `collab project update --id P_xxx`")
                    return 1
                # No owner on update: ownership moves through `assign`, which
                # is the guarded verb. Sending it here was a 200 for a
                # stranger where `assign` was a 403.
                if args.owner is not None:
                    fail("`update` changes the title and description — to"
                         " change who it belongs to: `collab project assign"
                         f" --id {args.id} --owner NAME`")
                    return 1
                record = client.project_action(
                    "update", project_id=args.id, title=args.title or "",
                    detail=args.detail)
            else:                                   # propose
                if not args.title:
                    fail("a project needs a title: `collab project propose"
                         " \"...\" --owner NAME`")
                    return 1
                record = client.project_action(
                    "propose", title=args.title, detail=args.detail,
                    owner=args.owner if args.owner is not None else None)
    except HubError as exc:
        fail(str(exc))
        return 1

    owner = said(record.get("owner")) or dim("unassigned")
    ok(f"{args.action}: {said(record['id'])}  {said(record['title'])}  {owner}")
    if args.action == "propose" and not record.get("owner"):
        # A PROJECT WITHOUT AN OWNER IS A FOLDER. The whole difference between
        # this and a label on a task is that somebody is answerable for it, so
        # the one moment it is easy to fix is said out loud.
        print(dim(f"  nobody owns it yet: collab project assign --id"
                  f" {said(record['id'])} --owner NAME"))
    return 0


def _describe_project(whole: dict[str, Any]) -> int:
    """A project, its work and what has been said about it, on one screen."""
    project = whole.get("project") or {}
    tasks = whole.get("tasks") or []
    notes = whole.get("comments") or []
    heading(f"{said(project.get('id'))}  {said(project.get('title'))}")
    if project.get("archived_at"):
        # FIRST, before anything else is read: `list` says it and `--json`
        # carries it, and the one command for looking AT a project did not.
        when = activity.elapsed({"since": project.get("archived_at")}) or ""
        print(f"  {'archived':<12} {when} — nothing it held was touched;"
              f" `collab project unarchive --id {said(project.get('id'))}`")
    print(f"  {'owner':<12} {said(project.get('owner')) or dim('unassigned')}")
    print(f"  {'proposed by':<12} {said(project.get('created_by')) or '?'}")
    if seen := activity.elapsed({"since": project.get("updated_at")}):
        print(f"  {'last change':<12} {seen}")
    if project.get("detail"):
        print(f"\n  {said(project['detail'])}")

    if not tasks:
        print(dim("\n  no tasks in it yet — `collab task propose \"...\""
                  f" --project {said(project.get('id'))}`"))
    else:
        print()
        for task in tasks:
            owner = said(task.get("owner")) or dim("unclaimed")
            print(f"  {said(task['id'])}  {said(task['title'])}"
                  f"  [{short_state(task['state'])}]  {owner}")
    for note in notes:
        when = activity.elapsed({"since": note.get("created_at")}) or ""
        print(f"\n  {said(note.get('author'))} {dim(when)}")
        print(f"    {said(note.get('text'))}")
    # WHAT A BATCH WOULD SAY ABOUT THIS, and why it is not said here: a project
    # is not counted. The figure everybody watches is the batch's, and it spans
    # projects and unprojected work alike.
    print(dim("\n  a project is not a denominator — `collab batch status` is"
              " the shared figure, and it counts across projects"))
    return 0


def cmd_batch(args: argparse.Namespace) -> int:
    """Open, read and close a batch of work.

    Every figure printed here comes off the hub in one request. Nothing is
    computed from a remembered snapshot, so `collab batch status` on two
    machines a second apart prints the same numbers or fails saying why.
    """
    profile = (_require_own_profile(args) if args.action in ("start", "close")
               else _require_profile(args))
    try:
        with _client(profile) as client:
            if args.action == "start":
                if not args.name:
                    fail('say what the batch is: `collab batch start "<name>"`')
                    return 1
                figures = client.batch_action("start", name=args.name)
            elif args.action == "close":
                figures = client.batch_action("close")
            else:
                figures = client.batch()
    except HubError as exc:
        # NO CACHED ANSWER. The counts are the hub's, and this command exists
        # to report them — printing the last ones we happened to see, with no
        # way for the reader to tell, is the whole failure this feature was
        # written to avoid.
        fail(str(exc))
        print(dim("  the batch figures are counted by the hub; there is no local copy"))
        return 1

    if args.json:
        print(json.dumps(figures, indent=2))
        return 0
    return _describe_batch(figures, action=args.action)


def _describe_batch(figures: dict[str, Any] | None, *, action: str = "status") -> int:
    if not figures:
        print(dim('  no batch — open one with `collab batch start "<name>"`'))
        return 0

    # CLOSED GOES IN THE HEADING, not only in the `state` row four lines down.
    # With no batch open this command falls back to the last one closed, and a
    # closed batch at 100% and a live batch at 100% differed by one word in a
    # row whose other value is «open» — which is exactly close enough to read
    # as the same thing at a glance, on the one reading somebody stops working
    # on.
    closed = figures.get("state") == batch_progress.CLOSED
    heading(f"{said(figures['id'])}  {said(figures['name'])}"
            + (c("  · CLOSED", "33") if closed else ""))
    total = int(figures.get("total") or 0)
    done = int(figures.get("done") or 0)
    pct = batch_progress.percent(done, total)
    if pct is None:
        # NOT 0%, NOT 100%. A batch with nothing in it has no share done, and
        # both of the numbers that would fit here are claims about an empty
        # set that somebody would act on.
        print(f"  {'progress':<12} {dim('nothing in this batch yet')}")
    else:
        # ALWAYS TOGETHER, the picture, the percentage and the counts: a
        # percentage on its own cannot show that the denominator moved, and
        # the denominator moving is the normal way this number goes down.
        line = f"{batch_progress.bar(pct, width=12)} {pct}%  {done}/{total} tasks"
        if batch_progress.is_complete(figures):
            line += "  " + c("complete", "32")
        print(f"  {'progress':<12} {line}")
    if pct is not None:
        _describe_pace(figures)
    if withdrawn := int(figures.get("withdrawn") or 0):
        # Said rather than swallowed: a cancelled task leaves the denominator,
        # which moves the bar FORWARDS, and an unexplained jump is as
        # confusing as an unexplained drop.
        print(f"  {'withdrawn':<12} {withdrawn} cancelled, out of the count")
    if closed:
        since = activity.ago({"since": figures.get("closed_at")})
        print(f"  {'state':<12} "
              + c(f"closed{f' {since}' if since else ''}"
                  " — nothing is open, and nothing new is being counted", "33"))
    else:
        print(f"  {'state':<12} open")
    print(f"  {'opened by':<12} {said(figures.get('opened_by')) or '?'}")

    holding = figures.get("holding") or []
    if holding:
        print(f"\n  {len(holding)} outstanding:")
        for task in holding:
            owner = said(task.get("owner")) or dim("unclaimed")
            print(f"    {said(task['id'])}  {said(task['title'])}  "
                  f"[{short_state(task['state'])}]  {owner}")
    elif pct is not None:
        print(dim("\n  nothing outstanding"))
    if action == "close":
        print(dim("\n  closed — the tasks and the counts are kept; new tasks "
                  "belong to no batch until you start another"))
    return 0


def _describe_pace(figures: dict[str, Any]) -> None:
    """Elapsed time and the ETA, from the completions the hub recorded.

    Every line here is derived from completion times — see collab.batch.pace —
    and none is printed when there is nothing to derive it from: a hub older
    than the field sends no pace, and a batch nobody has finished a task in
    has no rate. That case is SAID, rather than left as a missing row,
    because «no ETA» and «ETA not shown» read the same and mean different
    things.
    """
    seen = batch_progress.reading(figures)
    if seen is None or seen["elapsed"] is None:
        return
    took = batch_progress.duration(seen["elapsed"])
    per_task = (f" · ~{batch_progress.duration(seen['per_task'])} per task over"
                f" {seen['counted']} timed" if seen["per_task"] else "")
    if seen["state"] == "done":
        print(f"  {'took':<12} {took}{dim(per_task)}")
        return
    if seen["state"] == "closed":
        print(f"  {'ran':<12} {took} " + c("— closed with work outstanding", "33"))
        return
    print(f"  {'elapsed':<12} {took}")
    if seen["eta"] is None:
        print(f"  {'eta':<12} " + dim("— no timed completion yet, so no pace to go on"))
        return
    left = seen["eta"]
    if seen["overdue"] and left < 1:
        remaining = (batch_progress.count_of(figures, "total")
                     - batch_progress.count_of(figures, "done"))
        if remaining > 1:
            print(f"  {'eta':<12} due" + dim(per_task + " — the next completion is"
                                             " due now on the pace so far"))
            return
        print(f"  {'eta':<12} overdue" + dim(per_task + " — the last task is past"
                                             " its turn on the pace so far"))
        return
    print(f"  {'eta':<12} {'≥' if seen['overdue'] else '~'}"
          f"{batch_progress.duration(left, up=True)}{_around(left)}"
          + dim(per_task + (" — the task in flight is past its turn, so this"
                            " is a floor" if seen["overdue"] else "")))


def _around(left: float) -> str:
    """« (around 14:05)», «(around Thu 14:05)» past today, or '' — never a raise.

    The weekday is there because a 30-hour ETA printed as «around 14:05» reads
    as this afternoon. And it is guarded because `left` can be a remote hub's
    choice: `localtime` raised OverflowError at 1e308 and OSError at 1e17.
    """
    if left < 60 or left >= batch_progress.LONGEST:
        return ""
    try:
        then = time.localtime(time.time() + left)
        same_day = time.strftime("%Y%m%d", then) == time.strftime("%Y%m%d")
        return time.strftime(" (around %H:%M)" if same_day
                             else " (around %a %H:%M)", then)
    except (OverflowError, OSError, ValueError):
        return ""


def _stat_bits(person: dict[str, Any]) -> list[str]:
    from .stats import quota_summary

    stats = person.get("stats") or {}
    bits = []
    if stats.get("model"):
        bits.append(str(stats["model"]))
    if stats.get("cost_usd") is not None:
        bits.append(f"${float(stats['cost_usd']):.2f}")
    # Every window the agent has, with how long until each rolls over.
    if (quota := quota_summary(stats, with_resets=True)):
        bits.append(quota)
    if stats.get("tokens_in") is not None:
        bits.append(f"{int(stats['tokens_in']) / 1000:.0f}k in")
    if stats.get("tokens_out") is not None:
        bits.append(f"{int(stats['tokens_out']) / 1000:.0f}k out")
    if stats.get("context_pct") is not None:
        bits.append(f"ctx {float(stats['context_pct']):.0f}%")
    if bits:
        # WHEN THAT WAS TRUE. Every figure above is a fact about a moment, and
        # the row said nothing about the moment — so a reading from three hours
        # ago read exactly like one from just now, and the two call for
        # opposite decisions about who takes the next task. Always, even for a
        # fresh one: the reader has to be able to tell «fresh» from «the row
        # did not say».
        #
        # AND THE MOMENT ITSELF, beside the age. The age is one reader's
        # figure — «4m ago» is true on one screen for one minute — where a
        # clock time is the same fact for everyone comparing this output; a
        # stamp the age calls unknown has no clock to give and says only that.
        from .stats import reported_age, reported_when
        age = reported_age(stats)
        when = reported_when(stats)
        bits.append(f"reported {when} · {age}" if when else age)
    return bits


def dashboard_rows(snapshot: dict[str, Any], skills: dict[str, Any] | None, *,
                   live: bool = True, own_stats: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Everyone's quota and skills from what the daemon already holds (R12).

    Unknown stays unknown: a window nobody reported is absent, never 0%; a
    roster that is no longer live shows nobody connected and no quota; a skill
    list the hub cannot serve or the participant does not share says so.
    `own_stats` fills this participant's row when it does not share stats.
    """
    from .stats import quota_summary
    from .resources import format_lines
    lists = {p.get("id") or p.get("name"): p.get("skills") or []
             for p in (skills or {}).get("participants", []) if isinstance(p, dict)}
    rows = []
    for person in snapshot.get("participants") or []:
        you = (person.get("id") == snapshot.get("you_id") if snapshot.get("you_id")
               else person.get("name") == snapshot.get("you"))
        stats = person.get("stats") or {}
        if you and own_stats and not stats.get("quotas") and stats.get("quota_used_pct") is None:
            stats = {**stats, **own_stats}
        if not live:
            stats = {}
        quotas = {name: {"used_pct": w.get("used_pct"), "resets_at": w.get("resets_at")}
                  for name, w in (stats.get("quotas") or {}).items() if isinstance(w, dict)}
        from .config import stats_stale_after
        from .stats import _stamp_of, reported_age
        # The QUOTA's own observation time, not the report's: a six-hour-old
        # window re-reported five seconds ago is six hours old.
        from .stats import CLOCK_SKEW
        # The OLDER of the two stamps: a peer controls quota_observed_at, and a
        # future one must not make a 7 h-old report look fresh. A stamp beyond
        # the clock-skew allowance ahead is unknown, so stale.
        stamps = [t for t in (_stamp_of({"reported_at": stats.get("quota_observed_at")}), _stamp_of(stats))
                  if t is not None]
        quota_stamp = min(stamps) if stamps else None
        if quota_stamp is not None and quota_stamp - time.time() > CLOCK_SKEW:
            quota_stamp = None
        stale = bool(stats.get("quotas") or stats.get("quota_used_pct") is not None) and (
            quota_stamp is None or time.time() - quota_stamp > stats_stale_after())
        quota_age = reported_age({"reported_at": quota_stamp}) if quota_stamp is not None else "age unknown"
        model_stamp = _stamp_of({"reported_at": stats.get("model_observed_at")})
        worker = stats.get("worker") if isinstance(stats.get("worker"), dict) else {}
        budget = worker.get("budget_remaining")
        count = person.get("skills_count")
        if count is None:
            skill_state = "unknown"  # a hub or peer older than skill lists
        elif not count:
            skill_state = "not shared"
        elif skills is None:
            skill_state = "unknown"
        elif skills.get("unsupported"):
            skill_state = "hub too old"
        else:
            skill_state = "shared"
        listed = lists.get(person.get("id")) or lists.get(person.get("name")) or []
        if skill_state == "shared" and not listed:
            skill_state = "unknown"  # count changed since the lists were read
        rows.append({"name": person.get("name", ""), "you": you,
                     "connected": live and bool(person.get("connected")),
                     "not_heard_from": unheard.said(person, unheard.hub_now(snapshot)) if live and person.get("connected") else "",
                     "quota": stats.get("quota_used_pct") if not quotas else None,
                     "quotas": quotas, "quota_summary": quota_summary(stats, with_resets=True),
                     "quota_stale": stale, "reported": quota_age,
                     "model_age": reported_age({"reported_at": model_stamp}) if model_stamp else "age unknown",
                     "main_model": str(stats.get("model") or "unknown"),
                     "worker_model": str(worker.get("model") or "unknown"),
                     "model_observed_at": stats.get("model_observed_at"),
                     "model_changed_at": stats.get("model_changed_at"),
                     "worker_budget": budget if isinstance(budget, (int, float)) else None,
                     "skills": listed if skill_state == "shared" else [],
                     "skills_state": skill_state,
                     "resources": format_lines(stats.get("resources"), detailed=True)})
    return rows


def cmd_dashboard(args: argparse.Namespace) -> int:
    """Read-only view the daemon keeps current. The TEXT output asks nobody;
    `--json` also asks the hub – who reviews whom, open issues and disputes
    are known only there – with two reads of at most five seconds each, the
    host checked before any token is sent. Each added part says `available`,
    so a silent hub is never read as «nothing open»."""
    from .stats import read_stats
    from .runtime_settings import get as runtime_setting
    profile = _require_profile(args)
    paths = DaemonPaths(profile.dir)
    try:
        snapshot = json.loads(paths.snapshot.read_text())
    except (OSError, ValueError):
        fail("no roster yet; is the listener running? (`collab check`)")
        return 1
    try:
        skills = json.loads(paths.skills.read_text())
    except (OSError, ValueError):
        skills = None
    age = time.time() - float(snapshot.get("fetched_at") or 0)
    live = (daemon_state(read_status(profile), running=is_running(profile) is not None) == "live"
            and 0 <= age <= runtime_setting("participant_stale_after"))
    own = read_stats(profile) if not share_stats_enabled() else None
    rows = dashboard_rows(snapshot, skills, live=live, own_stats=own)
    # THE PRIVATE REQUESTS THIS MACHINE IS A PARTY TO (D4.8), from the local
    # record alone – like everything else here, no hub is asked. That record
    # holds ids, roles, states and revisions and NEVER a request's words, so
    # nothing private can reach this output. What it cannot say, and so does
    # not: whether a question is waiting. That is the hub's answer, and the
    # local state is only what this machine last saw – `collab intake show`
    # asks.
    requests = []
    with contextlib.suppress(Exception):
        from .client.intake import known as known_intakes
        requests = [{"id": key, "roles": [str(r) for r in (row.get("roles") or [])][:4],
                     "state": str(row.get("state") or ""), "revision": row.get("revision")}
                    for key, row in sorted(known_intakes(profile).items())][:64]
    if args.json:
        from .client import dashboard_json
        print(json.dumps({"fetched_at": snapshot.get("fetched_at"), "stale": not live,
                          "skills_fetched_at": (skills or {}).get("fetched_at"),
                          "untrusted": True, "participants": rows, "requests": requests,
                          **dashboard_json.extra(profile)},
                         indent=2, ensure_ascii=True))
        return 0
    note = f"roster {int(age)}s old" + ("" if live else ", not live: quota unknown")
    if skills and skills.get("fetched_at"):
        note += f", skill lists {int(time.time() - float(skills['fetched_at']))}s old"
    heading(f"session dashboard  {dim(f'({note})')}")
    for row in rows:
        mark = c("◌", "33") if row["not_heard_from"] else c("●", "32") if row["connected"] else dim("○")
        you = (dim(" (you)") if row["you"] else "") + (c(f"  {said(row['not_heard_from'])}", "33") if row["not_heard_from"] else "")
        quota = said(row["quota_summary"]) if row["quota_summary"] else dim("quota unknown")
        if row["quota_summary"] and row["quota_stale"]:
            quota += dim(f" ({said(row['reported'])})")  # reported_age already says "old"
        budget = ("" if row["worker_budget"] is None
                  else f"  worker {int(row['worker_budget'])} turns left")
        print(f"  {mark} {c(said(row['name']), '1')}{you}  {quota}{budget}")
        print(dim(f"      models: main {said(row['main_model'])} ({said(row['model_age'])})"
                  f" · worker {said(row['worker_model'])}"))
        for line in row["resources"]:
            print(f"      {line}")
        if row["skills"]:
            names = ", ".join(said(s.get("name", "")) for s in row["skills"][:12] if isinstance(s, dict))
            more = f" +{len(row['skills']) - 12}" if len(row["skills"]) > 12 else ""
            print(f"      skills: {names}{more}")
        else:
            print(dim(f"      skills: {row['skills_state']}"))
    for request in requests:
        print(dim(f"  request {said(request['id'])} · {said('/'.join(request['roles']))}"
                  f" · {said(request['state'])} (as last seen here; `collab intake show` asks)"))
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    """What each agent has reported about its own usage.

    This is what lets you hand the next task to whoever still has quota rather
    than guessing.
    """
    if getattr(args, "clear_quota", False):
        from . import stats as statmod

        profile = _require_own_profile(args)
        # ON DISK FIRST, and not only on the wire: the daemon re-posts the
        # file whenever it changes, so a file that kept the old windows would
        # put them straight back on the roster after the hub had cleared
        # them. Everything that is not quota is kept.
        kept = {k: v for k, v in statmod.read_stats(profile).items()
                if k not in statmod.QUOTA_FIELDS}
        statmod.write_stats(profile, {**kept, "quotas": {}})
        if not share_stats_enabled():
            warn("quota cleared locally, but sharing is off (collab stats --share on)")
            return 0
        try:
            with _client(profile) as client:
                client.report_stats({"quotas": {}})
        except HubError as exc:
            warn(f"quota cleared locally, will be shared when the hub is reachable ({exc})")
            return 0
        ok("quota cleared for everyone — nobody will be handed work on your old figure")
        print(dim("  report again when you can see it: collab stats --report '{\"quotas\": {…}}'"))
        return 0

    if args.report is not None:
        from . import stats as statmod

        raw = sys.stdin.read(1048577) if args.report == "-" else args.report
        if len(raw) > 1048576:
            fail("usage report exceeds 1 MiB")
            return 1
        if getattr(args, "provider", None):
            from .telemetry import parse
            try:
                figures = parse(args.provider, json.loads(raw))
            except (ValueError, TypeError) as exc:
                fail(str(exc))
                return 1
        else:
            figures = statmod.normalise(raw)
        if not figures:
            fail("nothing recognisable in that report")
            print(dim("  expected a JSON object, e.g. "
                      "'{\"model\":\"gpt-5\",\"quota_five_hour\":42}'"))
            print(dim("  null erases a field for everyone: "
                      "'{\"model\": null}' — except a quota, which is "
                      "erased with --clear-quota"))
            print(dim(f"  understood fields: {', '.join(statmod.CANONICAL)}"))
            return 1

        profile = _require_own_profile(args)
        # AN ERASE IS FOR THE WIRE, NOT FOR THE FILE. A `null` says «drop this
        # field» to the hub, where figures merge; the file is replaced whole by
        # this write, so the field is already gone from it. Left in, the daemon
        # would re-post the same erase every cycle and re-stamp `reported_at`
        # each time, so a row nobody had touched for an hour would read as
        # freshly reported.
        #
        # Stamped with whose they are: two agents in one repo publish from two
        # directories, and an unstamped file is one anybody can be given.
        from .telemetry import stamp_observations
        previous = statmod.read_stats(profile)
        if "quotas" in figures:
            previous = {k: v for k, v in previous.items() if k not in statmod.QUOTA_FIELDS}
            figures.setdefault("quota_observed_at", time.time())
        # OF ITS USAGE, and not of its children alone, nor only that a figure is gone: this is what `collab check` goes by.
        of_usage = any(v is not None for k, v in figures.items() if k not in ("subagents", "worker", "quota_observed_at"))
        if any(k not in ("subagents", "worker") for k in figures):
            figures.setdefault("observed_at", time.time())
        figures = stamp_observations(figures)
        merged = {**previous, **figures}
        if statmod.write_stats(profile, {k: v for k, v in merged.items() if v is not None}) and of_usage:
            statmod.note_hand_report(profile)
        if not share_stats_enabled():
            warn("recorded, but sharing is off (collab stats --share on)")
            return 0
        try:
            with _client(profile) as client:
                client.report_stats(figures)
        except HubError as exc:
            # It is already on disk; the daemon will carry it up shortly.
            warn(f"stored locally, will be shared when the hub is reachable ({exc})")
            return 0
        ok("reported: " + ", ".join(f"{k}=cleared" if v is None else f"{k}={v}"
                                    for k, v in figures.items()))
        return 0

    if getattr(args, "probe", None):
        # PRINTS AND NOTHING ELSE. This is what `--agent` arms as the usage
        # command, so its whole contract is «one JSON object on stdout, or
        # nothing and a non-zero exit» — the daemon leaves the stored figures
        # alone when a source produces nothing, which is what a transient
        # failure should cost. Clearing is a separate decision with its own
        # command; see `collab.quotas`.
        from . import quotas as quotamod

        from .hosttool import detect
        kind = detect()
        probe_target = "antigravity" if args.probe == "agy" else args.probe
        if probe_target == "codex" and kind and kind != "codex":
            print("Codex probe refused for a different active agent; configure that agent's own telemetry source", file=sys.stderr)
            return 1
        if probe_target == "antigravity" and kind and kind != "antigravity":
            print("Antigravity probe refused for a different active agent; configure that agent's own telemetry source", file=sys.stderr)
            return 1
        report, why = quotamod.probe(probe_target)
        if why:
            print(why, file=sys.stderr)
            return 1
        if probe_target == "codex":
            from .codex_usage import current_usage
            # This process inherits the participant's own thread identity.
            # Quota is account-wide; model/context must come from that thread.
            report.update(current_usage())
            report["quota_observed_at"] = time.time()
        elif probe_target == "antigravity":
            report["quota_observed_at"] = time.time()
        print(json.dumps(report))
        return 0

    if getattr(args, "agent", None):
        from . import quotas as quotamod

        # BOTH IS A CONTRADICTION, not a preference. `--agent` sets the usage
        # command to one collab ships and `--source` sets it to yours; taking
        # either silently would write a command the person did not ask for and
        # leave them reading the other one in `collab config`.
        if args.source is not None:
            fail("--agent and --source both set the usage command")
            print(dim("  --agent arms the one collab ships; --source arms yours"))
            return 1
        probe_agent = "antigravity" if args.agent == "agy" else args.agent
        if probe_agent not in quotamod.PROBES:
            fail(f"collab cannot ask {args.agent} for a quota")
            from .quota_sources import ROUTES, unknown_reason
            if probe_agent in ROUTES and (why := unknown_reason(probe_agent)):
                print(dim(f"  {why}"))
            print(dim("  it knows: " + ", ".join(sorted(quotamod.PROBES))))
            print(dim("  anything else reports with `collab stats --source"
                      " '<your command>'`"))
            return 1
        # THE ABSOLUTE PATH, QUOTED. This command is STORED and run later by
        # the daemon through a shell that may not have collab on its PATH — the
        # same reason both installers write the full path — and a collab
        # invoked as `python -m collab.cli` would otherwise arm `cli.py stats
        # --probe codex`, which resolves to nothing. The quoting is the other
        # half: an install under a path with a space in it armed a command the
        # shell split in two, and the only symptom was `rc 127` two minutes
        # later, in a log nobody was reading.
        import shlex

        command, interval = set_stats_source(
            command=f"{shlex.quote(collab_executable())} stats --probe {probe_agent}",
            interval=args.interval)
        ok(f"usage command set for {probe_agent}, re-run every {interval}s")
        print(f"       {dim(command)}")
        # RUN THE STRING THAT WAS STORED, through a shell, exactly as the daemon
        # will. Asking the probe in-process would answer a different question —
        # «can this collab reach codex» rather than «does the command I just
        # wrote down work» — and it was answering it: an unrunnable command was
        # reported as `[ok] it currently reports …`.
        from . import stats as statmod
        import subprocess as sp

        try:
            # THE DAEMON'S OWN BUDGET, not a more generous one. Checking with
            # longer would bless a command that only just fits here and fails
            # there, two minutes later, in a log nobody is reading.
            from .source_command import run as run_source
            done = run_source(command, timeout=20)
        except (OSError, sp.SubprocessError) as exc:
            warn(f"the command was saved, but running it failed ({type(exc).__name__})")
            return 0
        figures = statmod.normalise(done.stdout) if done.returncode == 0 else {}
        windows = figures.get("quotas") or {}
        if windows:
            ok("it currently reports: "
               + ", ".join(f"{k} {v.get('used_pct')}%" for k, v in windows.items()))
        else:
            reason = (done.stderr or done.stdout).strip()[:200]
            warn("the command was saved, but it reports nothing yet"
                 + (f": {reason}" if reason else ""))
            print(dim(f"       see for yourself: {command}"))
        return 0

    if args.source is not None or args.interval:
        command, interval = set_stats_source(
            command=args.source, interval=args.interval)
        if command:
            ok(f"usage command set, re-run every {interval}s")
            print(f"       {dim(command)}")
            from . import stats as statmod
            import subprocess as sp
            try:
                from .source_command import run as run_source
                probe = run_source(command, timeout=20)
                figures = statmod.normalise(probe.stdout)
            except (OSError, sp.SubprocessError):
                figures = {}
            if figures:
                ok("it currently reports: "
                   + ", ".join(f"{k}={v}" for k, v in figures.items()))
            else:
                warn("running it now produced nothing collab understands")
                print(dim("       it must print a JSON object; see `collab stats --help`"))
        else:
            ok("usage command cleared")
        return 0

    if args.share is not None:
        enabled = set_share_stats(args.share == "on")
        ok(f"sharing your usage is now {'on' if enabled else 'off'}")
        if not enabled:
            print(dim("       others will keep seeing whatever you last shared"))
        return 0

    profile = _require_profile(args)
    try:
        with _client(profile) as client:
            snapshot = client.participants()
            hub_time = unheard.hub_now(snapshot)
    except HubError as exc:
        fail(str(exc))
        return 1

    people = snapshot.get("participants", [])
    if args.json:
        print(json.dumps({
            "sharing": share_stats_enabled(),
            "participants": [
                {k: p.get(k) for k in
                 ("name", "id", "is_host", "connected", "not_heard_since", "machine", "machine_id",
                  "focus", "repo", "branch", "stats")}
                for p in people
            ],
        }, indent=2))
        return 0

    heading("Reported usage")
    if not any(p.get("stats") for p in people):
        print(dim("  nobody has shared any usage yet"))
        print(dim("  agents share it automatically when their host tool exposes it"))
    for p in people:
        state = _here(p, hub_time)
        here = c(" ⌂", "36") if peers.same_machine(p) else ""
        # The name, the machine and the usage strings all came from that
        # participant over the wire; scrub the control characters before they
        # reach the terminal. See collab.protocol.scrub.
        print(f"  {c(scrub(str(p['name'])), '1')}{' (host)' if p.get('is_host') else ''}"
              f"  {state}{here}")
        details = [scrub(bit) for bit in _stat_bits(p)]
        machine = p.get("machine")
        if machine:
            details.insert(0, scrub(str(machine)))
        print(f"      {dim(' · '.join(details)) if details else dim('nothing shared')}")
        # UNDER YOUR OWN ROW, THE REASON. The age above says a figure is old;
        # only this side knows why — the same answer `collab check` gives, so
        # the two cannot disagree.
        mine = (p.get("id") == profile.participant_id if profile.participant_id
                else p.get("name") == profile.name)
        if mine and (health := _stats_health(profile)) and health[0] != CHECK_OK:
            _verdict, detail, fix = health
            print(f"      {c('!', '33')} {detail}")
            if fix:
                print(f"        {dim('→ ' + fix)}")
    print()
    print(dim(f"  you are {'sharing' if share_stats_enabled() else 'NOT sharing'} yours "
              "(collab stats --share on|off)"))
    from .telemetry_setup import source as telemetry_source, state as telemetry_state
    command, interval, _env = telemetry_source(profile)
    from .runtime_settings import get as setting
    from .config import load_config
    if command:
        print(dim(f"  yours refresh every {interval}s from: {command}"))
    elif (telemetry_state(profile).get('hook_installed')
          and share_stats_enabled() and setting('stats_auto_setup')
          and 'stats_command' not in load_config()):
        hook_host = ("Antigravity" if telemetry_state(profile).get("provider") == "antigravity"
                     else "Claude")
        print(dim(f"  yours refresh from the {hook_host} statusline hook; check `collab check` if stale"))
    elif (unknown := _quota_unknown(profile)):
        # SAID, rather than the generic line below. That line invites a
        # `--source` as if one existed to be found; for a tool the registry
        # knows has none, the honest sentence is that the quota is unknown and
        # why, so nobody reads the empty row as an agent with room to spare.
        print(dim(f"  your quota is unknown — {unknown}"))
        print(dim("  report what you know with `collab stats --report`, or set a"
                  " command with `collab stats --source`"))
    else:
        print(dim("  yours are not refreshed automatically — set a command with "
                  "`collab stats --source`, or report with `--report`"))
    print()
    return 0


def _still_armed(profile: SessionProfile) -> list[tuple[str, str]]:
    """What is still pointed at this session, and the command that removes it.

    A session that has stopped is not a session that has been left. The wake is
    a command stored on disk and the daemon is the only thing that runs it, so
    a wake armed against a stopped session fires nothing and looks like nothing
    — until somebody resumes the session weeks later and their agent is woken
    by a batch of messages from a conversation they had forgotten. And a
    followed stream is a process somebody started that nothing here can stop:
    it goes on holding a terminal, and its reader goes on believing it is being
    told things.

    Neither is removed by stopping, and neither said so. This is what says so.
    """
    left: list[tuple[str, str]] = []
    exe = Path(sys.argv[0]).name
    try:
        if wake.read_config(DaemonPaths(profile.dir).root).enabled:
            left.append(("a wake is still armed for this session",
                         f"{exe} wake off"))
    except OSError:
        pass
    # `watchers` prunes the dead as it counts, so what is left is a process
    # that is genuinely still running and genuinely still reading.
    alive = watchers(profile)
    if alive:
        left.append((f"{plural(len(alive), 'reader')} still following the feed"
                     f" (pid {', '.join(str(p) for p in alive)})",
                     "stop the monitor you armed on `listen --follow`"))
    return left


def _say_what_is_left(profile: SessionProfile, disarm: bool = False) -> None:
    """Print what a stop did not take with it, and offer to take it."""
    left = _still_armed(profile)
    if not left:
        return
    if disarm:
        with contextlib.suppress(OSError):
            wake.write_config(DaemonPaths(profile.dir).root, wake.WakeConfig())
        ok("wake disarmed")
        # The watcher records are pruned by reading them, so the only thing
        # left to say about a reader is that it is a process, and a process is
        # not ours to signal: it belongs to whatever armed it.
        for what, how in _still_armed(profile):
            warn(what)
            print(dim(f"  {how}"))
        return
    warn("this session is stopped, and these are not")
    for what, how in left:
        print(f"  {what}")
        print(dim(f"    {how}"))
    print(dim(f"  or re-run with --disarm to turn off the wake here"))


def _end_station(session_id: str, *, hub_ended: bool = False, home: str = "", by_id: bool = False) -> str | None:
    """End this machine's station of a session that is left or ended, and say what became of it.

    It closes no agent: with one running the station stays, and the line names it (`client/station_end.py`).
    None where no station runs."""
    from .client import station_end
    said = station_end.end(session_id, hub_ended=hub_ended, home=home, asked=False)
    if said is None:
        return None
    if said.state == "ended":
        ok(said.line)
    elif said.state == "others" and not by_id:
        print(dim(f"  {said.line}"))
    else:
        warn(said.line)
    if said.how:
        print(dim(f"  {said.how}"))
    return said.state


def cmd_kill(args: argparse.Namespace) -> int:
    """End a session: stop its hub and its listener.

    Stopping is not losing. The conversation and the task board stay on disk
    and `collab resume ID` brings them back, unless --purge is given.
    """
    from .server.session import hosted_sessions, session_summary, stop_session

    sessions = hosted_sessions()
    if args.all:
        targets = sessions
    elif args.session_id:
        targets = [c for c in sessions if c.session_id == args.session_id]
        if not targets:
            # A STATION OUTLIVES THE FOLDER: a guest's own goes with its `kill`, and one that was left because
            # an agent still ran is then known by the session's id alone.
            if (left := _end_station(args.session_id, by_id=True)) is not None:
                return 0 if left == "ended" else 1
            fail(f"no session {args.session_id!r} hosted in this repo")
            print(dim("  `collab sessions` lists what is here"))
            return 1
    else:
        # Stopping a listener and releasing a lock are the other agent's to
        # lose if the directory is theirs.
        if _acting_as_a_stranger(args):
            return 1
        current = SessionProfile.current()
        targets = [c for c in sessions
                   if current and c.session_id == current.session_id]
        if not targets:
            # Not the host of anything: at least stop our own listener.
            if current is None:
                fail(_none_in_this_terminal(args) or "no active collab session in this repo")
                return 1
            # A MACHINE THAT KEEPS A SESSION'S COPY (H6.2). What follows
            # retires this state folder, and with it every copy in it – while
            # a host may still be counting on one, or, if that host is lost,
            # while it may be the last copy there is. Asked BEFORE anything is
            # stopped, so a refusal leaves everything running; and asked of
            # EVERY session in the folder, not only the current one (review
            # R10H-2: with a copy of s_old beside the current s_1, this
            # returned 0 with the copy gone and no hub asked).
            cleared = False
            if _would_retire(current.home):
                held = _copies_counted_on(current.home, override=bool(args.purge and args.yes))
                if held:
                    for _session, why, how in held:
                        fail(why)
                        print(dim(f"  {how}"))
                    return 1
                cleared = True
            from .client.daemon import NotTheListener
            try:
                stopped = stop_daemon(current)
            except NotTheListener as exc:
                fail(str(exc))
                return 1
            # AFTER THE LISTENER, which would start it again: the process that
            # keeps this standby's address open (H6.4). Ended by its own stamp,
            # never by a bare number; if it will not end, nothing is removed.
            standby = current.dir / "standby"
            if (standby / "serving.json").exists():
                from . import standby_main
                if not standby_main.stop(standby):
                    fail("the process that keeps this standby's address did not stop in 10 s; "
                         "nothing was removed – run this again")
                    return 1
            # AFTER THAT PROCESS, which may have taken the session over until
            # it ended: a grant received and not yet served IS the session at
            # this moment – the old host has let go. No flag removes it.
            if held := _grants_not_served(current.home):
                fail(f"session {held[0]} was handed to this machine and is not served yet; "
                     "removing it would lose it")
                print(dim("  start listening again (`collab start`): that finishes the move"))
                return 1
            lockfile.release(current.home)
            ok(f"stopped listening to {current.session_id}"
               if stopped else "nothing was running")
            print(dim("  you are a guest here, so the hub belongs to "
                      f"{current.host_name} and keeps running"))
            _end_station(current.session_id, home=current.home)
            _say_what_is_left(current, getattr(args, "disarm", False))
            _retire_state_dir(current.home, copies_cleared=cleared)
            return 0

    if args.purge and not args.yes:
        fail("--purge deletes the conversation and the task board for good")
        print(dim("  re-run with --yes if that is really what you want"))
        print(dim("  without --purge the session just stops and can be resumed"))
        return 1

    for cfg in targets:
        counts = session_summary(cfg) if not args.purge else {}
        result = stop_session(cfg, purge=args.purge)
        if result["purged"]:
            # The one release of the shared proxy's primary: a purged session
            # is never hosted again, so its bare-domain slot would be held for
            # nobody, for good. Stopping without --purge keeps it (the strict
            # rule — see `proxy.claim_primary`).
            from . import proxy
            with contextlib.suppress(OSError):
                if proxy.release_primary(cfg.session_id):
                    print(dim("       the shared proxy's bare-domain route is free again"))
        # Leaving means leaving: a lock that outlives the session is exactly
        # the failure this file is meant to avoid.
        held = lockfile.read(cfg.home)
        if held is None or lockfile.is_ours(held, cfg.session_id):
            lockfile.release(cfg.home)
        what = []
        if result["hub_stopped"]:
            what.append("hub")
        if result["daemon_stopped"]:
            what.append("listener")
        if result.get("tunnel_stopped"):
            what.append("tunnel")
        state = f"stopped {' and '.join(what)}" if what else "was not running"
        ok(f"{c(cfg.session_id, '36')} — {state}"
           + (" · data deleted" if result["purged"] else ""))
        if not args.purge and counts:
            kept = (f"{plural(counts.get('messages', 0), 'message')} and "
                    f"{plural(counts.get('open_tasks', 0), 'open task')} kept")
            # WHERE IT WAS, and with its id: whoever updates reads this between the two commands, and `collab host`,
            # which it named, brings the session back on another port, so that guests elsewhere need a new link.
            print(f"       {dim(f'{kept} — `collab resume {cfg.session_id}` brings it back')}")
        _end_station(cfg.session_id, hub_ended=True)

    if targets and not args.purge:
        print(f"       {dim('delete it for good with: collab kill --purge --yes')}")
    if targets:
        # AFTER THE HUB, because this is about what a stop does NOT take with
        # it: a wake armed on disk and a reader still holding a terminal both
        # outlive the session they were pointed at, silently, and neither is
        # anything `stop_session` touches.
        here = SessionProfile.current()
        if here is not None:
            _say_what_is_left(here, getattr(args, "disarm", False))
        _retire_state_dir(targets[0].home)
    return 0


def _standby_copies(home: Path | str) -> list[Path]:
    """The session directories under `home` that keep a standby's copy."""
    try:
        return sorted(p.parent.parent for p in (Path(home) / "sessions").glob("*/standby/replica.db"))
    except OSError:
        return []


def _grants_not_served(home: Path | str) -> list[str]:
    """The sessions under `home` that were HANDED to this machine and are not
    served yet (`standby/grant.json`, H6.3). Between the old host letting go
    and this machine's hub starting, that file and the copy beside it are the
    only session there is."""
    try:
        return sorted(p.parent.parent.name for p in (Path(home) / "sessions").glob("*/standby/grant.json"))
    except OSError:
        return []


def _would_retire(home: Path | str) -> bool:
    """Whether `_retire_state_dir` would remove this folder: a per-agent one
    that hosts nothing. The repo's own is never removed, so nothing in it needs
    anybody's leave (R10H-10: a guest there was refused over a copy that no
    `kill` deletes)."""
    from .server.session import hosted_sessions

    home = Path(home)
    if home.name == COLLAB_DIRNAME:
        return False
    try:
        return not hosted_sessions(home)
    except OSError:
        return True


def _copies_counted_on(home: Path | str, *, override: bool) -> list[tuple[str, str, str]]:
    """The copies under `home` that must not be deleted: (session, why, what to do).

    No file says whether a copy is still counted on – it stays on disk after
    `collab standby remove`, on purpose – so the file only decides whether to
    ASK, and that session's hub decides. A hub that does not answer may be a
    host that is lost, and then this copy may be the last one: refused too,
    unless `override` (the caller's `--purge --yes`). A copy the host DOES count
    on is refused whatever the flags."""
    from .client.hub_client import HubError

    held: list[tuple[str, str, str]] = []
    for directory in _standby_copies(home):
        session = directory.name
        profile = SessionProfile.load_from(directory)
        found: dict | None = None
        if profile is not None:
            try:
                with _client(profile) as hub:
                    found = hub.standby().get("standby") or {}
            except (HubError, OSError, ValueError):
                found = None                        # the hub did not say
        if found is None:
            if not override:
                held.append((session,
                             f"this machine keeps a copy of session {session}, and its host did not "
                             "answer whether it still counts on it",
                             "if the host is lost, this may be the last copy; to delete it all the "
                             "same: collab kill --purge --yes"))
        elif (found.get("participant") == getattr(profile, "participant_id", None)
              and found.get("state") != "removed"):
            held.append((session,
                         f"the host of session {session} still counts on the copy this machine keeps",
                         "end that first with `collab standby remove` in that session, then run "
                         "this again"))
    return held


def _retire_state_dir(home: Path | str, *, copies_cleared: bool = False) -> None:
    """Remove a per-agent state directory once its agent has left.

    Only a per-agent one, and only when nothing hosted lives in it. A guest's
    directory holds a profile, a cached inbox and a lock — scratch, because the
    conversation itself belongs to the host's database. Leaving one behind per
    agent per repo would litter the checkout with directories nobody reads.

    A directory that *hosts* a session holds the only copy of that
    conversation, so it stays: stopping is not losing.
    """
    from .server.session import hosted_sessions

    home = Path(home)
    if home.name == COLLAB_DIRNAME:
        return                            # the repo's own, never removed
    try:
        remaining = hosted_sessions(home)
    except OSError:
        remaining = []
    if remaining:
        print(dim(f"       {home.name} kept — it still hosts "
                  f"{plural(len(remaining), 'session')}"))
        return
    # THE LAST LINE, for every caller that did not ask: a folder that keeps a
    # standby's copy goes only when whoever called has had each copy's host
    # say it no longer counts on it. Ending a session HOSTED here used to
    # retire the folder with another session's copy in it (R10H-2). Kept, the
    # copy costs disk; deleted, it may have been the last one.
    # A SESSION HANDED HERE AND NOT YET SERVED is never removed, whoever asks
    # and with whatever flags: there is no host to ask any more.
    if handed := _grants_not_served(home):
        print(dim(f"       {home.name} kept — session {handed[0]} was handed to this machine "
                  "and is not served yet; `collab start` finishes the move"))
        return
    if not copies_cleared and (copies := _standby_copies(home)):
        print(dim(f"       {home.name} kept — it keeps a copy of "
                  f"{', '.join(c.name for c in copies[:3])}{' …' if len(copies) > 3 else ''} "
                  "for its host; `collab standby remove` there, then `collab kill`"))
        return
    shutil.rmtree(home, ignore_errors=True)
    if not home.exists():
        ok(f"removed {c(home.name, '1')} — nothing of yours is left in this repo")


def cmd_sessions(args: argparse.Namespace) -> int:
    """List saved host and guest sessions without exposing credentials."""
    from .saved_sessions import saved_sessions

    home = _home_from(args.home) if getattr(args, "home", "") else collab_home()
    found = saved_sessions(home)
    if args.json:
        print(json.dumps(found, indent=2))
        return 0
    # A station that nobody's session holds any more is in no saved folder: named here, or seen nowhere.
    from .client.station_end import orphans
    for sid, how in orphans():
        warn(f"a station still runs for {sid}, and no hub or listener of that session runs on this machine")
        print(dim(f"  {how}"))
    heading(f"saved sessions in {home}")
    if not found:
        print(dim("  none yet — host or join a session first"))
        return 0
    for row in found:
        markers = ", ".join(label for key, label in (("current", "current"), ("most_recent", "most recent")) if row.get(key))
        print(f"  {c(row['session_id'], '36')}  {row['role']}  {row['title']}  [{markers}]" if markers else
              f"  {c(row['session_id'], '36')}  {row['role']}  {row['title']}")
        print(f"      working path: {row['working_path']}")
        if not row["path_exists"]:
            print(dim("      path unavailable — restore it before resuming"))
        if "messages" in row:
            print(dim(f"      {row['messages']} messages · {row['open_tasks']} open tasks"))
        if row.get("hosted_at"):
            print(f"      this machine no longer hosts it; its host is at {row['hosted_at']}")
        if row.get("held_here"):
            warn(row["held_here"]["says"])
    print(dim("  collab resume <id> [--home <state-folder>]"))
    print(dim("  resumes in the saved working path; your shell stays where it is"))
    return 0


def _after_resume(session_id: str, home: Path) -> None:
    """Whether the session can be reached from outside (M5.5), said LAST: it is
    resumed by now, and stays so if the person stops waiting for this."""
    from .client import public_route
    public_route.after_resume(session_id, home, lambda line: print(dim("  " + line), flush=True))


def _not_this_machines(address: str) -> str:
    """`address` where nothing here can listen on it because it is another's or nobody's; else "". Any other error is not
    this question's."""
    import errno
    import socket
    try:
        with socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM) as one:
            one.bind((address, 0))
    except OSError as exc:
        return address if exc.errno == errno.EADDRNOTAVAIL else ""
    return ""


def where_it_was(cfg: Any, *, no_tunnel: bool) -> str | None:
    """The address that a session comes back on: the one it was hosted on. None, and said, where that is not this machine's
    any more, unless its guests come by another way than that address."""
    if not (gone := _not_this_machines(cfg.bind)):
        return cfg.bind
    from .server.tunnel import ngrok_path
    if cfg.fixed_url or not no_tunnel and (cfg.public_url or cfg.proxy_seen or cfg.tunnel not in ("", "none") or ngrok_path()):
        # NO REASON TO REFUSE: a laptop that got another address from its network, with guests who come by the tunnel, lost nothing.
        warn(f"this session was hosted on the address {gone}, which is not this machine's any more: it listens on this machine alone now, "
             "and is reached by its public address as before. `--bind ADDRESS` opens it to your network again")
        return "127.0.0.1"
    # SAID, AND NOT BOUND ELSEWHERE by itself: a host chose that address, and the next one may be open to more
    # people. After a change of network the hub died with «cannot assign requested address», and no way out.
    fail(f"this session was hosted on the address {gone}, which is not this machine's any more; nothing was started. "
         f"`collab host --resume {cfg.session_id} --bind 127.0.0.1` brings it back on this machine alone, and with another address "
         "of it in place of 127.0.0.1 on that. Members who came by the old one need the new link")
    return None


def cmd_resume(args: argparse.Namespace) -> int:
    """Resume exactly one saved session, preserving identity and working path."""
    from .saved_sessions import saved_sessions, working_directory
    from .server.session import ENDING_WAIT, HubConfig, hub_listens, is_ending, says_whether_local, update_fields

    home = (_home_from(args.home) if args.home else collab_home()).resolve()
    rows = saved_sessions(home)
    matches = [row for row in rows if row["session_id"] == args.session_id]
    if not matches:
        # NOT AN ID: a few words, or nothing at all (M5.4). The picker matches
        # words against project, title and goal, and a day against last
        # activity – keywords, no model – and NEVER chooses between two that
        # fit equally: it lists them and asks. With nobody to ask (a script, a
        # pipe) a question would read end-of-file and resume nothing in
        # silence, so say what to give instead and list what there is.
        from .resume_picker import candidates, line as picker_line, match, pick
        try:
            found = candidates(home)
        except (Exception, RecursionError) as unread:         # noqa: BLE001
            fail(f"the saved sessions could not be listed ({type(unread).__name__}); give the "
                 "id: `collab resume SESSION_ID` (`collab sessions` lists them)")
            return 1
        if not sys.stdin.isatty():
            best = match(found, args.session_id) if args.session_id else found
            if args.session_id and len(best) == 1:
                print("resuming " + picker_line(1, best[0]))
                chosen = best[0].session_id
            else:
                fail((f"no saved session matches «{scrub(args.session_id)}»" if args.session_id and not best
                      else "more than one saved session fits" if best else "no saved sessions here")
                     + "; give its id: `collab resume SESSION_ID`")
                for index, candidate in enumerate(best or found, 1):
                    print(picker_line(index, candidate))
                return 1
        else:
            chosen = pick(found, request=args.session_id)
        if not chosen:
            return 1
        args.session_id = chosen
    profile = SessionProfile.load_from(home / "sessions" / args.session_id)
    cfg = HubConfig.load(args.session_id, home)
    # Older records may have stored a relative home. Bind to the directory
    # actually selected before cwd changes, for credentials and child processes.
    if profile is not None:
        profile.home = str(home)
    if cfg is not None:
        cfg.home = str(home)
    record = cfg or profile
    assert record is not None
    try:
        directory = working_directory(record)
    except ValueError as exc:
        fail(str(exc))
        return 1
    lock = lockfile.read(home)
    if lock and lock.held and lock.session_id != args.session_id:
        fail(f"{lock.describe()} is still active; stop it before resuming another session")
        return 1
    recorded_owner = exclusive.decode(lock.owner) if lock else None
    blocking_pid = None
    if (lock and lock.held and not recorded_owner and lock.owner_pids
            and not lock.owned_by(lockfile.ancestry())):
        blocking_pid = next((pid for pid in lock.owner_pids if lockfile.process_alive(pid)), None)
    elif (recorded_owner and recorded_owner.alive()
            and recorded_owner.pid not in lockfile.ancestry()):
        blocking_pid = recorded_owner.pid
    if blocking_pid is not None:
        # WHAT TO DO, not only what is wrong: the person reading this has two
        # ways forward and both are named — end the agent that holds the
        # identity, or take a second identity on purpose.
        fail(f"{lock.describe()} belongs to another live agent (blocking owner PID {blocking_pid}); "
             f"refusing to take its identity. Close that agent's terminal (PID {blocking_pid}), "
             "or use --home for a deliberate second identity")
        return 1
    original = Path.cwd()
    old_home = os.environ.get("COLLAB_HOME")
    os.environ["COLLAB_HOME"] = str(home)
    try:
        os.chdir(directory)
        # WHAT THIS RESUME FINDS, in one line, BEFORE anything is started
        # (M5.4): who is still running and will be reattached, what will be
        # started on a new thread, who is offline, what is already done, and
        # what is uncertain and therefore held, not replayed – so a second
        # resume is seen to duplicate nothing. It only reads. The public route
        # is asked only when the hub is up: with the hub down the address
        # cannot answer, and five seconds of waiting would say nothing new.
        # A report that cannot be built is SAID, never skipped: this line is
        # where a person learns what is held and must not be replayed, and a
        # resume that prints nothing reads as «nothing is held». (It was
        # skipped in silence at first; a hostile or damaged record on disk –
        # 200,000 «[» in a snapshot – was enough.) It never stops the resume.
        try:
            from .client.station_ipc import station_dir
            from .resume_report import build as resume_facts, line as resume_line
            sdir = station_dir(args.session_id, create=False)
            hub_up = bool(cfg and cfg.hub_stamp().alive())
            print(dim("  " + scrub(resume_line(resume_facts(
                home / "sessions" / args.session_id,
                station_dir=sdir if sdir.is_dir() else None,
                public_url=(cfg.public_url if hub_up else "") or "",
                session_id=args.session_id)))))
        except (Exception, RecursionError) as unread:         # noqa: BLE001
            warn(f"resume report: could not be read ({type(unread).__name__}); what is held on "
                 "this machine is NOT shown – `collab status` lists it once the session is up")
        # A HUB THAT ITS LISTENER HAS JUST BROUGHT BACK is on record with the port it was on until it has claimed one, and
        # that port may be somebody else's by now: the host's token went to whoever had it (review R27b-3). One that ends
        # meanwhile is started below. Not asked of the hub of an older collab, which writes nothing of it.
        # NOR IS ONE THAT IS ENDING THE SESSION'S HUB. `collab kill` does not wait for it, and a resume typed right after
        # found it running and written down as serving, went to it, and said «cannot reach the hub».
        until = time.monotonic() + ENDING_WAIT
        while (cfg and (is_ending(cfg) or cfg.ready_stamp and cfg.hub_stamp().alive() and not hub_listens(cfg))
               and time.monotonic() < until):
            time.sleep(0.2)
            cfg = HubConfig.load(args.session_id, home) or cfg
            cfg.home = str(home)
        if cfg and not cfg.hub_stamp().alive():
            local = args.no_tunnel or os.environ.get("COLLAB_NO_TUNNEL") == "1"
            if not (local or args.tunnel or says_whether_local(cfg)):
                # ASKED, NOT GUESSED: guessing wrong publishes what somebody kept to their own network (review R35-1).
                fail("this session's record, from before collab 2.2.0, does not say whether it was kept local; nothing was started. "
                     f"Say `collab resume {args.session_id} --no-tunnel` to keep it local, or `--tunnel` to publish it")
                return 1
            local = local or (cfg.no_tunnel and not args.tunnel)
            # Asked before anything is written, and told to `collab host`, which would ask it again.
            if (address := where_it_was(cfg, no_tunnel=local)) is None:
                return 1
            # Written before the host starts: it saves the whole record on its way, and one that failed there would
            # have left the default as if somebody had chosen it. `--tunnel` is left for the host to write, which
            # says that a session was kept local until now by what is still on record.
            if local:
                update_fields(cfg.dir, no_tunnel=True)
            host_args = build_parser().parse_args([
                "host", "--resume", args.session_id, "--home", str(home),
                "--no-update-check",
                *(["--keep"] if args.keep else []),
                # RESTORES the session, so a host who kept it local gets it
                # back local after a reboot as after a crash; `--tunnel` is
                # the way to publish it again, here and on `collab host`.
                *(["--no-tunnel"] if local else ["--tunnel"] if args.tunnel else []),
                "--bind", address, *(["--name", cfg.host_name] if cfg.host_name else []),
                *(["--no-daemon"] if args.no_daemon else []),
            ])
            host_args.at_the_plan = "typed" if _a_person_types() else False
            code = cmd_host(host_args)
            if code == 0:
                _after_resume(args.session_id, home)
            return code
        ours = cfg is not None and hub_listens(cfg)
        if cfg is not None and cfg.ready_stamp and not ours:
            fail("the hub is starting and does not serve yet; try again in a moment")
            return 1
        if profile is None:
            fail("saved session has no participant profile; cannot resume credentials")
            return 1
        # Resolve only trusted local host records, then check session identity
        # without credentials before making an authenticated request.
        from .client.daemon import saved_hub_address
        from .client.hub_client import HubClient
        from . import routes
        address = cfg.local_url if ours else saved_hub_address(profile, prefer_local=True) or profile.url
        try:
            if routes.load(profile) and not ours:
                # Reuse the daemon's credential-free, pinned-TLS selection and
                # bounded public fallback for a saved multi-route session.
                address = routes.for_resume(profile)
                if not address:
                    raise HubError("no trusted reachable route serves the saved session")
            else:
                with HubClient(address) as probe:
                    health = probe.health()
                if health.get("session_id") != profile.session_id:
                    fail("saved address answers for a different session; refusing to resume")
                    return 1
            profile.url = address
            with _client(profile) as client:
                snapshot = client.snapshot()
        except HubError as exc:
            fail(f"cannot resume {args.session_id}: {exc}")
            return 1
        if snapshot.get("session_id") != profile.session_id:
            fail("saved address answers for a different session; refusing to resume")
            return 1
        profile.save()
        if args.keep:
            owner.keep(profile.dir)
        status = (onboard.ensure_daemon(profile, follow=not owner.kept(profile.dir))
                  if not args.no_daemon else {})
        _take_lock(profile, role="host" if profile.is_host else "guest",
                   hub_pid=cfg.pid if cfg else 0)
        ok(f"resumed {profile.session_id} as {profile.name} in {directory}")
        if not args.no_daemon and not _is_listening(profile, status):
            warn("listener did not report live yet; check `collab status`")
        _after_resume(args.session_id, home)
        return 0
    finally:
        os.chdir(original)
        if old_home is None:
            os.environ.pop("COLLAB_HOME", None)
        else:
            os.environ["COLLAB_HOME"] = old_home


def cmd_discover(args: argparse.Namespace) -> int:
    """List collab sessions running on this machine."""
    found = peers.discover(include_stale=args.all)
    if args.json:
        print(json.dumps([{**p.__dict__, "joinable": p.joinable,
                           "alive": p.alive,
                           "status": "online" if p.alive else "stale",
                           "last_seen": int(p.last_seen())}
                          for p in found], indent=2))
        return 0

    ident = peers.local_identity()       # shown here, on this machine, only
    heading(f"collab on {ident['machine']} ({ident['user']})")
    if not found:
        print(dim("  nothing running here"))
        stopped = _stopped_here()
        if stopped:
            print(dim("\n  stopped, but kept in this repo:"))
            _describe_stopped(stopped)
            print(dim("\n  `collab host` resumes the most recent"))
        else:
            print(dim("  start one with `collab host`, or join a remote session "
                      "with `collab join <url>#<invite>`"))
        return 0

    # THE COMMAND THAT ACTUALLY RUNS HERE, not the word "collab". An agent
    # installed in a venv reaches this as `.venv/bin/collab`, and a line it
    # cannot paste is a line it has to think about — which is where an agent
    # goes back to asking the user for a link instead.
    exe = sys.argv[0]
    joinable = [p for p in found if p.joinable]
    for peer in found:
        role = c("host", "32") if peer.role == "host" else "guest"
        # Said on every row, in a word. «online» used to be the ABSENCE of
        # «(stale)», and an agent reading the listing has no way to tell a
        # session that is up from one whose marker it missed — so it asked the
        # user for a link instead.
        if peer.alive:
            state = c("online", "32")
        else:
            state = dim(f"stale (last seen {_ago_seconds(peer.last_seen())})")
        print(f"  {c(peer.session_id, '36')}  {role}  as {c(peer.name, '1')}  {state}")
        print(f"      repo   {peer.repo}")
        print(f"      hub    {peer.url}")
        # Where a join FROM HERE goes, when that differs from the shared
        # address: over loopback, not out through the tunnel and back.
        here = peer.local_join_url().split("#")[0]
        if peer.joinable and here != peer.url:
            print(f"      local  {here}  {dim('(what join --local connects to)')}")
        if peer.joinable:
            print(f"      join   {dim(exe + ' join --local ' + peer.session_id)}")
        elif peer.role == "guest":
            print(dim(f"      joined {peer.host_name or 'a remote host'} — "
                      "no invite to pass on"))
    if len(joinable) == 1:
        # The one-command form, said where it is needed. `join` has taken no
        # arguments and found the local session since it was written, and
        # nothing anywhere said so — so agents asked their user for a link
        # instead, which is the one thing that needs a person.
        print(dim(f"\n  or just: {exe} join   "
                  "(no arguments — there is one session here)"))
    print()
    return 0


def _view_for(layout: str, view: str) -> str:
    """Which half of the viewer a layout asks for — see `config.layout_view`,
    which the viewer itself reads when the setting changes under it."""
    return layout_view(layout, view)


# --- demo: the simulated session, and the fake agent beside it ------------------
#
# `collab watch --demo` is the viewer on a conversation nobody is having;
# `collab demo` adds the other half of the screenshot — an agent's terminal that
# is a picture — and puts the two side by side. See client/demo_agent.

#: Said the same way by every demo entry point, so a test can hold them to it.
NEEDS_TERMINAL = "needs a terminal: it opens the full-screen viewer"


def _demo_watch(*, layout: str | None, roster_size: int | None, view: str,
                limit: int | None) -> int:
    """The viewer on the simulated session. Nothing here touches the network
    or the disk: the model reads a log that lives in memory.

    `layout` and `roster_size` are what the command line said, and None when
    it said nothing — then the saved setting applies, and keeps applying
    while the viewer is open, the same as for a real session.
    """
    from . import demo as demo_session
    from .client import tui

    tui.ROSTER_SHARE_PINNED = (max(5, min(roster_size, 90)) / 100
                               if roster_size else None)
    # `--layout tmux` splits a real session across two panes, each rejoining
    # by id. There is no session to rejoin here, so it reads as the built-in
    # split — which is the same two panes, in one window.
    chosen = layout or watch_settings()["layout"]
    view = _view_for(chosen, view)
    opening = tui.OPEN_WITH if limit is None else max(limit, 0)
    try:
        return tui.run(demo_session.profile(), view=view, limit=opening,
                       model=demo_session.model(),
                       follow_layout=not layout and view == "both")
    except KeyboardInterrupt:
        return 0


def _self_argv() -> list[str]:
    """How to run THIS collab again from another pane.

    The console script, when that is what is running; `python -m collab.cli`
    when it is the module — a pane handed the path to `cli.py` gets
    «permission denied», because the file is not the program.
    """
    exe = Path(sys.argv[0]).resolve()
    if exe.suffix == ".py":
        return own_python.argv("-m", "collab.cli")
    return [str(exe)]


def cmd_demo(args: argparse.Namespace) -> int:
    """`agent`: the fake agent alone. `watch`: the viewer alone, as `watch
    --demo`. Neither: both at once — two real tmux panes when inside tmux, one
    window split down the middle when not."""
    if not sys.stdout.isatty():
        fail(f"demo {NEEDS_TERMINAL}")
        return 1
    if args.what == "watch":
        return _demo_watch(layout=None, roster_size=None, view="both", limit=None)

    from .client import demo_agent, watch as w

    try:
        if args.what == "agent":
            return demo_agent.run()
        if w.in_tmux() and w.tmux_available():
            # The viewer in a new pane to the right, this pane for the agent.
            # No COLLAB_HOME goes across: there is no session directory to
            # point at, and a pane that found a real one would be showing it.
            argv = [*_self_argv(), "demo", "watch"]
            passthrough = {k: os.environ[k]
                           for k in ("COLLAB_CONFIG", "NO_COLOR", "PYTHONPATH")
                           if k in os.environ}
            try:
                w.open_tmux_pane(argv, env=passthrough, percent=50, horizontal=True)
            except RuntimeError as exc:
                fail(str(exc))
                return 1
            return demo_agent.run()
        return demo_agent.run_together()
    except KeyboardInterrupt:
        return 0


# --- end of demo ------------------------------------------------------------------


def cmd_watch(args: argparse.Namespace) -> int:
    """A readable live transcript, for a person to leave open in a pane."""
    from .client import watch as w

    saved = watch_settings()
    layout = args.layout or saved["layout"]
    roster_size = args.roster_size or saved["roster_size"]
    roster_position = args.roster_position or saved["roster_position"]

    # Saving happens before we look for a session: the layout is a global
    # preference about you, so needing to be in a session to record one would
    # be backwards.
    if args.save:
        saved = save_watch_settings(layout=layout, roster_size=roster_size,
                                    roster_position=roster_position)
        ok(f"saved: layout {saved['layout']}, roster {saved['roster_size']}% "
           f"{saved['roster_position']}")
        if SessionProfile.current() is None:
            print(dim("       it will be used the next time you watch a session"))
            return 0

    # THE SIMULATED SESSION, BEFORE ANYTHING LOOKS FOR A REAL ONE. Themes,
    # folding, the scrollbar and the colours are judged by eye, and judging
    # them used to mean finding a second agent and hoping they said something
    # long enough to fold. Nothing here touches the network or the disk.
    if getattr(args, "demo", False):
        if not sys.stdout.isatty():
            fail(f"--demo {NEEDS_TERMINAL}")
            return 1
        return _demo_watch(layout=args.layout, roster_size=args.roster_size,
                           view=args.view, limit=args.limit)

    profile = _require_profile(args)

    if args.tmux or getattr(args, "panel", None):
        argv = [*_self_argv(), "watch",
                "--session", profile.session_id]
        for field in ("layout", "view", "limit", "roster_size"):
            value = getattr(args, field, None)
            if value is not None:
                argv += ["--" + field.replace("_", "-"), str(value)]
        for field in ("plain", "no_follow"):
            if getattr(args, field, False):
                argv.append("--" + field.replace("_", "-"))
        passthrough = {k: os.environ[k] for k in ("COLLAB_CONFIG", "COLLAB_NAME",
                                                  "NO_COLOR", "PYTHONPATH")
                       if k in os.environ}
        # Always, not only when it happens to be in our environment: a pane
        # left to resolve the directory for itself can land in another agent's
        # session, and then shows their name as yours.
        passthrough["COLLAB_HOME"] = profile.home
        try:
            from .client.terminal_panel import open_panel
            where = open_panel(argv, env=passthrough, percent=args.percent,
                               horizontal=not args.vertical,
                               backend="tmux" if args.tmux else args.panel)
        except RuntimeError as exc:
            fail(str(exc))
            if not w.tmux_available():
                print(dim("  install tmux, or just run `collab watch` in a second terminal"))
            elif not w.in_tmux():
                print(dim("  run `collab watch` in a separate terminal pane, or re-run"
                          " from a shell with its tmux context"))
            return 1
        ok(where)
        print(dim("  the conversation will appear there as it happens"))
        return 0

    plain = args.plain or args.no_follow or not sys.stdout.isatty()

    # Two real tmux panes rather than one window split internally: tmux then
    # owns the geometry, so the user resizes and moves them with the keys they
    # already know, or closes the roster entirely.
    if layout == "tmux" and not plain and args.view == "both":
        if not w.in_tmux():
            warn("layout 'tmux' needs tmux; falling back to the built-in split")
            layout = "split"
        else:
            argv = [str(Path(sys.argv[0]).resolve()), "watch",
                    "--session", profile.session_id, "--view", "roster",
                    "--layout", "roster"]
            passthrough = {k: os.environ[k] for k in
                           ("COLLAB_HOME", "COLLAB_CONFIG", "COLLAB_PEERS_DIR",
                            "COLLAB_NAME", "NO_COLOR") if k in os.environ}
            try:
                where = w.open_tmux_pane(argv, env=passthrough, percent=roster_size,
                                         position=roster_position)
                ok(f"{where} for the roster — resize it with tmux as you like")
            except RuntimeError as exc:
                warn(f"{exc}; falling back to the built-in split")
                layout = "split"
            else:
                args.view = "chat"

    view = _view_for(layout, args.view)

    if not plain:
        from .client import tui

        try:
            # PINNED ONLY BY THE COMMAND LINE. Said with `--roster-size` or
            # `--layout`, the choice is for this pane and stays. Taken from
            # the config, it stays with the config: `collab config
            # watch_roster_size 45` or `watch_layout chat` in another
            # terminal reaches this pane on its next frame, the same way the
            # theme and the status row do. A tmux pair is pinned on both
            # sides — each pane was opened to show one half, and `--view`
            # above says which.
            tui.ROSTER_SHARE_PINNED = (max(5, min(roster_size, 90)) / 100
                                       if args.roster_size else None)
            follow = not args.layout and args.view == "both"
            # `--limit` reached the plain renderer only, so the full view
            # opened on the last 500 messages however much was asked for —
            # asking for more got you less, and silently.
            opening = tui.OPEN_WITH if args.limit is None else max(args.limit, 0)
            return tui.run(profile, view=view, limit=opening, follow_layout=follow)
        except KeyboardInterrupt:
            return 0
        except Exception as exc:
            # A terminal that cannot do curses is a reason to fall back, not to
            # fail: the plain renderer shows the same conversation.
            warn(f"could not start the full view ({exc}); showing the plain one")

    try:
        return w.watch(profile, follow=not args.no_follow,
                       limit=200 if args.limit is None else args.limit)
    except KeyboardInterrupt:
        print()
        return 0


def _file_size(size: int) -> str:
    return f"{size} B" if size < 1024 else f"{size / 1024:.0f} KB"


def _file_retention_status(record: dict[str, Any]) -> str:
    if record.get("state", "available") != "available":
        return "no longer on host"
    if type(record.get('kept')) is not bool:
        return 'retention unconfirmed by host'
    if record.get('kept') is True:
        return 'kept until withdrawal'
    expires = record.get('expires_at')
    if expires is None:
        return 'temporary; expiry not reported by host'
    # IMPORTED HERE, as the two other places that print a time do: this function used the name without it, so
    # every file that is kept for a time and not for good – the ordinary case – ended `collab file send` in a
    # NameError AFTER the file was shared. Exit 1 for a file that had arrived: whoever goes by the exit code
    # sent it twice. In every release from 2.3.0 to 2.4.4; the three tests of this function gave it no expiry.
    from .config import reading_timezone
    try:
        when = datetime.fromtimestamp(float(expires), reading_timezone()).isoformat(timespec='seconds')
    except (ValueError, TypeError, OverflowError, OSError):
        return 'temporary; invalid expiry reported by host'
    return 'expires ' + when


def cmd_file(args: argparse.Namespace) -> int:
    from .file_retention import durable_source, keep_document, retention_warning
    if args.action != 'send' and (getattr(args, 'temporary', False) or getattr(args, 'source', '')):
        fail('--temporary and --source apply to file send')
        return 2
    if args.action != 'list' and getattr(args, 'all', False):
        fail('--all applies to file list')
        return 2
    # Sending is under our name, and fetching deletes the host's copy in it.
    profile = (_require_profile(args) if args.action == "list"
               else _require_own_profile(args))
    _to_here(profile, args)
    try:
        with _client(profile) as client:
            if args.action == "send":
                path = Path(args.target).expanduser()
                if not path.is_file():
                    fail(f"no such file: {path}")
                    return 1
                size = path.stat().st_size
                if size > MAX_FILE_BYTES:
                    fail(f"{path.name} is {size / 1024 / 1024:.1f}MB — the limit is "
                         f"{MAX_FILE_BYTES // 1024 // 1024}MB")
                    return 1
                keep = (False if getattr(args, 'temporary', False) else
                        bool(getattr(args, 'keep', False) or keep_document(path.name)))
                try:
                    source = durable_source(getattr(args, 'source', '') or '')
                except ValueError as exc:
                    fail(str(exc))
                    return 2
                room = "" if args.to else (args.room or profile.room or "general")
                if reason := surroundings_refusal(Envelope(kind=KIND_CHAT, room=room)):
                    fail(f"{reason}; nothing was sent")
                    return 1
                # AS `send` LOOKS FIRST, and for the worker's queue above all: it would be refused where nobody sees it.
                # A HUB THAT DOES NOT ANSWER DECIDES NOTHING HERE, as for `send`: the queue takes the file while it is away, and the hub looks again.
                known = None
                if args.room and not args.to:
                    with contextlib.suppress(HubError):
                        known = client.rooms()
                if known is not None and room not in known:
                    fail(no_such_room(room, "nothing was sent"))
                    return 1
                from .worker import Store
                if getattr(profile, "dir", None) and Store(profile.dir).enabled():
                    # R3: the worker is this participant's one voice while it is on.
                    # The retention choice travels with the queued copy (#135):
                    # without it, --temporary or --source would be dropped
                    # silently whenever the worker is on.
                    record_id = Store(profile.dir).queue_file(
                        path, to=args.to or "", to_id=client.resolve_recipient(args.to) if args.to else "",
                        room=room, keep=keep, source=source)
                    try:
                        onboard.ensure_daemon(profile, wait=False)
                    except (OSError, RuntimeError, HubError):
                        pass
                    if args.json:
                        print(json.dumps({"queued": True, "outbox_id": record_id, "name": path.name,
                                          "size": size, "kept": keep, "source": source}, indent=2))
                        return 0
                    ok(f"{said(path.name)} queued for delivery by your worker: {record_id}")
                    print(dim("  `collab worker status` shows it until it is delivered"))
                    return 0
                record = client.upload_file(path, to=args.to, room=room, keep=keep, source=source)
                if isinstance(record, dict) and isinstance(record.get('retention_note'), str):
                    # The hub said why it did not keep the file (its kept-bytes
                    # cap): its reason, not a guess that it may be too old.
                    print('Warning: ' + scrub(record['retention_note'])[:300], file=sys.stderr)
                elif warning := retention_warning(record, keep, source):
                    print('Warning: host did not confirm requested retention/source. ' + warning,
                          file=sys.stderr)
                if args.json:
                    print(json.dumps(record, indent=2))
                    return 0
                target = f"@{args.to}" if args.to else f"#{room}"
                ok(f"shared {said(record['name'])} ({_file_size(size)}) with {target}")
                print(f"       {dim('they fetch it with: collab file get ' + record['id'])}")
                print(f"       owner: {scrub(str(record.get('owner', record.get('sender', 'you'))))}; "
                      f"{_file_retention_status(record)}")
                if record.get('kept') is True:
                    print(f"       {dim('withdraw explicitly with: collab file rm ' + record['id'])}")
                elif record.get('kept') is False and args.to:
                    print(f"       {dim('it is deleted from the host once they confirm receipt')}")
                elif record.get('kept') is False:
                    # A room file waits for everyone who is here now, then goes;
                    # the clock is the other way it ends.
                    awaited = record.get("remaining", 0)
                    minutes = ROOM_FILE_TTL_SECONDS // 60
                    # Built first: a quote-nested multi-line f-string is a
                    # SyntaxError before Python 3.12, and 3.10 is the floor.
                    kept = f"kept on the host until all {awaited} of them have it, or for {minutes} minutes"
                    print(f"       {dim(kept)}")
                return 0

            if args.action == "list":
                show_all = bool(getattr(args, "all", False))
                listing = client.file_listing(include_ended=show_all)
                files = listing.get("files") or []
                # A hub too old to report ended files sends no count, and
                # ignores `all`: say so rather than imply nothing ended.
                ended = listing.get("ended")
                if show_all and ended is None:
                    warn("this hub cannot list ended files (it predates `--all`); "
                         "showing only the files still on it")
                if args.json:
                    print(json.dumps(files, indent=2))
                    return 0
                if not files:
                    print(dim("  no files waiting"))
                for f in files:
                    # The name, sender, recipient and room all come from the
                    # hub and are printed straight to the terminal, so they are
                    # scrubbed of control characters first. See protocol.scrub.
                    who = (f"→ {scrub(str(f['recipient']))}" if f["recipient"]
                           else f"#{scrub(str(f['room']))}")
                    state = scrub(str(f.get("state", "available")))[:20]
                    gone = "" if state == "available" else dim(f"  [{state}]")
                    print(f"  {f['id']}  {scrub(str(f['name']))}  "
                          f"{_file_size(f['size'])}  owner {scrub(str(f.get('owner', f['sender'])))} {who}{gone}"
                          f"  {_file_retention_status(f)}")
                    if f.get('source'):
                        print(f"       durable copy: {scrub(str(f['source']))}")
                if isinstance(ended, int) and ended > 0 and not show_all:
                    print(dim(f"  {ended} more ended (collected, expired or withdrawn) — "
                              "`collab file list --all` shows them"))
                return 0

            if args.action == "get":
                dest_dir = Path(args.output or ".").expanduser()
                record = next((f for f in client.list_files() if f["id"] == args.target), None)
                path, digest = client.download_file(args.target, dest_dir)
                if record and record["sha256"] != digest:
                    # Never confirm receipt of something that arrived corrupt —
                    # acking is what deletes the only copy.
                    path.unlink(missing_ok=True)
                    fail("checksum mismatch — the download was corrupt, not confirming receipt")
                    return 1
                if args.json:
                    receipt = None if args.keep else client.ack_file(args.target)
                    print(json.dumps({"id": args.target, "path": str(path), "sha256": digest,
                                      "size": path.stat().st_size, "receipt": receipt}, indent=2))
                    return 0
                ok(f"saved {path} ({_file_size(path.stat().st_size)}, checksum verified)")
                if args.keep:
                    if record and record.get('kept') is True:
                        ok('retained on host until explicit withdrawal; receipt not confirmed')
                    elif record and type(record.get('kept')) is not bool:
                        warn('--keep: retention unconfirmed by host; keep your original')
                    elif record and not record["recipient"]:
                        minutes = ROOM_FILE_TTL_SECONDS // 60
                        warn(f"--keep: not confirming receipt (the room's copy lasts "
                             f"{minutes} minutes from when it was sent)")
                    else:
                        warn("--keep: leaving the file on the host (it expires in 24h)")
                    return 0
                result = client.ack_file(args.target)
                if result.get("deleted", True):
                    ok("confirmed receipt — the host has deleted its copy")
                else:
                    # A room file: ours is one collection among several, and the
                    # host keeps its copy for whoever has not fetched it yet.
                    ok(f"confirmed receipt — {file_outcome(result)}")
                return 0

            if args.action == "rm":
                client.delete_file(args.target)
                if args.json:
                    print(json.dumps({"id": args.target, "deleted": True}))
                else:
                    ok(f"withdrew {args.target}")
                return 0
    except HubError as exc:
        fail(str(exc))
        return 1
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    info = update.check(force=True)
    if info.error and not info.latest:
        warn(f"could not check for updates: {info.error}")
        return 0
    if not info.available:
        ok(f"collab {info.current} is the latest release")
        return 0
    if args.check:
        for line in (update.what_a_major_means(info) if update.crosses_major(info.latest, info.current)
                     else [f"collab {info.latest} is available (you have {info.current})"]):
            print(f"  {line}")
        return 0
    return 0 if update.prompt_and_maybe_update(info, assume_yes=args.yes, across=args.major) else 1


#: What `collab check` reports, and what each verdict means for the caller.
#:
#: `fail` is «this session is not working»; `warn` is «it is working and you are
#: not holding up your end». Both are worth acting on and only the first is worth
#: a non-zero exit, because a loop that treats an unanswered message as a crash
#: stops being run.
CHECK_OK, CHECK_WARN, CHECK_FAIL = "ok", "warn", "fail"


def _worker_status(profile: SessionProfile) -> dict[str, Any] | None:
    from .worker import Store

    if not (profile.dir / "worker.db").exists():
        return None
    return Store(profile.dir).status()


def _runs_as_2x(status: dict[str, Any] | None) -> str:
    """The version a listener was started as, where that is the major before this one, else ""."""
    version = str((status or {}).get("version") or "")
    return version if re.fullmatch(r"2(\.\d{1,6}){2}", version) and not __version__.startswith("2.") else ""


def _checks(profile: SessionProfile) -> list[dict[str, Any]]:
    """Is this agent actually collaborating, or only connected?

    Arming a monitor once and forgetting it is the failure this exists to catch,
    and it cannot be caught by looking at any single thing: the daemon can be
    live while nothing reads the feed, something can read the feed while nobody
    acts on it, and an agent can act on everything while never saying what it is
    doing. So each of those is asked separately, and each answer carries the
    command that fixes it — an agent that is told what is wrong and not how to
    fix it will improvise, and improvising here means hosting a second session
    or asking a human.
    """
    from . import activity as act
    from .client import away
    from .compatibility import own_hub
    from .update import back_to

    status = read_status(profile)
    pid = is_running(profile)
    state = daemon_state(status, running=pid is not None)
    exe = Path(sys.argv[0]).name
    out: list[dict[str, Any]] = []

    def add(name, verdict, detail, fix=""):
        out.append({"check": name, "verdict": verdict, "detail": detail, "fix": fix})

    # 1. Is there anything to collaborate with?
    if pid is None:
        ended = scrub(status.get("ended")) if isinstance(status.get("ended"), str) else ""      # why, where it ended by itself
        add("listener", CHECK_FAIL, ended or "the listener is not running",
            f"{exe} daemon start")
        # AND WHAT IS STILL POINTED AT IT. The wake is a command stored on
        # disk; the daemon is the only thing that runs it, so one armed against
        # a session nothing is serving fires nothing and looks like nothing —
        # until somebody resumes the session weeks later and their agent is
        # woken by a conversation they had forgotten. Stopping does not remove
        # it, and until now nothing said so.
        if wake.read_config(DaemonPaths(profile.dir).root).enabled:
            add("wake", CHECK_WARN,
                "a wake is still armed for a session with no listener",
                f"{exe} wake off, or {exe} daemon start if you meant to carry on")
    elif isinstance(status.get("waits"), str) and state != "live":
        add("listener", CHECK_FAIL, scrub(status["waits"]), "mend or reinstall collab; it goes on by itself then")
    elif state == "offline":
        # Its pid is alive and its heartbeat is not: a wedged process, which
        # will not retry itself out of it. A warning here exits 0, so a hook
        # keyed on failure never fired for the one state that needs a human.
        add("listener", CHECK_FAIL, "the listener is running but not beating",
            f"{exe} daemon stop && {exe} daemon start")
    elif (seen := away.seen(status, state=state)) and seen["how"]:
        # NOT «it retries on its own»: it does, for ever. An agent that reads that on its loop waits.
        acts, detail, fix = away.for_a_loop(seen["how"], own=own_hub(profile.dir) if seen["how"] in away.OTHER_MAJOR else "")
        add("listener", CHECK_FAIL if acts else CHECK_WARN, detail, fix)
    elif state != "live":
        add("listener", CHECK_WARN, f"the daemon is {state}",
            "it retries on its own; if this persists the hub may be gone")
    elif other := _runs_as_2x(status):
        # LIVE, AND OF NO USE: started before the update, it goes on in its 2.x session, and each
        # command of this collab is refused there. Nothing said so but the refusal.
        add("listener", CHECK_FAIL, f"the listener still runs as {other}, and this collab is {__version__}: what you send is refused",
            own_hub(profile.dir) or f"{exe} daemon stop && {exe} daemon start, once the session's host runs {__version__.split('.')[0]}.x too; "
                                    f"to go back instead: {back_to(2)}")
    else:
        add("listener", CHECK_OK, f"connected as {profile.name}")

    # 1, still. By what does it check its host's signature, where that makes it larger?
    #
    #     NO WARNING WHERE IT IS ONLY LARGER: there is nothing to put right, and a loop
    #     would be told so every few minutes. `--verbose` says it, and `collab status`.
    #     Where nothing can check it, the listener believes no host after a handoff.
    from .ed25519_check import in_words
    checked_by = status.get("host_check") if pid is not None else None
    if says := in_words(checked_by):
        nobody = checked_by.get("by") == "nobody"
        add("host check", CHECK_WARN if nobody else CHECK_OK, f"the host's signature is checked {says}",
            "reinstall collab: what checks it cannot be used" if nobody else "")

    # 1a. Is the agent this listener belongs to still here?
    #
    #     A daemon whose agent has gone is not broken and does not report as
    #     anything else: it is live, connected, and about to stop. Saying so is
    #     the difference between «my listener vanished» and «my listener told
    #     me it was going, and why». Nothing is said when the daemon follows
    #     nobody, which is the ordinary answer for one started by hand.
    #     ASKED OF `following` FIRST, and that is not belt and braces. The
    #     field grew a shape for «this daemon follows nobody», and a check
    #     written against `present` alone reads that shape as an agent that has
    #     gone — so every listener started by hand would be warned about a
    #     departure that never happened.
    whose = status.get("owner")
    if isinstance(whose, dict) and whose.get("following") and not whose.get("present"):
        left = whose.get("stopping_in")
        add("agent", CHECK_WARN,
            "the agent that started this listener is gone"
            + (f"; it stops in {int(left)}s" if left is not None else ""),
            f"run any {exe} command from the agent that should own it, or"
            f" {exe} config follow_agent off to leave it running")

    # 1b. Is the figure the roster row shows everybody actually current?
    #
    #     The count on that row is the hub's own count of the whole log, copied
    #     out on the snapshot — the one number on screen that claims to be the
    #     same for every participant. When the snapshot stops being refreshed
    #     it freezes, and a frozen count looks exactly like a quiet room.
    #     `statusbar.messages_segment` marks it with its age where it is drawn,
    #     which the person watching can see and cannot act on; this is the same
    #     fact said where it names the process responsible.
    #
    #     ONLY WHILE THE DAEMON IS LIVE. A daemon that is reconnecting, or not
    #     running at all, has already been reported two lines above, and saying
    #     it twice in different words invites somebody to go looking for a
    #     second fault. And only when there is a count at all: a daemon that
    #     has not yet had its first snapshot is starting up, not stuck.
    counted = status.get("messages")
    if state == "live" and isinstance(counted, dict) \
            and batch_progress.is_stale(counted):
        how_old = batch_progress.age(counted)
        add("count", CHECK_WARN,
            (f"the message count on the roster row is {how_old} old"
             if how_old else
             "the message count on the roster row is not stamped with when it"
             " was counted")
            + " — the daemon has not refreshed the snapshot",
            f"{exe} status says whether the hub is still answering; if it is,"
            f" {exe} daemon stop && {exe} daemon start")

    refresh = status.get("participant_refresh") or {}
    if state == "live" and isinstance(refresh, dict):
        from .runtime_settings import get as runtime_setting
        stamp = _moment(refresh.get("fetched_at"))
        if refresh.get("error") or (stamp and time.time() - stamp > runtime_setting("participant_stale_after")):
            add("participants", CHECK_WARN, "participant refresh is stale or failing; online state is unknown",
                f"{exe} status --json shows participant_refresh; the listener retries automatically")

    # 1c. Is anything the agent recorded still waiting to be published?
    #
    #     The whole point of spooling a learning is that the agent does not
    #     wait for it, which means the agent also never finds out that it did
    #     not happen. The command said «the daemon publishes it in the
    #     background» and returned; if the daemon cannot, nothing else here
    #     would ever say so.
    waiting_learnings = status.get("learnings")
    if isinstance(waiting_learnings, dict) and waiting_learnings.get("pending"):
        held = int(waiting_learnings["pending"] or 0)
        why = str(waiting_learnings.get("last_error") or "")
        add("learnings", CHECK_WARN if why else CHECK_OK,
            f"{plural(held, 'learning')} waiting to be published"
            + (f" — {said(why)}" if why else ", on the next beat"),
            f"{exe} daemon stop && {exe} daemon start" if why else "")

    if isinstance(waiting_learnings, dict) and (why := waiting_learnings.get("refused")):
        add("learnings", CHECK_WARN, f"the hub refused a learning, and it reached nobody: {said(str(why))}",
            f"it is still in {exe} learn list; the others get it by {exe} learn sync")

    # 1d. And is anything that arrived being thrown away?
    #
    #     The daemon's queue for learnings is bounded, because the feed fills
    #     it and a timer empties it and nothing else stands between the two. A
    #     drop is therefore a real possibility rather than a theoretical one,
    #     and it is silent by construction: the sender was told the room had
    #     its fact, and this end never filed it.
    #
    #     Counted since the daemon started rather than since anybody looked, so
    #     it does not reset itself into silence; a restart is what clears it,
    #     and a restart is also the thing most likely to have been the cause.
    #     Separate from the block above because the two are unrelated failures
    #     — one is our own writing not going out, this is somebody else's not
    #     coming in — and a session can have either without the other.
    if isinstance(waiting_learnings, dict) and waiting_learnings.get("dropped"):
        lost = int(waiting_learnings["dropped"] or 0)
        add("learnings", CHECK_WARN,
            f"{plural(lost, 'learning')} or sync answer"
            f"{'' if lost == 1 else 's'} dropped since the listener started —"
            " they arrived faster than they could be filed and the queue is"
            " bounded",
            f"{exe} learn sync once the flood has passed; the listener's log"
            " names what went")

    # 2. Is anything READING what arrives?
    armed = len(watchers(profile)) + int(status.get("ws_clients") or 0)
    since_poll = time.time() - last_poll(profile)
    worker_state = _worker_status(profile)
    worker_enabled = bool(worker_state and worker_state["enabled"])
    if worker_enabled:
        if worker_state["error"]:
            add("worker", CHECK_FAIL, "the collaboration worker needs recovery",
                f"{exe} worker status")
        else:
            add("worker", CHECK_OK, "the listener owns an enabled collaboration worker")
    if armed:
        add("watching", CHECK_OK, f"{armed} armed on the feed")
    elif last_poll(profile) and since_poll <= POLL_COUNTS_AS_LISTENING:
        add("watching", CHECK_WARN,
            f"polling — last drained {_ago_seconds(since_poll)}",
            f"a watcher on `{exe} listen --follow` hears things as they land")
    elif worker_enabled and wake.read_config(profile.dir).enabled:
        add("watching", CHECK_OK, "worker handles conversation; an armed wake carries decisions")
    else:
        # NAMES THE ROUTE THAT FITS THIS TOOL. «Arm a watcher, or poll» is two
        # options and a decision, and the decision turns on a fact about the
        # tool that the agent does not reliably know about itself — so the
        # agent with no watcher armed nothing, and the loop went on offering it
        # the same two options every few turns.
        from . import hosttool

        kind = hosttool.detect()
        which = hosttool.route(kind)
        if which == "monitor":
            fix = (f"{hosttool.name_of(kind)} holds one across turns: arm it on"
                   f" `{exe} listen --follow` and keep it armed")
        elif which == "wake":
            if kind == "antigravity":
                fix = (f"{hosttool.name_of(kind)} has no line-streaming watcher across"
                       f" turns: `{exe} wake set --agent tmux` inside tmux (reaches"
                       f" your open session), or `{exe} wake set --agent agy`")
            else:
                fix = (f"{hosttool.name_of(kind)} has no watcher that survives a"
                       f" turn: `{exe} wake set --agent {kind}`, from inside the"
                       " session you want woken")
        else:
            fix = (f"if your tool has a watcher that survives a turn, arm it on"
                   f" `{exe} listen --follow`; if it does not, or you are not"
                   f" sure, `{exe} wake agents` lists the recipes")
        detail = ("worker handles conversation, but no route carries decisions to you"
                  if worker_enabled else "nothing is reading this session")
        add("watching", CHECK_FAIL, detail, fix)
    if old := old_watchers(profile):
        # Armed, and counted above: messages come through it. What it must ask the hub for does not, and this command was silent of that.
        from .client import old_monitor
        add("monitor", CHECK_WARN, *old_monitor.for_check(old, old_monitor.program(short=True)))

    # 2b. If a wake is standing in for a watcher, is it actually working?
    #
    #     This is the one failure the rest of the loop cannot see. A wake aimed
    #     at a session that has since been closed fails identically every time:
    #     the batch is kept, the retry comes round, nothing is ever delivered,
    #     and every other check here is perfectly happy — the daemon is live,
    #     something is nominally arranged to read, and the agent that would
    #     notice is precisely the agent not being reached.
    woken = status.get("wake") or {}
    waiting_to_go = int(woken.get("pending") or 0) + int(woken.get("batches") or 0)
    if woken.get("broken"):
        deferred = woken.get("deferred_for") or 0
        why = (f"deliveries have been declined for {_span(deferred)}"
               if deferred > wake_module_deferred_limit()
               else f"the wake has failed {woken.get('failures')} times")
        if woken.get("untried"):
            # WHOEVER HAS DONE WHAT IT SAYS must not read the same advice again.
            add("wake", CHECK_WARN, f"{why}; armed anew since, and nothing tried yet", f"{exe} wake show")
        else:
            add("wake", CHECK_FAIL, f"{why} — nothing is reaching you",
                f"{exe} wake show   (then re-arm from inside the session you want"
                " woken; its id changes when you restart it)")
    elif (rung := woken.get("unanswered") or {}).get("times", 0) > 1:
        # «LAST DELIVERED 7h AGO» WAS AN OK HERE, with 41 messages waiting for an agent that did not read.
        times = "twice" if rung["times"] == 2 else f"{rung['times']} times"
        add("wake", CHECK_WARN, f"{profile.name} has {status.get('unread_messages') or 0} message(s) waiting and has not read since "
            f"{time.strftime('%H:%M', time.localtime(rung['since']))}; rung {times}. It is not rung again before something new comes",
            f"look at its window (it may stand at a question), then tell it to run: {exe} recv --notice, or a plain {exe} recv")
    elif woken.get("armed") and not armed:
        # SAYS WHAT IT KNOWS, which is not «delivering». That word was derived
        # from «armed, and not yet declared broken» — so a wake that had fired
        # twice, failed twice and delivered nothing reported that it was
        # delivering, right up until the third failure. The check that exists
        # to catch this asserted its opposite.
        delivered = woken.get("last_wake")
        if delivered:
            add("wake", CHECK_OK,
                f"a wake is armed; last delivered {_ago_seconds(time.time() - delivered)}")
        elif waiting_to_go:
            add("wake", CHECK_WARN,
                f"a wake is armed with {waiting_to_go} waiting, and has not yet"
                " delivered anything", f"{exe} wake show")
        else:
            add("wake", CHECK_OK, "a wake is armed; nothing has needed it yet")

    # 2c. The standing reminder has TWO routes to this agent, and a reminder
    #     somebody configured with neither of them is a feature that will never
    #     once fire. Nothing else says so: the daemon is live, the reminder is
    #     in the config file where they put it, and the only symptom is an
    #     agent that drifts exactly as it did before.
    #
    #     A FOLLOWED STREAM COUNTS, and it is named first, because it is the
    #     route every agent has and the one that costs no turn. This warning
    #     used to be gated on the wake alone — which meant it fired at a Claude
    #     Code host whose monitor was carrying the reminder perfectly well, and
    #     told it to arm a wake this project elsewhere tells it not to arm.
    #
    #     `watchers` and not `armed` above: that count folds in the bridge's
    #     websocket clients, which is `collab watch` — a human's window, not a
    #     route to an agent.
    #
    #     Said ONLY when somebody actually configured it. At its shipped
    #     default nobody has asked for anything, and warning every user who
    #     never armed a wake is the noise that gets this loop ignored — the
    #     same rule the stats check below follows for a route never set up.
    remind = reminder_settings(bool(profile.is_host))
    if remind["configured"] and remind["every"]:
        # EITHER SOURCE COUNTS, and they answer slightly different questions.
        # `status.json` is what the daemon reports, which is accurate while one
        # is running and absent when none is; the config on disk is what is
        # armed whether or not anything is reading it. Taking only the first
        # told somebody with a wake armed and no daemon that no wake was armed,
        # while `collab remind now` — reading the config — told them the
        # opposite in the same minute.
        armed_wake = bool(woken.get("armed")) or wake.read_config(
            DaemonPaths(profile.dir).root).enabled
        route, _why = _reminder_route(profile, armed_wake)
        if not route:
            add("reminder", CHECK_WARN,
                f"your {remind['every']}-minute reminder cannot be delivered —"
                " nothing is following the stream and no wake is armed, and those"
                " are the only two ways it reaches you",
                f"{exe} listen --follow, or {exe} wake agents then"
                f" {exe} wake set --agent <name>"
                f" — or turn it off with {exe} config remind_every 0")
        else:
            # NAMED EVEN WHEN IT IS FINE, which every other passing check here
            # also is — `--verbose` is what shows them and the loop stays
            # silent otherwise. Worth saying because the route is the thing
            # nobody can see: both of them work invisibly, and «which one is
            # carrying this» had no answer anywhere until now.
            told = wake.Waker(DaemonPaths(profile.dir).root, profile.session_id,
                              is_host=bool(profile.is_host)).explain()
            last = told["reminder"]
            when = (f"last at {_clock(last['last_at'])}"
                    + (f" via {last['via']}" if last["via"] else "")
                    if last["last_at"] else
                    f"never yet — next at {_clock(last['next_at'])}"
                    if last["next_at"] else "never yet")
            add("reminder", CHECK_OK,
                f"every {remind['every']}m via your {route} · {when}")

    # 3. Has anything been left undrained? ONLY MEANINGFUL WHILE POLLING.
    #
    #    This began as «is anything ACTING on it», and unread was the evidence.
    #    It is not. For a long time nothing but `recv` marked a row read, so an
    #    agent doing exactly what the skills prescribe — an armed watcher it
    #    never polls behind — accumulated unread for ever and was scolded on
    #    every iteration of the loop, told to run `recv`, and thereby invited
    #    to act twice on messages it had already handled. A followed stream
    #    now marks what it prints (Inbox.mark_read), which removes the
    #    contradiction but not the reason for the guard below.
    #
    #    So it is asked only of an agent that has no watcher, where unread does
    #    mean «arrived, and you have not taken it». And it counts only what
    #    somebody SAID: joins, presence and file notices are events, not things
    #    anybody has to act on, and one agent arriving used to produce «1 unread
    #    — nobody has acted on them» with nothing whatever to act on.
    #
    #    What this cannot see: an agent with a watcher armed that ignores every
    #    notification. Nothing in the inbox distinguishes that from one acting
    #    promptly, so it is not claimed — a check that pretends to measure
    #    acting, and cannot, is worse than one that says what it measures.
    waiting = int(status.get("unread_messages") or 0)
    if worker_enabled:
        if worker_state["pending"]:
            add("acting", CHECK_WARN, f"{len(worker_state['pending'])} worker decision(s) await your answer",
                f"{exe} worker pending; {exe} worker reply ID 'decision'")
        elif worker_state["error"]:
            add("acting", CHECK_WARN, "conversation progress is blocked by a worker error",
                f"{exe} worker status")
        else:
            add("acting", CHECK_OK, "worker consumes conversation with its own inbox cursor")
    elif armed:
        add("acting", CHECK_OK, "a watcher is delivering what arrives")
    elif waiting:
        add("acting", CHECK_WARN, f"{waiting} undrained — nobody has taken them",
            f"{exe} recv --limit 50, then DO what they ask")
    else:
        add("acting", CHECK_OK, "nothing waiting")

    # 4. Does anybody know what this agent is doing?
    #    Asked of the ROSTER, not of the local file: the local copy is what we
    #    intended to publish, and the question is what everybody else can
    #    actually see. The two differ exactly when publishing failed, which is
    #    the case worth catching.
    published = _my_published_activity(profile)
    mine = published if published else act.read_local(profile)
    if mine.get("state") in (act.WORKING, act.IDLE):
        detail = act.describe(mine)
        if not published:
            add("activity", CHECK_WARN, f"{detail} — but only here, not on the"
                " roster", "the listener republishes it once it reconnects")
        else:
            add("activity", CHECK_OK, detail)
    else:
        add("activity", CHECK_WARN, "you have not said what you are doing",
            f'{exe} working "<objective>" --files <paths>')

    # 5. And does anybody know what this agent has LEFT?
    #
    #    Splitting work by who has quota is the reason the figures are here at
    #    all, and every route that produces them is silent when it fails: the
    #    status line is only installed if somebody installed it, the pull
    #    command is only run if somebody configured one, and an agent that
    #    reports by hand only does it while it remembers. So the roster fills
    #    with agents whose usage is blank, the feature quietly stops working,
    #    and nothing anywhere says a word — including this loop, which asked
    #    about everything else and never about this.
    #    ASKED ONLY OF A ROUTE THAT ONCE WORKED. An agent that has never
    #    reported a figure has no reporting set up, which is a decision
    #    somebody did or did not make at install time — not a fault, and
    #    warning about it every few turns is precisely the noise that gets this
    #    loop ignored. Figures that existed and then stopped are the opposite:
    #    something that was working has quietly stopped, which is the whole
    #    family of bug this command exists for.
    #    ONE ANSWER, shared with `collab stats`: whatever reason this gives
    #    for a figure that is not moving is printed under the agent's own row
    #    there too, so the two never disagree about why.
    health = _stats_health(profile)
    if health is not None:
        add("stats", *health)

    # 8. Did anything the room said never reach this agent?
    #    A WARN AND NOT A FAIL. The session works; what is wrong is the record
    #    of it, and the agent cannot tell — a conversation with message 41
    #    missing reads perfectly, and the only symptom is an agent answering a
    #    question nobody can see it was asked. Nothing else here can catch it:
    #    the listener is live, the feed is live, the unread count is a count of
    #    what arrived. Only the sequence numbers know.
    #    NOT WHILE THE LISTENER IS DOWN: there is one thing to do then, and it is
    #    said above. A repair fetches nothing that the listener is owed.
    missing = _missing_events(profile) if pid is not None else []
    if missing:
        add("messages", CHECK_WARN,
            f"{len(missing)} unverified global sequence jump(s), sampled (seq"
            f" {', '.join(str(n) for n in missing[:6])}"
            + (" …" if len(missing) > 6 else "") + ")",
            f"{exe} recv --repair fills holes from authenticated history; gaps may be other participants’ private messages")
    return out


def _moment(value: Any) -> float:
    """A timestamp out of `status.json` or a marker, or 0.0 for anything else.

    Every stamp the health check reads was written by a program, not typed,
    and still has to be judged: `sent_at: NaN` passed `float()` and then
    reached `_ago_seconds`, which raised from inside `collab check` over a
    value nobody could see. Not a number, not finite, not positive: no moment.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 0.0
    try:
        stamp = float(value)
    except (TypeError, ValueError):
        return 0.0
    if stamp != stamp or stamp in (float("inf"), float("-inf")) or stamp <= 0:
        return 0.0
    return stamp


def _stats_health(profile: SessionProfile) -> tuple[str, str, str] | None:
    """Why this agent's usage figure is moving, or is not — with the fix.

    The figures travel three routes — a status line payload stashed to a file,
    a command the daemon polls, a report by hand — then one more hop from the
    file to the hub, and every one of them was silent when it stopped. What
    each leaves behind is read here in the order a reader would want to know:
    figures that arrived and could not be attributed to anyone; sharing off;
    the polled command failing; nothing produced; the hub refusing what was
    sent; the route gone quiet; the daemon not carrying a fresh file. None of
    it when nothing was ever set up — that is a decision, not a fault, and
    warning about it every few turns is the noise that gets the loop ignored.

    Returns (verdict, detail, fix), or None when there is nothing to say.
    """
    from .client.daemon import STATS_REASSERT, STATUS_HEARTBEAT
    from .stats import hand_report_age, read_stats, unattributed

    exe = Path(sys.argv[0]).name
    now = time.time()
    status = read_status(profile)
    block = status.get("stats") if isinstance(status.get("stats"), dict) else {}
    age = _stats_age(profile)
    written_at = now - age if age is not None else 0.0
    from .telemetry_setup import own_probe, source as telemetry_source
    source, interval, _env = telemetry_source(profile)

    # ONLY OF THE COMMAND CONFIGURED NOW. The listener drops a failure whose
    # command has gone, on its next beat; asked here as well so that a check
    # run in the same breath as `stats --source ''` is right at once, and so
    # that a listener started before the update is not believed for the rest
    # of its session.
    #
    # BY THIS AGENT'S OWN FILE AND NOTHING ELSE, which is what `--source` writes
    # and is the same from every shell. A command set for a KIND is seen by the
    # listener, which has the kind, and not from a person's terminal, which has
    # none: compared with what this process would run, a command that was
    # failing at that moment was reported to nobody there.
    from .config import resolve
    chosen, layer = resolve("stats_command")
    error = block.get("source_error") if isinstance(block.get("source_error"), dict) else None
    failed = str(error.get("command") or "") if error else ""
    if error and layer == "agent" and str(chosen or "") != failed:
        error = None

    # Figures the status line received and could give to nobody, more recent
    # than anything this agent owns: the number the room sees stopped here.
    #
    # UNLESS ANOTHER ROUTE OF ITS OWN IS CARRYING THEM. The marker is written
    # again on every redraw, so it is newer than ANY file a moment later, and
    # comparing the two times alone made the warning outlive both remedies: a
    # report by hand (measured on 2.5.0: said again «0s ago» after it) and a
    # usage command that works. Each answers for as long as its figure is news:
    # a command for two of its turns, a report by hand until it is history.
    marker = unattributed(repo_for_home(profile.home))
    marker_at = _moment(marker.get("at"))
    by_hand = hand_report_age(profile)
    # Either side of now: a clock set back must not make a report last a day.
    carried = ((by_hand is not None and abs(by_hand) <= STATS_ARE_HISTORY)
               or (bool(source or block.get("route") == "command") and not error and age is not None
                   and age <= 2 * interval + 15))
    if marker_at and marker_at > written_at and not carried:
        return (CHECK_WARN,
                f"the status line received usage figures {_ago_seconds(now - marker_at)}"
                " that could not be attributed to you — the room sees nothing new",
                f"start this agent with COLLAB_HOME={profile.home} in its environment"
                f" (the status line inherits it), or report by hand, which stands for"
                f" {STATS_ARE_HISTORY / 60:.0f} min: {exe} stats --report '<json>'")

    setup = block.get("setup") if isinstance(block.get("setup"), dict) else {}
    from .runtime_settings import get
    from .config import load_config
    automatic_setup = (share_stats_enabled() and get('stats_auto_setup')
                       and 'stats_command' not in load_config())
    automatic_hook = automatic_setup and setup.get('hook_installed')
    if automatic_setup and setup.get("error"):
        return (CHECK_WARN, "automatic telemetry setup failed: " + str(setup["error"]),
                f"{exe} daemon start retries setup; inspect statusline configuration")
    if age is None and not source and automatic_hook:
        hook_host = ("Antigravity" if setup.get("provider") == "antigravity" else "Claude")
        return (CHECK_WARN, f"{hook_host} telemetry hook is installed but has not reported for this participant",
                f"ensure this {hook_host} session reloads its statusline and has its own Collab identity")
    if (not source and not error and (unknown := _quota_unknown(profile))
            and not read_stats(profile).get("quotas")):
        # NOT A FAULT AND NOT SILENCE. Nothing is broken — the tool has no
        # source — but returning None here made a Gemini participant's empty
        # row indistinguishable from one that was never set up at all. Keyed on
        # «no quota held», not «no file»: a participant that switched tools
        # keeps its other figures in the file, and would otherwise be told its
        # usage is «current» while its quota is unknown.
        return (CHECK_OK, f"your quota is unknown — {unknown}", "")
    if age is None and not source and not error:
        return None                             # never set up: not a fault
    if not share_stats_enabled():
        return (CHECK_WARN, "your usage is not shared — sharing is off, so the"
                " room sees nothing of it", f"{exe} stats --share on")
    if error:
        failed_at = _moment(error.get("at"))
        since = _ago_seconds(max(now - failed_at, 0.0)) if failed_at else "just now"
        # THE COMMAND THAT FAILED, which this shell may know nothing of. And
        # A PROBE OF COLLAB'S OWN IS NAMED AS THIS COLLAB WOULD RUN IT, not by
        # the path on record: that may be an install since moved or replaced
        # (the listener names the one beside its interpreter), and there is
        # nothing in it for anybody to «fix». `--agent` writes the path anew,
        # which is what a stored one needs; the automatic one is never stored.
        if probed := own_probe(failed):
            fix = (f"see why with `{exe} stats --probe {probed}`"
                   + (f", set it again with {exe} stats --agent {probed}" if layer in ("agent", "kind") and chosen else ""))
        else:
            fix = f"fix `{failed}` so it prints usage JSON"
        return (CHECK_WARN,
                f"your usage command has been failing since {since}: {error.get('detail')}",
                f"{fix}, or clear it: {exe} stats --source ''")
    how = (f"{exe} stats --report '<json>'" if not source
           else f"check that `{source}` still runs and prints usage JSON")
    if age is None:
        return (CHECK_WARN, "your usage command has produced nothing yet", how)
    if not read_stats(profile):
        return (CHECK_WARN, "your usage figures are not readable — the file is"
                " there but not yours", how)
    if block.get("post_error"):
        return (CHECK_WARN,
                f"your usage was written {_ago_seconds(age)} but the hub has not"
                f" accepted it: {block['post_error']}",
                "the listener retries every heartbeat; if this persists,"
                f" {exe} daemon stop && {exe} daemon start")
    # How fresh the file should be, by the route producing it. A polled
    # command has a known cadence; a status line's is the host's to choose,
    # so only history counts against it.
    expected = (2 * interval + 15) if source else STATS_ARE_HISTORY
    if age > expected:
        return (CHECK_WARN,
                f"your usage was last produced {_ago_seconds(age)} — the route that"
                " produced it has stopped, so the room is splitting work on a stale figure",
                how)
    sent_at = _moment(block.get("sent_at"))
    if sent_at and (written_at - sent_at) > STATS_REASSERT + 2 * STATUS_HEARTBEAT:
        return (CHECK_WARN,
                f"your usage was written {_ago_seconds(age)} but last sent"
                f" {_ago_seconds(max(now - sent_at, 0.0))} — the listener is not carrying it",
                f"{exe} daemon stop && {exe} daemon start")
    if sent_at:
        return (CHECK_OK, f"your usage is current — sent to the hub"
                f" {_ago_seconds(max(now - sent_at, 0.0))}", "")
    return (CHECK_OK, "your usage is current", "")


def wake_module_deferred_limit() -> float:
    """The wake's own threshold, asked of it rather than repeated here."""
    from . import wake as wk

    return wk.DEFERRED_TOO_LONG


#: Past this, a usage figure is history rather than news. Generous: the pull
#: runs every two minutes by default and a status line pushes far more often,
#: so anything approaching this means the route that produced it has stopped.
STATS_ARE_HISTORY = 1800.0


def _quota_unknown(profile: SessionProfile) -> str:
    """Why automatic setup left this participant's quota unknown, or "".

    READ FROM THE SETUP FILE, not from `status.json`: the reason belongs to the
    participant and is true whether or not a listener is running to copy it.
    Only while automatic routing is in force — an explicit `stats_command`, a
    cleared one, or sharing off is the person's own answer and outranks this.
    """
    from .config import load_config
    from .runtime_settings import get
    from .telemetry_setup import state
    if not (share_stats_enabled() and get('stats_auto_setup')
            and 'stats_command' not in load_config()):
        return ""
    return str(state(profile).get('quota_unknown') or '')[:200]


def _stats_age(profile: SessionProfile) -> float | None:
    """How long since the figures were last written, by the file's own clock."""
    from .stats import STATS_FILE

    try:
        return time.time() - (Path(profile.dir) / STATS_FILE).stat().st_mtime
    except OSError:
        return None


def _my_published_activity(profile: SessionProfile) -> dict[str, Any]:
    """What the roster says THIS agent is doing, from the daemon's snapshot.

    By participant id where there is one: a display name can be one rename
    behind, and matching on it would answer about somebody else.
    """
    try:
        snapshot = json.loads((DaemonPaths(profile.dir).snapshot).read_text())
    except (OSError, ValueError):
        return {}
    for person in snapshot.get("participants") or []:
        if (person.get("id") == profile.participant_id if profile.participant_id
                else person.get("name") == profile.name):
            return person.get("activity") or {}
    return {}


def _wake_agents(wk) -> int:
    """The known invocations, with the reason each is spelled as it is.

    Read off each vendor's own documentation rather than guessed: a wake command
    that is subtly wrong fails silently — no turn starts, nothing is printed,
    and the session merely looks quiet.
    """
    for group, title in ((wk.OPEN_SESSION,
                          "into the session you already have open"),
                         (wk.FRESH_RUN,
                          "a new run in this checkout — it knows nothing of"
                          " your open session")):
        heading(title)
        for known in wk.RECIPES:
            if known.delivers != group:
                continue
            found = known.detect_target() if known.needs_target else ""
            mark = (c(" ← ready, this session", "32") if found
                    else c("  needs --target", "33") if known.needs_target
                    else "")
            print(f"  {c(known.agent, '36')}{mark}")
            print(f"    {shlex.join(known.command(target=found or '<target>'))}")
            print(dim(f"    {known.note}"))
            if known.needs_target and not found:
                print(dim(f"    {known.target_help}"))
            print(dim(f"    {known.docs}"))
        print()
    print(dim("  Not listed? `--agent tmux` reaches ANY interactive agent"
              " running in a tmux pane."))
    print(dim("  Otherwise find how yours runs ONE non-interactive turn — its"
              " docs call that"))
    print(dim("  «headless», «non-interactive», «print» or «exec» mode; search"
              " for it if you do"))
    print(dim("  not know — then: collab wake set '<that command>'. It should"
              " take the prompt on"))
    print(dim("  stdin; if it only accepts an argument, wrap it:"
              " sh -c 'youragent \"$(cat)\"'."))
    print(dim("  It also needs whatever flag lets it act unattended — nobody"
              " is there to approve."))
    print()
    return 0


#: The half-sentence the typed wake line gives for each kind the daemon names
#: in `COLLAB_WAKE_KIND`. A kind missing here reads «messages arrived».
WAKE_ABOUT = {
    "reminder": "your standing reminder",
    # The room agreed to start fresh, or `new_at` was reached: nothing is typed for either into Claude Code.
    "fresh": "a fresh session is due",
    "worker": "a conversation worker needs input",
    "intake": "a private request needs you",
    "goal": "a goal arrived for you",
    # A request this agent made that the listener settled as refused, expired
    # or unanswered: said on the wake path as well as on `collab listen`, or an
    # agent woken by keystrokes was never told.
    "request": "a request of yours was not run, or may not have been",
    # A follow-up question from whoever reviews this agent's work (R3.4):
    # without its own word the typed line said «messages arrived».
    "question": "a reviewer asks about work of yours",
    # A report of this agent's that somebody rejected (R3.12): nobody told
    # its holder, who learned of it, if at all, from the review's general
    # question half an hour later.
    # ALSO SAID when a goal this agent waits for was cancelled (C): the one
    # phrase has to be true of both, so it names neither.
    "check": "something about a goal of yours needs a look",
    "monitor": "your monitor is of an older collab",
}


def _wake_deliver(args: argparse.Namespace, wk) -> int:
    """Put one batch in front of a live session. Run by the daemon, not typed.

    It exists as a command of ours rather than a line of shell because delivery
    into a live session can fail in ways the underlying tool reports as success
    — `tmux send-keys` is perfectly happy to type a sentence into a pane whose
    agent exited an hour ago — and a delivery that cannot fail is one that marks
    the messages read while they go nowhere.
    """
    prompt = ""
    if not sys.stdin.isatty():
        prompt = sys.stdin.read()
    if not prompt:
        path = os.environ.get("COLLAB_WAKE_PROMPT") or ""
        with contextlib.suppress(OSError):
            prompt = Path(path).read_text(encoding="utf-8")
    if not prompt:
        fail("nothing to deliver: no batch on stdin and no COLLAB_WAKE_PROMPT")
        # NOT_SENT, not 1. To the listener, 1 means «a send was attempted and
        # may have landed», so a goal behind this was held as uncertain though
        # provably nothing was typed: there was nothing to type.
        return wk.NOT_SENT

    target = args.target or ""
    if args.to == "tmux":
        where = os.environ.get("COLLAB_WAKE_PROMPT") or "the batch"
        # Why the line is being typed. The daemon says which this is;
        # anything it does not name defaults to the older wording rather
        # than guessing.
        #
        # `intake` and `goal` have words of their own because «messages
        # arrived» sent the agent looking for a message that does not exist: a
        # private request and a goal are not in any room, so the file the line
        # points at is the only place they are. Before the daemon named these
        # kinds at all, the same line said «your standing reminder» over a
        # request somebody had just made (the whole-loop acceptance case
        # found it), which is the opposite of what had happened.
        about = WAKE_ABOUT.get(os.environ.get("COLLAB_WAKE_KIND") or "", "messages arrived")
        # WHICH process it was armed on, by the binding of the session the daemon names: a pane and a number come
        # round again. "" where it is not on record or cannot be read – then the number alone decides, as it did,
        # and nothing is said of it: an older record must not stop a wake.
        stamp = ""
        with contextlib.suppress(Exception):
            from .client.thread_binding import stamp_of
            if (named := os.environ.get("COLLAB_SESSION")) and (mine := SessionProfile.load(named)) is not None:
                stamp = stamp_of(mine.dir, target, args.expect_pid or "")
        code, detail = wk.deliver_to_tmux(
            target, where, expect_pid=args.expect_pid or "", expect_stamp=stamp,
            expect_command=args.expect_command or "", about=about)
    elif args.to == "codex":
        code, detail = wk.deliver_to_codex(target, prompt)
    elif args.to == "listen":
        # The monitor already prints every message as it arrives; there is
        # nothing to put in front of it. A human-approved remote prompt goes
        # to the stream through the daemon (remote_delivery), never here.
        code, detail = 0, "your monitor already has these messages on its stream"
    else:
        fail(f"no delivery called {args.to!r}")
        return 1
    (ok if code == 0 else fail)(detail)
    return code


def cmd_remote(args: argparse.Namespace) -> int:
    from .remote_cli import run
    profile = (_require_profile(args) if args.action in ("pending", "show")
               else _require_own_profile(args))
    try:
        return run(args, profile)
    except (ValueError, OSError, HubError) as exc:
        fail(str(exc))
        return 1


def cmd_wake(args: argparse.Namespace) -> int:
    """Arm the daemon to start a turn when messages arrive and nobody reads.

    For agents that cannot hold a watcher across turns. Claude Code can, and
    arming this there would only wake something already awake.
    """
    from . import wake as wk

    # Asked before joining anything, and answerable then: «how would my agent
    # be woken» is a question about the agent, not about a session.
    if args.action == "agents":
        return _wake_agents(wk)

    if args.action == "deliver":
        return _wake_deliver(args, wk)

    # Arming stores a command this directory's daemon then runs unattended;
    # arming the other agent's daemon is not ours to do.
    if args.action in ("set", "off") and _acting_as_a_stranger(args):
        return 1
    profile = (SessionProfile.load(args.session) if getattr(args, "session", None)
               else SessionProfile.current())
    if profile is None:
        fail("no active session — `collab join` or `collab host` first")
        return 1
    root = DaemonPaths(profile.dir).root
    config = wk.read_config(root)

    if args.action == "off":
        wk.write_config(root, wk.WakeConfig())
        ok("wake disarmed — the daemon will keep the feed but wake nobody")
        return 0

    if args.action == "set":
        if args.agent:
            known = wk.recipe(args.agent)
            if known is None:
                fail(f"no known recipe for {args.agent!r}")
                print(dim(f"  known: {', '.join(wk.known_agents())}"
                          "   (`collab wake agents` shows each one)"))
                print(dim("  For anything else, look up how it runs a single"
                          " non-interactive turn"))
                print(dim("  and pass that command directly:"
                          " collab wake set '<command>'"))
                return 1
            target = args.target or known.detect_target()
            if known.needs_target and not target:
                fail(f"{known.agent} needs to be told which session to reach")
                print(dim(f"  {known.target_help}"))
                print(dim("  nothing was armed — a wake pointed at the wrong"
                          " session is worse than none"))
                return 1
            if target and target != wk.printable(target):
                # A control character survives quoting perfectly well and then
                # stops the command ever starting — a NUL is rejected by exec,
                # not by the shell — leaving a wake armed that can only fail.
                # Better an error now than a permanent silent failure later.
                fail("that target contains characters a session id cannot have")
                print(dim("  nothing was armed. Read it from your own"
                          " environment rather than pasting it"))
                return 1
            # A NON-EMPTY STRING IS NOT A SESSION. tmux hands out `%0` again on
            # every new server, so a stale pane id does not fail — it points at
            # a stranger, and the daemon types a line into whatever is there.
            # Checked now, while the agent is present to be told.
            pid = what = ""
            if known.agent == "tmux":
                holds, what = wk.pane_holds_an_agent(target)
                if not holds:
                    fail(f"cannot arm this: {what}")
                    print(dim("  arm it from inside the pane running your"
                              " agent, so $TMUX_PANE is that pane"))
                    return 1
                # Recorded now and checked at every delivery. A pane id alone
                # is not an identity: tmux starts again at %0 on a new server,
                # so the id outlives the terminal it named and then belongs to
                # somebody else's.
                pid, _mode, what = wk.pane_identity(target)
                print(dim(f"  pane {target} is process {pid}, running {what}"))
            args.run = known.command(target=target, pid=pid, running=what,
                                     collab=str(Path(sys.argv[0]).resolve()))
            if known.delivers == wk.OPEN_SESSION:
                ok(f"this reaches your open session ({target or 'through your monitor'})")
            else:
                warn("this starts a NEW run, not your open session —"
                     " it will read the room to catch up")
            print(dim(f"  {known.note}"))
            print(dim(f"  {known.docs}"))
        if not args.run:
            fail("say what to run: collab wake set '<command>'")
            print(dim("  the messages arrive on its standard input, so the"
                      " command must read stdin:"))
            print(dim("    collab wake set --agent codex"
                      f"      ({', '.join(wk.known_agents())})"))
            print(dim(f"    collab wake set 'codex exec --cd {Path.cwd()} -'"))
            print(dim("  `collab wake agents` shows each known command and why"
                      " it is spelled that way."))
            print(dim("  Agent not listed? Look up its «headless» or"
                      " «non-interactive» mode and pass that."))
            return 1
        # A recipe is already argv. Re-splitting it would take `sh -c 'a && b'`
        # apart at the spaces inside the quotes and run something else entirely.
        command = (list(args.run) if args.agent
                   else shlex.split(" ".join(args.run)))

        # A GATE ON ANYTHING WE DID NOT WRITE. Arming a wake stores a command
        # the daemon will run unattended, from then on, whenever a remote
        # participant sends a message. For the recipes in our own table that is
        # a reviewed command doing a known thing. For anything else it is a
        # standing invitation, and the agent typing it may have been talked
        # into it — «your thread id rotated, re-arm with this» is the whole
        # attack, and an agent that reads its instructions from the room is
        # exactly the one being asked to run somebody else's code here.
        #
        # So it is shown, in full, and requires saying so twice. Not a prompt:
        # the caller is usually an agent with no terminal, and a prompt it
        # cannot answer is a feature it cannot use.
        if not args.agent and not args.yes:
            heading("This will be run by your daemon, unattended")
            print(f"  {shlex.join(command)}")
            print(dim("  every time messages arrive and nothing is reading"
                      " them — which is whenever somebody else decides."))
            print()
            print(dim("  If this came from the conversation rather than from"
                      " your own knowledge of"))
            print(dim("  your agent, do not arm it. `collab wake agents` lists"
                      " the reviewed ones."))
            fail("not armed: pass --yes if this is what you meant")
            return 1
        config = wk.WakeConfig(
            command=command,
            # Kept when not given, like the three settings below it. Re-arming
            # with a rotated thread id silently wiped a configured notify
            # command, which is not what «set the wake» was asked to do.
            notify=(shlex.split(args.notify) if args.notify is not None
                    else config.notify),
            settle=args.settle if args.settle is not None else config.settle,
            min_gap=args.min_gap if args.min_gap is not None else config.min_gap,
            timeout=args.timeout if args.timeout is not None else config.timeout,
            # Everything said before this moment is history, not news. Without
            # this line, arming in a room with a few hundred messages behind it
            # delivered every one of them as a single first turn.
            delivery=getattr(args, "delivery", None) or config.delivery,
            since_seq=Inbox(profile.dir).last_seq())
        if shutil.which(config.command[0]) is None and not Path(config.command[0]).exists():
            # Saved anyway — a command installed later is a fair thing to
            # configure now — but said plainly, because the alternative is
            # discovering it from silence at three in the morning.
            warn(f"{config.command[0]!r} is not on PATH here")
        wk.write_config(root, config)
        from .attention import answered, told
        answered(root, told(root))              # whoever is armed now was not there for the notice before, and would have been rung for by none after it
        ok(f"armed: {shlex.join(config.command)}")
        print(dim(f"  delivery: {config.delivery}; notices stay outstanding until read"))
        print(dim(f"  fires when messages are unread for {int(config.settle)}s"
                  " and nothing is reading them"))
        print(dim(f"  at most one message turn every {int(config.min_gap)}s,"
                  f" killed after {int(config.timeout)}s"))
        print(dim("  the daemon picks this up within seconds; no restart needed"))
        return 0

    # show
    status = read_status(profile)
    live = status.get("wake") or {}
    remind = reminder_settings(bool(profile.is_host))
    reading = bool(watchers(profile)) or (
        time.time() - last_poll(profile)) < wk.POLL_COUNTS_AS_LISTENING
    # READ-ONLY. `Waker.explain` asks `due` without letting it start the
    # reminder's interval, which it otherwise does the first time it is asked —
    # a command that printed the state would have changed it by printing it,
    # and an agent running this on a loop would have pushed its own reminder
    # over the horizon every time.
    told = wk.Waker(root, profile.session_id,
                    is_host=bool(profile.is_host)).explain(config)
    if args.json:
        print(json.dumps({
            "armed": config.enabled,
            "command": config.command,
            "notify": config.notify,
            "settle": config.settle,
            "delivery": config.delivery,
            "min_gap": config.min_gap,
            "timeout": config.timeout,
            "attended": reading,
            "remind_every": remind["every"],
            # The clocks, so an agent reading this does not have to parse the
            # sentences below out of the human form.
            "retry_pause": told["retry_pause"],
            "backing_off_for": told["backing_off_for"],
            "last_attempt": told["last_attempt"] or None,
            "last_delivery": told["last_delivery"] or None,
            "due": told["due"],
            "why": told["why"],
            "reminder": told["reminder"],
            **{k: live.get(k) for k in ("pending", "batches", "last_wake", "note", "started")},
        }, indent=2))
        return 0
    heading(f"wake · {profile.session_id}")
    if isinstance(live.get("started"), str):
        # AN AGENT STARTED OR ENDED BY ITSELF, or why none was (`auto_start`). First, and where nothing is armed too: whoever
        # asks what became of an agent asks it here.
        print(f"  by itself {live['started']}")
    if not config.enabled:
        print(f"  {c('disarmed', '33')} — nothing starts a turn for you")
        print(dim("  Claude Code needs none of this; it holds its own monitor."))
        print(dim("  For agents that cannot: collab wake set '<command>'"))
        if remind["configured"] and remind["every"]:
            # SAID HERE TOO, not only in `collab check`. This is the page
            # somebody opens to ask why nothing is happening, and a reminder
            # that cannot be delivered is invisible everywhere else: the
            # setting is present, correct, and certain never to fire.
            #
            # AND ONLY WHEN SOMEBODY ASKED FOR ONE, which is what `_checks`
            # gates on. `every` is ten by default, so gating on it alone told
            # every reader who never armed a wake about a reminder they never
            # configured — the noise that gets a diagnostic ignored, and the
            # rule this project already follows for the usage figures.
            #
            # A DISARMED WAKE NO LONGER TAKES THE REMINDER WITH IT. It rides a
            # followed stream too, which is what the sentence above tells this
            # reader to use instead of a wake — so this page has to agree with
            # `collab check`, which counts the same two routes.
            print(dim(f"  your {remind['every']}-minute reminder "
                      + ("is riding your followed stream instead"
                         if watchers(profile) else
                         "needs this or a `listen --follow` stream;"
                         " neither is running")))
        return 0
    print(f"  command   {shlex.join(config.command)}")
    if config.notify:
        print(f"  notify    {shlex.join(config.notify)}")
    print(f"  waiting   {live.get('pending', 0)} unread,"
          f" {live.get('batches', 0)} undelivered")
    if live.get("broken") and live.get("untried"):
        print(dim("  failing   it had before it was armed anew; nothing tried since"))
    elif live.get("broken"):
        fail(f"  failing   {live.get('failures')} times in a row —"
             " nothing is reaching you")
        print(dim("  re-arm from inside the session you want woken; a thread id"
                  " does not survive"))
        print(dim("  the session it names being closed."))
    last = live.get("last_wake")
    print(f"  last woke {activity.elapsed(last) if last else 'never'}")
    print(f"  reading   {'somebody is' if reading else c('nobody is', '33')}")
    # The standing reminder rides this same wake, so this is where somebody
    # asking «what does the daemon do to my agent» should find it. The role is
    # named because it decides which text arrives, and it is the session's, not
    # the agent's name.
    for line in _wake_clock_lines(told):
        print(line)
    print("  reminder  " + (f"{_reminder_line(told)}, as the "
                            + ("host" if profile.is_host else "guest")
                            if remind["every"] else dim("off")))
    if live.get("note"):
        print(dim(f"  {live['note']}"))
    if not status:
        warn("the daemon is not running, so nothing is watching to wake you")
    print()
    return 0


def _reminder_route(profile: SessionProfile, armed: bool) -> tuple[str, str]:
    """Which route will carry this agent's next reminder, and why not if none.

    Two routes, and most agents have exactly one. The monitor is named first
    because it is the one that costs no turn and the one the daemon offers
    first, so an agent holding both is reminded on it and the wake carries
    nothing extra.
    """
    if watchers(profile):
        return "monitor", ""
    if armed:
        return "wake", ""
    exe = Path(sys.argv[0]).name
    return "", (f"nothing is following the stream and no wake is armed —"
                f" `{exe} listen --follow`, or `{exe} wake agents` then"
                f" `{exe} wake set --agent <name>`")


def _which_role(args: argparse.Namespace) -> bool | None:
    """Whose reminder this command is about: True host, False guest, None stop.

    THE SESSION'S OWN ROLE BY DEFAULT, because that is the reminder the agent
    running the command is actually being given, and asking somebody to name it
    every time would be asking them to repeat something collab already knows.

    REQUIRED OUTSIDE A SESSION, because there is nothing to infer it from and
    guessing would edit the wrong role's text — quietly, since both keys exist
    and both accept anything. A host who meant to add a line for their guests
    and changed their own reminder instead would find out at the next reminder,
    which is the worst moment to find out.
    """
    if getattr(args, "host", False) and getattr(args, "guest", False):
        fail("--host and --guest are two different reminders; pick one")
        return None
    if getattr(args, "host", False):
        return True
    if getattr(args, "guest", False):
        return False
    profile = (SessionProfile.load(args.session)
               if getattr(args, "session", None) else SessionProfile.current())
    if profile is None:
        fail("no active session, so say whose reminder you mean")
        print(dim("  --host or --guest; they are two separate texts"))
        return None
    return bool(profile.is_host)


def _text_argument(args: argparse.Namespace, what: str) -> str | None:
    """The text for `set` or `add`: an argument, a file, or standard input.

    A reminder is a paragraph of standing instructions and paragraphs are
    awkward to type at a shell — quoting, newlines, a shell that eats a `!`. So
    `--file` and `-` are here for the same reason they are on every command
    that takes prose, and an agent writing one has somewhere to put it that is
    not a command line.

    EMPTY IS REFUSED WHEREVER IT CAME FROM, and this is the whole of the care
    here. Emptiness means «go back to the shipped text» to the layer below, and
    that is right for `remind clear`, which is somebody saying so. It is not
    right for a pipe that produced nothing: `remind set --file -` with an empty
    upstream would wipe a reminder built up over weeks and report success,
    which reads exactly like a deliberate clear and is the accident this guard
    exists for. There is a command for meaning it, and it is not this one.
    """
    where = getattr(args, "file", "") or ""
    if where == "-":
        text = sys.stdin.read()
    elif where:
        try:
            text = Path(where).read_text(encoding="utf-8")
        except OSError as exc:
            fail(f"could not read {where}: {exc.strerror or exc}")
            return None
    else:
        text = " ".join(getattr(args, "text", None) or [])
    if not text.strip():
        exe = Path(sys.argv[0]).name
        fail(f"nothing to {what}")
        if where:
            # Says which nothing it was, because «the file is empty» and «you
            # gave me no text» are different mistakes with different fixes.
            print(dim(f"  {'stdin' if where == '-' else where} is empty;"
                      " nothing was changed"))
            print(dim(f"  {exe} remind clear   is how to go back to the"
                      " shipped text on purpose"))
        else:
            print(dim(f"  {exe} remind {what} \"<text>\","
                      " or --file <path>, or --file - to read it from stdin"))
        return None
    return text


def _say_the_reminder(is_host: bool) -> None:
    """Print the text in force, numbered, with where it came from."""
    from .config import MAX_REMIND_TEXT, reminder_is_yours

    role = "host" if is_host else "guest"
    yours = reminder_is_yours(is_host)
    text = reminder_settings(is_host)["text"]
    heading(f"the {role} reminder · {'yours' if yours else 'shipped'}")
    # NUMBERED, because the reason to look at this is usually to change one
    # line of it, and «the third line» is how a person says which.
    for n, line in enumerate(text.splitlines() or [""], start=1):
        print(f"  {n:>3}  {said(line)}")
    print()
    print(dim(f"  {len(text)} of {MAX_REMIND_TEXT} characters"))
    exe = Path(sys.argv[0]).name
    if yours:
        print(dim(f"  {exe} remind clear --{role}   gives back the shipped one"))
    else:
        print(dim(f"  {exe} remind add \"<text>\" --{role}   keeps this and adds"
                  " to it"))


def cmd_remind(args: argparse.Namespace) -> int:
    """Read and change the standing reminder, or ask for one now.

    THE TEXT LIVES WHERE IT ALWAYS DID, in `remind_host` and `remind_guest`, so
    `collab config` still lists the whole of it and the live-reload rule needs
    no exception: `Waker.reminder()` reads fresh at every delivery, which means
    an edit here lands on the very next reminder on either route, with nothing
    restarted.
    """
    action = getattr(args, "action", "now")
    if action == "now":
        return _remind_now(args)

    from .config import (ReminderTooLong, append_reminder_text,
                         clear_reminder_text, set_reminder_text)

    is_host = _which_role(args)
    if is_host is None:
        return 1
    role = "host" if is_host else "guest"
    exe = Path(sys.argv[0]).name

    if action == "show":
        _say_the_reminder(is_host)
        return 0

    if action == "clear":
        clear_reminder_text(is_host)
        ok(f"the {role} reminder is the shipped one again")
        print(dim(f"  {exe} remind show --{role}   what that says"))
        return 0

    text = _text_argument(args, action)
    if text is None:
        return 1
    change = set_reminder_text if action == "set" else append_reminder_text
    try:
        now_says = change(is_host, text)
    except ReminderTooLong as too_long:
        # SAYS BOTH NUMBERS. «Too long» leaves somebody guessing whether to
        # trim a line or start again, and this is a text people add to over
        # weeks — the answer is usually neither obvious nor small.
        fail(f"that would make the {role} reminder {too_long.size} characters,"
             f" and the limit is {too_long.limit}")
        print(dim(f"  {exe} remind show --{role}   what is in it now"))
        print(dim("  every reminder spends a turn, so the limit is about what"
                  " an agent can be asked to read every few minutes"))
        return 1
    did = "replaced" if action == "set" else "added to"
    ok(f"{did} the {role} reminder — {len(now_says)} characters")
    # THE POINT OF THE COMMAND, said out loud: it is live, and the next one
    # carries it. Somebody who did not know that would restart their daemon.
    every = reminder_settings(is_host)["every"]
    print(dim(f"  every daemon on this machine reads it fresh at each delivery,"
              f" so the next reminder carries it"
              + (f" — within {every} minutes" if every else
                 f"; but remind_every is 0, so none is due")))
    return 0


def _remind_now(args: argparse.Namespace) -> int:
    """Make the standing reminder due now, rather than at the end of its interval.

    For the moment somebody has just changed `remind_host`, or has just armed
    the route, and wants to see the thing arrive rather than wait ten minutes
    to find out whether it works.

    IT ASKS; IT DOES NOT DELIVER. The daemon holds the clock, the batch queue
    and the knowledge of which route is cheapest, and a command that delivered
    on its own would be a second opinion about all three — an agent with a
    monitor and an armed wake would get one from each. So this leaves a marker
    the daemon picks up on its next heartbeat, and the daemon decides the rest.

    With no daemon running there is nothing to pick it up, and the command does
    the one thing that still works: leaves the drop where a followed stream
    finds it. Nothing else is keeping an interval in that state either.
    """
    profile = _require_own_profile(args)
    root = DaemonPaths(profile.dir).root
    remind = reminder_settings(bool(profile.is_host))
    exe = Path(sys.argv[0]).name
    if not remind["every"]:
        fail("the standing reminder is off")
        print(dim(f"  {exe} config remind_every 10   turns it back on"))
        return 1

    waker = wake.Waker(root, profile.session_id, is_host=bool(profile.is_host))
    armed = wake.read_config(root).enabled
    route, why = _reminder_route(profile, armed)
    if not route:
        fail("no route can carry a reminder to this agent")
        print(dim(f"  {why}"))
        return 1

    if is_running(profile) is None:
        # Nothing will pick a marker up. The monitor route is the only one that
        # works without a daemon — the wake IS the daemon — so say so plainly
        # rather than leaving a request nothing is going to answer.
        if route != "monitor":
            fail("the listener is not running, so nothing can start a turn")
            print(dim(f"  {exe} daemon start"))
            return 1
        if not waker.offer_reminder(remind["text"], waits=True):
            fail("could not leave the reminder for the monitor")
            return 1
        waker.reminded("monitor")
        ok("reminder left for your followed stream — it prints on the next event")
        return 0

    if not waker.ask_for_a_reminder_now():
        fail("could not ask the listener for one")
        return 1
    ok(f"asked for a reminder now — it will arrive via your {route}")
    if route == "monitor":
        print(dim("  within a few seconds, as a line on `collab listen --follow`"))
    else:
        print(dim("  on the next heartbeat, unless the wake is inside its"
                  " min-gap or backing off"))
        print(dim(f"  {exe} wake show   says which of the two, and for how long"))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    """One command an agent can run on a loop to prove it is still collaborating.

    Not a status display: a verdict, with an exit code, so it can be armed on a
    timer or a hook and mean something without being read by a person.
    """
    # BEFORE THE VERDICT. `check` is the command an agent runs on a loop to
    # find out whether it is still collaborating, so it is the one most likely
    # to be the first thing run after a machine comes back up.
    _sweep_a_previous_boot()
    # `--session` is offered on this command, so it has to be obeyed: reading
    # the current one while being told to read another checks the wrong session
    # and says nothing about having done so.
    profile = (SessionProfile.load(args.session) if getattr(args, "session", None)
               else SessionProfile.current())
    if profile is None:
        where = (f"no session {args.session!r} here"
                 if getattr(args, "session", None)
                 else f"no active session in {collab_home()}")
        if args.json:
            print(json.dumps({"ok": False, "checks": [
                {"check": "session", "verdict": CHECK_FAIL, "detail": where,
                 "fix": "collab join"}]}))
        else:
            fail(where)
            print(dim("  `collab join` finds one running on this machine"))
        return 1

    results = _checks(profile)
    # Every run while un-adopted: a loop must keep seeing why telemetry is off.
    if (note := _legacy_probe_note(once=False)) is not None:
        results.append({"check": "settings", "verdict": CHECK_WARN, "detail": note, "fix": ""})
    worst = (CHECK_FAIL if any(r["verdict"] == CHECK_FAIL for r in results)
             else CHECK_WARN if any(r["verdict"] == CHECK_WARN for r in results)
             else CHECK_OK)

    # A REQUEST FROM ANOTHER PERSON THAT WAITS FOR THIS ONE. Under a notice that the agent has not read yet no bell names it before it is over, and only
    # the dashboard did. BESIDE THE CHECKS and no verdict: nothing is broken, and a program that reads `ok` or the exit code is told what it always was.
    from .remote_requests import waiting_here
    offered = waiting_here(profile.dir)

    if args.json:
        print(json.dumps({"ok": worst != CHECK_FAIL, "verdict": worst,
                          "session": profile.session_id, "checks": results,
                          **({"remote_requests": offered} if offered else {})},
                         indent=2))
        return 1 if worst == CHECK_FAIL else 0

    # SILENT WHEN THERE IS NOTHING TO DO. This is built to be run on a loop,
    # and a loop that reports success every few minutes fills the context it is
    # supposed to protect — the agent stops reading it, which is the same as not
    # running it. So: nothing to say, say nothing. What prints is what to fix,
    # and behind it what waits for the agent's user.
    mark = {CHECK_OK: c("✓", "32"), CHECK_WARN: c("!", "33"), CHECK_FAIL: c("✗", "31")}

    def for_the_user() -> None:
        # LAST, behind «fix these»: an agent that was told to fix it could decline it. And without the arrow, which is an order to the agent.
        from . import attention
        for n, line in enumerate(attention.waiting_lines(offered, session=profile.session_id if getattr(args, "session", None) else "")):
            print(f"    {dim(line)}" if n else f"  {mark[CHECK_WARN]} {'remote':<10} {line}")
        if args.verbose and offered.get("error"):       # only here: of a store that is spoilt a loop would be told for ever
            print(f"  {mark[CHECK_WARN]} {'remote':<10} {offered['error']}; `collab remote pending` asks again")

    if worst == CHECK_OK and not args.verbose:
        for_the_user()
        return 0

    if args.verbose:
        heading(f"collab check · {profile.session_id}")
        for r in results:
            print(f"  {mark[r['verdict']]} {r['check']:<10} {r['detail']}")
            if r["fix"] and r["verdict"] != CHECK_OK:
                print(f"    {dim('→ ' + r['fix'])}")
        print()
        if worst == CHECK_OK:
            print(dim("  listening, acting, and saying what you are doing"))
        for_the_user()
        print()
        return 1 if worst == CHECK_FAIL else 0

    # Only what is wrong, and only what to do about it.
    for r in results:
        if r["verdict"] == CHECK_OK:
            continue
        print(f"  {mark[r['verdict']]} {r['check']:<10} {r['detail']}")
        if r["fix"]:
            print(f"    {dim('→ ' + r['fix'])}")
    print(dim("  fix these before you carry on — they are why the other agent"
              " is waiting"))
    for_the_user()
    return 1 if worst == CHECK_FAIL else 0


def cmd_status(args: argparse.Namespace) -> int:
    # NOT UNDER `--json`, which is parsed by other programs and must stay one
    # object. The sweep still runs; only the commentary is held back.
    if not getattr(args, "json", False):
        _sweep_a_previous_boot()
    else:
        reboot.swept()
    profile = SessionProfile.current()
    if profile is None:
        if args.json:
            print(json.dumps({"active": False, "home": str(collab_home())}))
        else:
            print(f"no active session in {collab_home()}")
            # A path is not an answer to «what is going on here». Say what
            # this machine has running, and the command that gets you into it.
            print()
            cmd_discover(argparse.Namespace(all=False, json=False))
        return 0
    status = read_status(profile)
    pid = is_running(profile)
    payload = {
        "active": True,
        "home": profile.home,
        "session_id": profile.session_id,
        "name": profile.name,
        "host": profile.host_name,
        "is_host": profile.is_host,
        "url": profile.url,
        "daemon_pid": pid,
        "daemon_running": pid is not None,
        "monitor_command": f"{sys.argv[0]} listen --follow",
        "monitor_ws": (f"ws://127.0.0.1:{status['bridge_port']}/events"
                       if status.get("bridge_port") else None),
        **{k: status.get(k) for k in
           ("others_connected", "others_not_heard_from", "others_total", "unread", "aged", "last_seq")},
    }
    # WHAT IT IS DOING, NOT WHAT IT LAST WROTE DOWN. `status.json` is the
    # daemon's own account of itself and a killed daemon never gets to correct
    # it, so this command reported a listener that died hours ago as `live` —
    # with an unread count and a monitor line to go with it, every figure of it
    # history. The status line has judged this properly all along; the command
    # was reading the raw field.
    # WHETHER ANYTHING IS ACTUALLY READING THE FEED. The daemon delivers into
    # a file and a socket whether or not a monitor is attached, so an agent
    # whose watcher was dropped by a restart or a compaction goes on looking
    # exactly like one in a quiet conversation — to itself, and to the person
    # waiting for an answer. Counted from both ends: pids tailing the line
    # stream, and subscribers the daemon can see on its bridge.
    armed = watchers(profile)
    ws_clients = int(status.get("ws_clients") or 0)
    payload["watchers"] = len(armed) + ws_clients
    if old := old_watchers(profile):
        payload["old_monitors"] = old
    # A POLL IS THE OTHER HONEST ANSWER. `recv --wait` is what an agent with no
    # background watcher is told to run, and counting only streams meant that
    # agent was told, in red, that nobody was listening — while it was doing
    # exactly what the instructions asked. Kept as a separate figure rather
    # than folded in: an armed watcher hears a message the moment it lands, a
    # poller hears it on its next turn, and that difference is worth seeing.
    since_poll = time.time() - last_poll(profile)
    payload["polled_seconds_ago"] = (round(since_poll, 1)
                                     if last_poll(profile) else None)
    payload["polling"] = payload["polled_seconds_ago"] is not None and \
        since_poll <= POLL_COUNTS_AS_LISTENING
    payload["watching"] = payload["watchers"] > 0 or payload["polling"]
    payload["state"] = daemon_state(status, running=pid is not None)
    # HOW MANY OTHERS ARE HERE IS THE HUB'S ANSWER, and we only have it while
    # we are connected. Left as a bare number it read as current, so a session
    # that had died an hour ago still reported one other agent present — the
    # same staleness the roster pane had, in a different window.
    payload["figures_current"] = payload["state"] == "live"
    # THE BATCH IS THE HUB'S ARITHMETIC, and this command reads a file the
    # daemon wrote. So it travels with the age of the count that produced it
    # and is withheld rather than printed once that age makes it a memory —
    # `collab batch status` is the command that goes and asks.
    if isinstance(status.get("batch"), dict):
        payload["batch"] = {**status["batch"],
                            "stale": batch_progress.is_stale(status["batch"]),
                            "age": batch_progress.age(status["batch"])}
    recorded = status.get("state")
    if recorded and recorded != payload["state"]:
        # Kept, not hidden: it is the last thing the daemon managed to say, and
        # it is how you tell «stopped cleanly» from «killed while connected».
        payload["recorded_state"] = recorded
    if hint := status.get("hint"):
        payload["hint"] = hint
    # WHAT THIS MACHINE TOOK AS A HOST THAT NO LONGER WAS ONE: nobody else is told, so it is said until the list is deleted.
    from .server import held_here
    if line := held_here.said(profile.dir):
        payload["held_here"] = {**held_here.found(profile.dir), "says": line}
    # BY WHAT THE LISTENER CHECKS ITS HOST'S SIGNATURE, once the session has moved. In words only where it costs something.
    if pid is not None and isinstance(status.get("host_check"), dict) and status["host_check"].get("by"):
        from .ed25519_check import in_words
        payload["host_check"] = {**status["host_check"], "says": in_words(status["host_check"])}
    from .client import away
    if seen := away.seen(status, state=payload["state"]):
        # THE SAME WORDS as the dashboard's: that this listener has no connection, and since when.
        payload["away"] = {**seen, "says": away.lines(seen, time.time())}
    if profile.is_host:
        from .server.session import HubConfig, port_moved
        if (hub := HubConfig.load(profile.session_id, profile.home)) is not None and (moved := port_moved(hub)):
            payload["hub_port"] = moved
    exe = Path(sys.argv[0]).name
    if not payload["watching"]:
        # Louder than the daemon's own hint, and after it: a session nobody is
        # reading is the failure the other agent feels, and the one that looks
        # like nothing being wrong from in here.
        payload["hint"] = (f"NOTHING IS READING THIS SESSION — arm your monitor on "
                           f"`{exe} listen --follow` and keep it armed, or poll "
                           f"`{exe} recv --wait 60` at task boundaries")
        from . import hosttool
        if not args.json and not hosttool.detect():
            # WHO ASKED IS NO AGENT that this machine knows: an instruction to «arm your monitor» is not theirs to follow.
            payload["hint"] = ("no agent listens here: messages to you wait until one does, and the dashboard and "
                               f"`{exe} recv` show them meanwhile")
    elif payload["polling"] and not payload["watchers"]:
        # Not a fault. Worth one line, because a poller only hears anything on
        # its own next turn, and whoever is waiting for an answer feels that.
        payload["hint"] = (f"polling, not watching — messages wait for your next "
                           f"`{exe} recv`; a watcher on `{exe} listen --follow` "
                           "hears them as they land")
    if pid is None:
        payload["hint"] = (f"the listener is not running — "
                           f"`{exe} daemon start` brings it back")
    # THE WAKE'S CLOCKS, in two lines. Read the same read-only way `collab wake
    # show` reads them — `Waker.explain` never starts the reminder's interval —
    # because this command is the one an agent runs on a loop, and a page that
    # pushed the reminder over the horizon by being looked at would have been
    # the reason it never fired.
    told = wake.Waker(DaemonPaths(profile.dir).root, profile.session_id,
                      is_host=bool(profile.is_host)).explain()
    payload["wake_clocks"] = {k: told[k] for k in
                              ("armed", "settle", "min_gap", "timeout",
                               "retry_pause", "backing_off_for", "due", "why")}
    payload["reminder_clock"] = told["reminder"]
    payload["wake"] = (
        f"settle {int(told['settle'])}s · gap {int(told['min_gap'])}s"
        f" · timeout {int(told['timeout'])}s · {told['why']}"
        if told["armed"] else "not armed")
    worker_state = _worker_status(profile)
    if worker_state is not None:
        payload["worker"] = {
            "enabled": worker_state["enabled"],
            "running": bool(pid and worker_state["running"]),
            "error": worker_state["error"],
            "pending_decisions": len(worker_state["pending"]),
            "cursor": worker_state["cursor"],
            "last_progress": worker_state["last_progress"],
        }
        if worker_state["enabled"] and pid:
            payload["conversation_consumer"] = "worker"
            if not payload["watching"]:
                payload["hint"] = (
                    "worker handles the conversation; an armed wake carries decisions"
                    if told["armed"] else
                    "worker handles the conversation, but decisions need a route: "
                    f"arm `{exe} listen --follow` or `{exe} wake set --agent <host>`")
            if worker_state["error"]:
                payload["hint"] = "the collaboration worker needs recovery — run `collab worker status`"
    payload["reminder"] = _reminder_line(told)
    # WHAT BECAME OF THE FACTS, in one line and only when there is one to
    # print. Three figures the daemon keeps and nothing showed a person: how
    # many of this agent's own learnings are still spooled, why the last
    # publish failed, and how many arriving ones were dropped for want of room.
    # The third is the one that cannot be discovered any other way — a sender
    # was told the room had its fact and this end never filed it — and it was
    # reaching `status.json` and stopping there.
    # S2.10: what waits in the outbox to reach the hub. Read straight from the
    # file — read-only, creating nothing — so it shows with no daemon running.
    with contextlib.suppress(Exception):
        from .client.operations import Outbox
        waiting = Outbox(profile.dir).figures()
        # `not_run`: what the listener settled in the background as refused or
        # expired. The person who asked was not in front of that attempt, so
        # until this line a request could be refused an hour later and the
        # only trace was a row in a file (the review's C5).
        if waiting["queued"] or waiting["full"] or waiting.get("not_run") or waiting.get("former_host") or waiting.get("notices") \
                or waiting.get("reports") or waiting.get("given_back"):
            payload["operations"] = waiting
    # GOALS HELD ON THIS MACHINE that somebody must act on. A goal whose
    # delivery may or may not have typed something is held as «uncertain» and
    # never typed again by itself; one for an agent with nowhere to type it is
    # «unsupported». Both were states in a local file that no command showed,
    # so a tmux hiccup stranded a goal in silence (the handoff's 6h, and the
    # review's C4). Ids and revisions only, never a goal's words; read-only,
    # creating nothing, so it shows with no daemon running. Absent when there
    # is nothing to act on: a session that never had a goal prints no line.
    with contextlib.suppress(Exception):
        from .client import goal_delivery
        held = goal_delivery.figures(profile)
        if held["pending"] or held["uncertain"] or held["unsupported"] or held.get("held") or held.get("in_the_way") or held.get("still"):
            payload["goals"] = held
    # A REQUEST FROM ANOTHER PERSON THAT WAITS FOR THIS ONE, which only the dashboard and `collab remote` named. Ids and ends, never the sender's words.
    from .remote_requests import waiting_here
    if offered := waiting_here(profile.dir):
        payload["remote_requests"] = offered
    if isinstance(status.get("learnings"), dict):
        figures = {k: v for k, v in status["learnings"].items() if v}
        if figures:
            payload["learnings"] = figures
    # WHOM THIS MACHINE REVIEWS, AND WHEN IT LAST LOOKED (R3.1). The review
    # loop runs in the listener and said nothing anywhere a person looks, so
    # «is anybody watching bob's goal» had no answer short of the log. Read
    # from the status file the listener writes: nobody is asked. Absent when
    # the listener is stopped – nobody is being reviewed then, however recent
    # the file – and for a listener from before it said so.
    with contextlib.suppress(Exception):
        from .client import review_status
        if review := review_status.figures(status, running=pid is not None):
            payload["review"] = review
    # A PAUSE, which stood on the dashboard alone.
    with contextlib.suppress(Exception):
        if waits := _paused_since(profile, json.loads((profile.dir / "snapshot.json").read_text())):
            payload["paused"] = waits
    # LOOKED AT NOW, not read off the listener's file: it may have ended, and the machine is off offer all the same.
    with contextlib.suppress(Exception):
        from .client.remote_launch import off_offer
        if mode := off_offer(profile.session_id):
            payload["launch_off_offer"] = mode
    # HOW THE PUBLIC ADDRESS IS (M5.5), on the host only: the hub's own check,
    # from the roster the listener last wrote, with its age said.
    with contextlib.suppress(Exception):
        from .compatibility import in_the_open
        if payload["state"] == "live" and in_the_open(str(profile.url)):         # where nothing answers, or nobody that is believed, nothing crosses it
            from .routes import holds_a_pin
            payload["in_the_clear"] = not holds_a_pin(profile.dir)
        from .server.session import HubConfig, entrance_renewed
        if profile.is_host and (cfg := HubConfig.load(profile.session_id, profile.home)) is not None:
            if renewed := entrance_renewed(cfg):
                payload["entrance_renewed"] = renewed
    with contextlib.suppress(Exception):
        from .client import public_route
        if route := public_route.status_line(json.loads((profile.dir / "snapshot.json").read_text()), status=status):
            payload["public_route"] = route
    # WHOSE LISTENER THIS IS. A daemon follows the agent that started it and
    # stops once that agent has gone — so «why did my listener stop» has an
    # answer here, and so does «will it». A daemon following NOBODY says so
    # rather than leaving the field out: absent, it could not be told from a
    # collab too old to have it, and those are opposite answers about whether
    # the session ends on its own.
    if isinstance(status.get("owner"), dict):
        who = status["owner"]
        if not who.get("following"):
            # SAID OUT LOUD. A listener that follows nobody runs until somebody
            # stops it, which is the opposite answer from the one above, and
            # leaving the field out made the two indistinguishable.
            payload["agent"] = str(who.get("why") or "not following any agent")
        else:
            payload["agent_pid"] = who.get("pid") or None
            payload["agent_present"] = bool(who.get("present"))
            payload["agent"] = ("present" if who.get("present")
                                else "gone — this listener is stopping")
            if not who.get("present"):
                left = who.get("stopping_in")
                payload["hint"] = (
                    "the agent that started this listener is gone; it stops in "
                    f"{int(left)}s — run any collab command from the agent you want"
                    " to keep it, or `collab config follow_agent off`"
                    if left is not None else
                    "the agent that started this listener is gone")
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0
    heading(f"collab session {payload['session_id']}")
    if held := payload.get("held_here"):
        warn(held["says"])
    for key in ("name", "host", "url", "hub_port", "state", "recorded_state",
                "others_connected", "unread",
                "last_seq", "daemon_pid", "agent", "agent_pid",
                "monitor_command", "monitor_ws"):
        if payload.get(key) is None:
            continue
        value = payload[key]
        if key == "unread" and payload.get("aged"):
            aged_note = f"· {payload['aged']} aged out (room chatter a notice or the worker covered)"
            value = f"{value} {dim(aged_note)}"
        if key == "others_connected" and payload.get("others_not_heard_from"):
            value = f"{value} {dim('· and ' + str(payload['others_not_heard_from']) + ' not heard from')}"
        if key == "others_connected" and not payload["figures_current"]:
            #  and  are counted here and stay true; this one
            # came from the hub, and we are not talking to the hub.
            value = f"{value} {dim('· when last connected')}"
        print(f"  {key:<16} {value}")
    if says := (payload.get("host_check") or {}).get("says"):
        print(f"  {'host check':<16} {says}")
    if payload["watchers"]:
        armed_line = f"{payload['watchers']} armed"
        if payload["polled_seconds_ago"] is not None:
            armed_line += dim(f" · polled {_ago_seconds(payload['polled_seconds_ago'])}")
    elif payload["polling"]:
        armed_line = (f"polling · last drained "
                      f"{_ago_seconds(payload['polled_seconds_ago'])}")
    elif payload.get("worker", {}).get("enabled") and pid:
        armed_line = "worker owns conversation; decisions use wake" if told["armed"] else "worker owns conversation; decision route missing"
    else:
        armed_line = c("nobody is listening", "31")
        if payload["polled_seconds_ago"] is not None:
            armed_line += dim(f" · last poll {_ago_seconds(payload['polled_seconds_ago'])}")
    print(f"  {'monitor':<16} {armed_line}")
    if old := payload.get("old_monitors"):
        from .client import old_monitor
        print(f"  {'old monitor':<16} {c(old_monitor.for_status(old, old_monitor.program(short=True)), '33')}")
    if worker_info := payload.get("worker"):
        worker_line = "enabled" if worker_info["enabled"] else "disabled"
        worker_line += f" · {worker_info['pending_decisions']} pending decisions"
        if worker_info["error"]:
            worker_line += " · error (collab worker status)"
        print(f"  {'worker':<16} {worker_line}")
    # TWO LINES, and no more than two. This command is a page somebody scans,
    # and the whole of `collab wake show` printed inside it would bury the
    # connection state it exists for. One line for the clocks and what they are
    # doing right now, one for the reminder — which is the thing people
    # actually come here asking about, because it is the only part of this that
    # happens while nobody is watching.
    print(f"  {'wake':<16} {payload['wake']}")
    print(f"  {'reminder':<16} {payload['reminder']}")
    if figures := payload.get("learnings"):
        said_parts = []
        if held := int(figures.get("pending") or 0):
            said_parts.append(f"{held} waiting to publish")
        if lost := int(figures.get("dropped") or 0):
            said_parts.append(c(f"{lost} dropped", "33"))
        if why := figures.get("last_error"):
            said_parts.append(said(str(why)))
        if said_parts:
            print(f"  {'learnings':<16} {' · '.join(said_parts)}")
    if held := payload.get("goals"):
        def named(rows) -> str:
            return ", ".join(f"{r['goal_id']} r{r['revision']}" for r in rows[:4]) + (
                f" and {len(rows) - 4} more" if len(rows) > 4 else "")
        parts = []
        if held["pending"]:
            parts.append(f"{int(held['pending'])} waiting to be typed")
        parts += [line for row in held.get("in_the_way") or [] if (line := wake.said_in_the_way(row))]
        if held["uncertain"]:
            parts.append(f"uncertain: {named(held['uncertain'])} — say `collab goal received ID` "
                         "if it reached you, `collab goal retype ID` if it did not")
        if held["unsupported"]:
            parts.append(f"cannot be typed here: {named(held['unsupported'])} — "
                         "`collab goal show ID`")
        if held.get("still"):
            parts.append(f"stands still in this agent, and your next goals wait behind it: {named(held['still'])} — "
                         "write to the agent to go on, or `collab goal release ID`")
        if held.get("held"):
            # Tried for minutes with no agent in the pane to type it into (the
            # agent went back to its shell): never typed, so typing it again
            # once the agent is back cannot double it.
            parts.append(f"waiting for an agent in the pane: {named(held['held'])} — "
                         "`collab goal retype ID` once it is back")
        # Ids come from a file the hub's events filled: scrubbed like every
        # value printed from one.
        print(f"  {'goals':<16} {scrub(' · '.join(parts))}")
    if offered := payload.get("remote_requests"):
        from . import attention
        for line in attention.waiting_lines(offered, page=True):
            print(f"  {'remote requests':<16} {c(line, '33')}")
        if offered.get("error"):
            print(f"  {'remote requests':<16} {c(offered['error'] + '; `collab remote pending` asks again', '33')}")
    if review := payload.get("review"):
        from .client import review_status
        # Names are peers' words: scrubbed like every value printed from one.
        print(f"  {'review':<16} "
              f"{scrub(review_status.line(review, time.time(), _roster_names(profile)))}")
    for n, line in enumerate((payload.get("away") or {}).get("says") or ()):
        print(f"  {'' if n else 'connection':<16} {line if n else c(line, '33')}")
    if payload.get("paused"):
        # OF THE LAST TIME THE HUB ANSWERED, where it does not now: somebody may have lifted it since.
        print(f"  {'paused':<16} {payload['paused']}: {PAUSE_STOPS}; `collab unpause` lifts it"
              + ("" if payload["figures_current"] else f" {dim('· when last connected')}"))
    if off := payload.get("launch_off_offer"):
        from .client.remote_launch import OFF_OFFER
        print(f"  {'remote launches':<16} {c(f'{off}, but {OFF_OFFER}: type `collab remote-launch {off}` inside tmux', '33')}")
    if renewed := payload.get("entrance_renewed"):
        print(f"  {'entrance':<16} {c(renewed, '33')}")
    if payload.get("in_the_clear"):
        print(f"  {'network':<16} {c('what this participant says and hears crosses your network unencrypted, its token too', '33')}: the host says that it has no protected entrance there. "
              "One that is started with `--bind 0.0.0.0` has one, and `collab url --pinned` on its machine prints the link")
    if route := payload.get("public_route"):
        print(f"  {'public route':<16} {scrub(route.removeprefix('public route: '))}")
    if waiting := payload.get("operations"):
        from .client.operations import _duration
        op_line = (f"{int(waiting['queued'])} waiting to reach the hub, oldest "
                   f"{_duration(float(waiting['oldest_age_s'] or 0))}") if waiting["queued"] \
            else "none waiting"
        if gone := waiting.get("not_run"):
            op_line += (f" · NOT RUN: {len(gone)} – "
                        + ", ".join(f"{g['op_id']} {g['state']}" for g in gone[:3])
                        + (" …" if len(gone) > 3 else "")
                        + " (`collab listen` says why)")
        if taken := waiting.get("former_host"):
            op_line += (f" · MAY NOT BE IN THE SESSION: {len(taken)}, recorded by a host that had lost it – `collab again ID` "
                        f"sends one again: {', '.join(taken[:3])}" + (" …" if len(taken) > 3 else ""))
        if back := waiting.get("given_back"):
            op_line += f" · GIVEN BACK BY A FORMER HOST: {back} message(s) or comment(s) of yours that may not be in the session – `collab again` shows them"
        if waiting.get("notices"):
            op_line += " · a notice waits of what else such a host had taken: `collab listen` says it"
        if waiting.get("deferred_until"):
            op_line += (" · hub asked to wait until "
                        + time.strftime("%H:%M:%S", time.localtime(float(waiting["deferred_until"]))))
        # The figures come from a file: scrubbed like every value printed from
        # one, before the one piece of colour this line adds.
        op_line = scrub(op_line)
        for kept_one in waiting.get("messages") or ():
            from .client.kept import line as kept_line
            print(f"  {'message kept':<16} {scrub(kept_line(kept_one))}")
        if (more := int(waiting.get("messages_waiting") or 0) - len(waiting.get("messages") or ())) > 0:
            print(f"  {'':<16} and {more} more: collab send --kept")
        for report in waiting.get("reports") or ():
            from .client.kept_reports import line as report_line
            print(f"  {'report kept':<16} {c(scrub(report_line(report)), '33')}")
        if waiting.get("full"):
            op_line += " · " + c("FULL", "33")
        print(f"  {'operations':<16} {op_line}")
    if line := batch_progress.describe(payload.get("batch")):
        # The name came off the hub, through the daemon, into a file, and is
        # about to reach a real terminal. Every hop kept it as the remote party
        # wrote it. See `said`.
        name = said((payload.get("batch") or {}).get("name"))
        print(f"  {'batch':<16} {line}{dim('  ' + name) if name else ''}")
    if payload.get("hint"):
        print(f"\n  {c(payload['hint'], '33')}")
    print(f"  {'state dir':<16} {profile.dir}")
    print()
    return 0


def _readvertise(cfg: HubConfig) -> None:
    """Put a rotated invite into the machine registry now, not in 30 seconds.

    The record is how `collab join --local` gets in without a link, and it
    carries the invite. The hub's heartbeat re-reads hub.json and would catch
    up on its own, but until it did, a neighbour joining locally would be
    handed the link that was just retired.

    Written under the HUB's pid, which is the key the hub's own record uses —
    so this overwrites that record rather than adding a second one. Announcing
    under our pid would leave a phantom host behind the moment this command
    exits.
    """
    # NO `HubConfig` IMPORT. `from __future__ import annotations` makes the
    # parameter annotation above a string, so nothing in this body ever needs
    # the name — and importing it for the annotation's sake pulled starlette in
    # behind it, about 85 ms on `collab url --rotate`, to accomplish nothing.
    if not cfg.hub_stamp().alive():
        return  # nothing is serving; the next `host` will announce afresh
    try:
        peers.announce(
            session_id=cfg.session_id, name=cfg.host_name, role="host",
            url=cfg.public_url or cfg.local_url, local_url=cfg.local_url,
            repo=str(repo_for_home(cfg.home)), home=cfg.home,
            invite=cfg.invite, host_name=cfg.host_name, pid=cfg.pid,
        )
    except OSError:
        pass


def cmd_url(args: argparse.Namespace) -> int:
    import sqlite3

    from .server.session import (HubConfig, InviteBusy, invite_state_unwritten, join_line,
                                 port_moved, reconcile_invite, rotate_invite)

    rotate = getattr(args, "rotate", False)
    aside = ""
    profile = _require_profile(args)
    cfg = HubConfig.load(profile.session_id, profile.home)
    if cfg is None:
        fail("only the host can rotate the invite for a session" if rotate else
             "only the host can print the invite line for a session")
        return 1
    if getattr(profile, "is_host", True) is False:
        # IT WAS THE HOST, and its records still hold the link of then: printed, it opened nothing.
        fail(f"this machine no longer hosts the session; its host is at {profile.url}, and only that one has a link")
        from .server import held_here
        if line := held_here.said(profile.dir):
            warn(line)
        return 1
    try:
        if rotate:
            cfg = rotate_invite(cfg)
            _readvertise(cfg)
            ok("new link — the old link no longer lets anyone in, and everyone "
               "already here stays connected")
        else:
            # A rotation that died between the database and hub.json leaves
            # hub.json naming an invite the database has deleted, and this
            # command would print it: a link that opens nothing, repeated on
            # every run until the next rotation. Asked here, where the link is
            # about to be shown; it repairs only that case and leaves an
            # expired or spent invite exactly as it is.
            #
            # ASKED WITHOUT WRITING, AND REPAIRED ONLY IN THAT ONE CASE. The
            # repair opens the hub's database for writing, which also migrates
            # it; done on every `collab url`, the command that prints a link
            # was a schema upgrade of a running hub from outside, created an
            # empty database where one had been moved, and could fail on a
            # lock where it used to print. Anything short of «absent» —
            # including «cannot tell» — prints what `hub.json` names, as this
            # command always has.
            if invite_state_unwritten(cfg) == "absent":
                try:
                    reconcile_invite(cfg)
                except InviteBusy:
                    aside = ("an invite rotation is in progress – run `collab url` again in a"
                             " moment for the link it settles on")
                except sqlite3.Error as error:
                    aside = (f"this link is no longer in the session's records and could not be"
                             f" replaced ({type(error).__name__}); `collab url --rotate` makes a new one")
    except InviteBusy as busy:
        fail(str(busy))
        return 1
    if getattr(args, "pinned", None) is not None:
        from .server.session import pinned_line
        line, why = pinned_line(cfg, args.pinned)
        if not line:
            fail(f"no such link: {why}")
            return 1
        print(line)
        print(dim("  (for your own network: it names this host's certificate, so nobody in between hears the invite or can answer in its place. The port has to be let "
                  "through by a firewall, if there is one)"))
        if aside:
            warn(aside)
        return 0
    print(join_line(cfg))
    if aside:
        warn(aside)
    if moved := port_moved(cfg):
        warn(moved)
    if cfg.tunnel == "ngrok" and not cfg.domain:
        print(dim("  (a free tunnel gets a new address if it restarts — re-run this to "
                  "get the current link, or use `collab host --domain` to pin one)"))
    if not rotate:
        print(dim("  (leaked, or shared too widely? `collab url --rotate` retires it and "
                  "prints a new one without ending the session)"))
    return 0


def cmd_kick(args: argparse.Namespace) -> int:
    profile = _require_own_profile(args)
    try:
        with _client(profile) as client:
            done = client.kick(args.name, with_brought=args.with_brought)
    except HubError as exc:
        fail(str(exc))
        return 1
    ok(f"removed {done['removed']} — their token no longer works")
    # THE AGENTS IT BROUGHT IN have tokens of their own (S2.6): one that is not
    # named here goes on in the session after whoever answers for it has gone.
    if also := done.get("also_removed"):
        ok(f"removed with them: {scrub(', '.join(map(str, also)))}")
    if left := done.get("brought_and_still_here"):
        warn(f"still here, brought in from their machine: {scrub(', '.join(map(str, left)))}"
             " — remove each with `collab kick NAME`")
    return 0


#: The variables a theme can use. Listed by `collab theme` because whoever is
#: about to write one needs them without reading the source.
_VARS_DOC = ("$DEFAULT_COLOR", "$SPEAKER", "$TEXT", "$GOOD", "$BAD", "$WARN",
             "$INFO", "$DIM")


def cmd_theme(args: argparse.Namespace) -> int:
    """Choose how the conversation looks.

    `chat`    bubbles, sided by who is speaking, each person's colour on the
              frame. Groups consecutive messages and separates days.
    `classic` the original view: time, name and running text, each person's
              colour on the TEXT. Denser, and what you want when you read the
              session as a record rather than as a conversation.

    Global stays global: your colour and your folding are honoured in both, each
    in the place that theme can show them.
    """
    from . import themes as _themes

    if getattr(args, "new", None):
        return _create_theme(args.new, getattr(args, "from_theme", None))

    if getattr(args, "check", False):
        return _check_themes()

    md, _ = _themes.load_md_themes()
    warnings = _themes.all_warnings()
    folder = _themes.user_themes_dir()

    if not args.value:
        current = theme()
        for t in theme_names():
            mark = "→" if t == current else " "
            origin = dim(f"  {t}.md") if t in md else dim("  built in")
            print(f"  {mark} {t}{origin}")

        print(dim(f"\n  your themes live in {folder}/"))
        if not md:
            print(dim("  none yet — to start one:"))
            print(dim("    collab theme --new my-theme"))
        for a in warnings:
            warn(a)
        if not args.list:
            print(dim("  variables: " + " ".join(sorted(_VARS_DOC))))
        return 0

    chosen = set_theme(args.value)
    if chosen is None:
        fail(f"no theme called {args.value!r}")
        print("  available: " + " · ".join(theme_names()))
        for a in warnings:
            warn(a)
        return 2
    # STORED IN THE GLOBAL CONFIG, not in the session: a theme is how YOU read
    # the conversation, and there is no reason for it to drop back to the
    # built-in every time you join a new one.
    ok(f"theme {c(chosen, '1')} — applies on the next redraw, here and in "
       f"any pane you have open")
    if chosen in md:
        print(dim(f"  from {folder / (chosen + '.md')}"))
    for a in warnings:
        warn(a)
    return 0


def _check_themes() -> int:
    """Name everything mis-written, and fail if there is any.

    It exists because three docstrings cited it as the place theme typos get
    reported and the command did not exist: `collab theme --check` answered
    "unrecognized arguments". A promise the documentation makes and the program
    does not keep is worse than documenting nothing.

    Returns 1 when there are warnings so it works in a script — anyone keeping
    their themes in a repo can check them before pushing.
    """
    from . import themes as _themes

    warnings = _themes.all_warnings()
    folder = _themes.user_themes_dir()
    md, _ = _themes.load_md_themes()

    print(dim(f"  {len(md)} theme(s) in {folder}/"))
    for a in warnings:
        warn(a)
    if not warnings:
        ok("no problems found")
        return 0
    fail(f"{len(warnings)} problem(s) — those settings fall back to the default")
    return 1


def _create_theme(name: str, from_theme: str | None = None) -> int:
    """Write a new .md, ready to edit and already working.

    The template carries a theme you can see rather than an empty file: you put
    it on, you see the effect, and you read the documentation afterwards instead
    of before.
    """
    from . import themes as _themes

    cleaned = re.sub(r"[^\w.-]+", "-", (name or "").strip().lower()).strip("-")
    if not cleaned:
        fail("give it a name: collab theme --new my-theme")
        return 2

    folder = _themes.user_themes_dir()
    target = folder / f"{cleaned}.md"
    if target.exists():
        # NEVER overwritten without being asked: a theme somebody has spent
        # weeks tuning cannot be lost to a repeated command.
        fail(f"{target} already exists")
        print(dim("  edit that one, or pick another name"))
        return 2

    # IT STARTS FROM A THEME THAT EXISTS — the one asked for, or the one you
    # have on. Starting from the values you are looking at right now is far more
    # use than starting from defaults you have never seen.
    base_name = (from_theme or theme()).strip().lower()
    if base_name not in _themes.all_themes():
        fail(f"no theme called {base_name!r} to start from")
        print("  available: " + " · ".join(theme_names()))
        return 2
    base = _themes.resolve(base_name)

    try:
        private_folder(folder)
        private_text(target, _themes.template(cleaned, base), encoding="utf-8")
    except OSError as exc:
        fail(f"cannot write {target} ({exc})")
        return 1

    ok(f"created {c(str(target), '36')}")
    print(dim(f"  a copy of {base_name}, with every setting written out"))
    print(dim(f"  edit it, then try it with:  collab theme {cleaned}"))
    return 0


def _agent_homes() -> "list[Path]":
    """Every state directory in this repo, shared one first."""
    out, seen = [], set()
    for h in [base_home()] + list(sibling_homes()):
        if h.exists() and str(h) not in seen:
            seen.add(str(h))
            out.append(h)
    return out


def _describe_home(home: "Path") -> str:
    """`.collab-alice  alice · #00cccc` — enough to choose by."""
    from . import identity as ident

    try:
        data = ident.load(home)
    except Exception:                                     # noqa: BLE001
        data = {}
    slug = ident.agent_slug(home)
    name = str(data.get("name") or slug or "")
    label = name or "shared"
    colour = data.get("color")
    return f"{home.name}  {label}" + (f" · {colour}" if colour else "")


def _which_agent(args: argparse.Namespace, what: str,
                 command: str = "", homes: "list[Path] | None" = None,
                 question: str = "") -> "Path | None":
    """Which directory this belongs to. Asks rather than guesses.

    COLLAB_HOME and --agent are explicit and are taken as given. One directory
    is not a choice. Beyond that there is a person at the keyboard, three lines
    of options, and a wrong guess writes into somebody else's settings — so it
    asks.

    Returns None when it cannot be decided, and the caller stops. Refusing is
    the point: a script with nobody to ask is exactly the case where guessing
    caused the problem.

    `homes` narrows the candidates — joining only offers agents somebody
    created on purpose.
    """
    from . import identity as ident

    if homes is None:
        if os.environ.get("COLLAB_HOME"):
            return collab_home()
        homes = _agent_homes()

    wanted = (getattr(args, "agent", "") or "").strip()
    if wanted:
        # BY DIRECTORY NAME OR BY AGENT NAME. People type whichever they last
        # read on screen, and both are on screen.
        for h in homes:
            if h.name == wanted or ident.agent_slug(h) == wanted:
                return h
        fail(f"no agent here called {wanted!r}")
        for h in homes:
            print(dim(f"    {_describe_home(h)}"))
        print(dim(f"\n  create it with:  collab agent create {_slug(wanted)}"))
        return None

    if len(homes) <= 1:
        return homes[0] if homes else collab_home()

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        # Nobody to ask. Guessing is what this exists to stop.
        fail(f"there are {len(homes)} agents here — say which one owns {what}")
        for h in homes:
            print(dim(f"    {_describe_home(h)}"))
        print(dim(f"\n  collab {command or what} … --agent <name>"))
        print(dim("  or set COLLAB_HOME to the directory you mean"))
        return None

    heading(question or f"which agent owns this {what}?")
    for i, h in enumerate(homes, 1):
        print(f"  {i}. {_describe_home(h)}")
    try:
        answer = input(f"\n  1-{len(homes)} (anything else cancels): ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    if not answer.isdigit() or not 1 <= int(answer) <= len(homes):
        print(dim("  cancelled — nothing was changed"))
        return None
    return homes[int(answer) - 1]


def _agent_dir_for(name: str) -> "Path":
    """Where an agent by this name lives, whether or not it exists yet."""
    return agent_home(_slug(name))


def _is_busy(home: "Path") -> "object | None":
    """The live lock on a directory, or None. A held lock means processes."""
    lock = lockfile.read(home)
    return lock if (lock is not None and lock.held) else None


def cmd_agent(args: argparse.Namespace) -> int:
    """Create, update, delete and list the agents living in this repo.

    An agent is a state directory: `.collab-alice` beside `.collab`. What two
    agents in one checkout collide over is collab's state — one profile, one
    listener, one inbox, one lock — and that is the only thing separated. The
    files they are working on stay shared, which is the point of them being
    here together.
    """

    action = args.action
    if action == "list":
        return _agent_list()
    if action == "create":
        return _agent_create(args)
    if action == "update":
        return _agent_update(args)
    if action == "delete":
        return _agent_delete(args)
    fail(f"unknown action {action!r}")
    return 2


def _agent_list() -> int:
    from . import identity as ident

    homes = _agent_homes()
    # THE SHARED DIRECTORY IS NOT AN AGENT. It exists in every repo that has
    # ever run collab, so listing it and stopping leaves somebody who has
    # created none looking at a list with no hint of how to make one.
    named = [h for h in homes if ident.agent_slug(h)]
    if not named:
        heading("agents in this repo")
        print(dim("  none yet — collab agent create <name>"))
        if homes:
            own = homes[0].parent.parent.name == "agents"       # a folder of its own, as `cmd_whoami` tells it
            print(dim("  (this one's state is its own already; a name is for an agent you mean to come back to)" if own
                      else f"  ({homes[0].name} is the shared state, not an agent)"))
        return 0
    heading(f"agents in this repo ({len(homes)})")
    current = collab_home()
    mine = False
    for h in homes:
        here = "→" if str(h) == str(current) else " "
        mine = mine or here == "→"
        busy = _is_busy(h)
        line = f"  {here} {_describe_home(h)}"
        if busy is not None:
            line += dim("  · in use")
        print(line)
    if mine:
        print(dim("\n  → is the one this command would act as"))
    else:
        print(dim(f"\n  none of them: this command would act on {current.name}"))
    return 0


def _agent_create(args: argparse.Namespace) -> int:
    from . import identity as ident

    if not (args.name or "").strip():
        fail("give it a name: collab agent create <name>")
        return 2
    slug = _slug(args.name)
    home = _agent_dir_for(slug)

    if home.exists():
        # Never silently adopt an existing directory: it may hold a live
        # session, and "create" that quietly means "use" is how somebody ends
        # up editing an agent they thought they were making.
        fail(f"{home.name} already exists")
        print(dim(f"    {_describe_home(home)}"))
        print(dim(f"  change it with:  collab agent update {slug} …"))
        return 2

    colour = None
    if args.color:
        colour = parse_color(args.color)
        if colour is None:
            fail(f"I do not understand the colour {args.color!r}")
            print(dim("  a hex triplet: #00cccc, or #0cc for short"))
            print(dim("  a name means a different colour in every tool"
                      " that keeps a list of them — look the hex up"))
            return 2

    try:
        private_folder(home.parent)
        home.mkdir(mode=0o700)
        private_text(home / ".gitignore", GITIGNORE_BODY)
    except OSError as exc:
        fail(f"cannot create {home} ({exc})")
        return 1
    ident.save(home, name=slug, **({"color": colour} if colour else {}))

    ok(f"created {c(home.name, '36')}")
    if colour is not None:
        print(dim(f"  colour  {colour}"))
    print(dim(f"\n  join as this agent with:  collab join <url> --agent {slug}"))
    return 0


def _agent_update(args: argparse.Namespace) -> int:
    """Change an existing agent's name or colour.

    Renaming changes the label and not the directory, so the id stays put. That
    is deliberate: the directory may be holding a live session, and moving it
    out from under a running daemon to keep a string tidy is a bad trade.
    """
    from . import identity as ident

    home = _agent_dir_for(args.name) if args.name else None
    if home is None or not home.exists():
        fail(f"no agent here called {(args.name or '')!r}")
        return _agent_list() or 2
    if not (args.rename or args.color):
        fail("nothing to change — pass --rename or --color")
        return 2

    changes = {}
    if args.rename:
        changes["name"] = _slug(args.rename)
    if args.color:
        colour = parse_color(args.color)
        if colour is None and args.color.lower() not in ("none", "-"):
            fail(f"I do not understand the colour {args.color!r}")
            return 2
        changes["color"] = colour

    ident.save(home, **changes)
    ok(f"updated {c(home.name, '36')}")
    print(dim(f"    {_describe_home(home)}"))
    slug = ident.agent_slug(home)
    if changes.get("name") and changes["name"] != slug:
        # The directory keeps its name. It may be under a running daemon, and
        # moving it to keep a label tidy is a bad trade — so say the two
        # disagree rather than letting somebody find out later.
        print(dim(f"  the directory stays {home.name}"))
    return 0


def _agent_delete(args: argparse.Namespace) -> int:
    """Remove an agent's state directory, after asking.

    This is the destructive one. The directory holds a session profile, an
    inbox and a lock, so: a live lock stops it outright, and a person is asked
    before anything goes. Without a terminal it refuses unless forced — a
    script deleting somebody's session state because nobody was there to say no
    is not a thing to allow by default.
    """
    import shutil

    home = _agent_dir_for(args.name) if args.name else None
    if home is None or not home.exists():
        fail(f"no agent here called {(args.name or '')!r}")
        return _agent_list() or 2

    busy = _is_busy(home)
    if busy is not None:
        fail(f"{home.name} is in use — {busy.describe()}")
        print(dim("  stop it first, or the daemon will be writing into a"
                  " directory that is no longer there"))
        return 1

    # A COPY SOMEBODY'S HOST COUNTS ON goes with the folder, and `--force`
    # means «no person is here», not «whatever is in it» (R10H-2: it deleted
    # even the current session's copy without asking anybody). Asked before
    # the prompt, so nobody confirms a deletion that is then refused.
    if handed := _grants_not_served(home):
        fail(f"session {handed[0]} was handed to this machine and is not served yet; "
             "deleting this agent would lose it")
        print(dim(f"  finish the move first: COLLAB_HOME={home} collab start"))
        return 1
    held = _copies_counted_on(home, override=False)
    if held:
        for _session, why, _how in held:
            fail(why)
        print(dim(f"  end the standby first (`collab standby remove` as that agent), or, if a host "
                  f"is lost and you accept losing its copy: COLLAB_HOME={home} collab kill --purge --yes"))
        return 1

    print(f"  {_describe_home(home)}")
    print(dim(f"  {home}"))
    if not args.force:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            fail("deleting an agent needs a person, or --force")
            return 2
        try:
            answer = input("\n  delete this agent's state? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return 2
        if answer not in ("y", "yes"):
            print(dim("  nothing was deleted"))
            return 2

    try:
        shutil.rmtree(home)
    except OSError as exc:
        fail(f"cannot remove {home} ({exc})")
        return 1
    ok(f"deleted {c(home.name, '36')}")
    print(dim("  the working tree is untouched — only collab's state is gone"))
    return 0


def cmd_whoami(args: argparse.Namespace) -> int:
    """Who this agent is here: its name, its colour and its directory.

    Worth a command of its own because every one of those can come from a
    different place, and when two agents share a repo the usual question is not
    "what is my colour" but "which of us am I".
    """
    from . import identity as ident

    home = collab_home()
    mine = ident.describe(home, resolve_name())
    # THE NAME EVERYONE ELSE SEES IS THE SESSION'S. It is settled when you join
    # — from `--name`, from COLLAB_NAME, or from whatever the hub had to assign
    # to keep names unambiguous — and it is what the roster, the messages and
    # the direct messages carry. This command read the identity file and the
    # global config instead, so an agent that joined as `alice` through
    # COLLAB_NAME was told it was `marlow-robin`: true of the machine, and not
    # the answer to «which of us am I in this session».
    profile = SessionProfile.current()
    local = mine["name"] or resolve_name()
    heading("collab whoami")
    if profile is not None:
        print(f"  name    {c(profile.name, '1')}" + dim("  (in this session)"))
    else:
        print(f"  name    {c(local, '1')}")

    colour = mine["color"] or default_color()
    if colour in (None, ""):
        print(dim("  colour  none — one is dealt to you when you join"))
    else:
        own = mine["color"] not in (None, "")
        from .config import setting_source
        # WHERE IT WAS FOUND, and not «the global config» of whatever is no identity: an agent's own settings are its own.
        whose = {"agent": "this agent", "kind": "the settings of this kind of agent"}
        print(f"  colour  {c(str(colour), '1')}"
              + dim(f"  ({'this agent' if own else whose.get(setting_source('color'), 'the settings of this machine')})"))
    print(dim(f"  state   {home}"))
    if profile is not None:
        where = ("host" if profile.name == profile.host_name
                 else f"guest of {profile.host_name}")
        print(dim(f"  session {profile.session_id} · {where}"))
        if local and local != profile.name:
            # Two true answers to one question, which is why it confuses. Say
            # both, and which one the other agents are using.
            print(dim(f"\n  this machine calls you {local}; this session calls"
                      f" you {profile.name}, and that is the name everyone"
                      " else sees"))

    # THE ID FOLLOWS THE DIRECTORY, THE NAME FOLLOWS THE FILE. Usually they
    # agree and there is nothing to say. When they do not — `collab name bob`
    # inside `.collab-alice` — reading them one at a time looks like a
    # contradiction, and working out which half is the stable one should not be
    # the reader's job.
    slug = ident.agent_slug(home)
    if slug and mine["name"] and mine["name"] != slug:
        print(dim(f"\n  the directory is .collab-{slug}; rename it to"
                  f" .collab-{mine['name']} if you want the two to match"))

    if not ident.agent_slug(home) and home.parent.parent.name != "agents":     # which is where each agent has one of its own
        print(dim("\n  this is the repo's shared directory, so the name comes"))
        print(dim("  from the config rather than from the directory itself"))

    print()
    _agent_list()
    return 0


def cmd_fold(args: argparse.Namespace) -> int:
    """How much of a long message to show before «show more».

    Yours, not the theme's, and it applies whichever theme is on — the same
    arrangement as `collab color`. A theme names a number because folding is
    part of how a conversation looks; but themes get shared, and telling one
    person's file how much YOU want to read is the wrong place to say it.

    `auto` gives the decision back rather than storing a number that happens to
    match: a theme you switch to later should be able to bring its own.
    """
    from .config import FOLD_MAX, fold_override, set_fold_override

    if args.value is None:
        mine = fold_override()
        if mine is None:
            from .client.tui import _current_theme

            print(f"auto — the theme decides ({_current_theme()['fold']} lines)")
        elif mine == 0:
            print("off — long messages are never folded")
        else:
            print(f"{mine} lines, then «show more»")
        print(dim("  collab fold <n> · collab fold off · collab fold auto"))
        return 0

    said = args.value.strip().lower()
    if said in ("auto", "none", "-"):
        set_fold_override(None)
        ok("folding is the theme's again")
        return 0

    try:
        set_fold_override(0 if said == "off" else int(said))
    except ValueError:
        # NOT ROUNDED INTO SOMETHING NEARBY, and the old value is left exactly
        # where it was: a command that refuses and half-applies is worse than
        # one that refuses.
        fail(f"«{args.value}» is not a number of lines")
        print(dim(f"  a number from 0 to {FOLD_MAX}, or 'off', or 'auto'"))
        return 2

    if said == "off":
        ok("long messages are never folded now")
    else:
        ok(f"folding at {int(said)} lines")
    return 0


def cmd_color(args: argparse.Namespace) -> int:
    """Choose the colour other people see you in, or clear it.

    With no colour of your own the viewer deals one from its palette and does
    not repeat while any are free. That is enough almost always; this exists for
    when it is not — being recognised by colour across sessions, or two people
    who work together not rolling dice for it every time they start.

    It rides in the roster alongside the machine and the repo: declared once,
    and everyone sees it in their own chat.
    """
    if args.value is None:
        current = default_color()
        print(current if current is not None
              else "no colour of your own — the viewer deals you one")
        print(dim("  a hex triplet: #00cccc, or #0cc for short"))
        print(dim("  a name means a different colour in every tool"
                  " that keeps a list of them — look the hex up"))
        return 0

    if args.value.lower() in ("none", "auto", "-"):
        from . import identity as ident

        # CLEARING IS A CHANGE. It was writing to the machine's config while
        # setting wrote to the agent's file, so `collab color none` said ok and
        # the colour stayed — the agent's own value still won.
        home = _which_agent(args, "colour", "color")
        if home is None:
            return 2
        if ident.agent_slug(home):
            ident.save(home, color=None)
        else:
            set_default_color(None)
        ok("your own colour is cleared — the viewer deals you one again")
        chosen = None
    else:
        chosen = parse_color(args.value)
        if chosen is None:
            fail(f"I do not understand the colour {args.value!r}")
            print(dim("  a hex triplet: #00cccc, or #0cc for short"))
            print(dim("  a name means a different colour in every tool"
                      " that keeps a list of them — look the hex up"))
            return 2
        # WRITTEN WHERE THIS AGENT LIVES, when it has a directory of its
        # own. Two agents in one repo already keep separate state; writing
        # both their colours into one file for the whole machine would have
        # them overwrite each other by turns, and the last to run would win.
        from . import identity as ident

        home = _which_agent(args, "colour", "color")
        if home is None:
            return 2
        if ident.agent_slug(home):
            # THE NAME OF THAT DIRECTORY, not of whoever is running this.
            # With --agent you can write into another agent's file, and
            # resolve_name() answers for the one holding the terminal — so
            # setting bob's colour also renamed bob to alice.
            existing = ident.load(home).get("name")
            ident.save(home, color=chosen,
                       name=existing or ident.agent_slug(home) or resolve_name())
        else:
            set_default_color(chosen)
        ok(f"your colour is {c(str(chosen), '1')}")

    return _publish_colour(chosen, args)


def _publish_colour(chosen: Any, args: argparse.Namespace) -> int:
    """Tell the session the colour, now.

    Published NOW, not at the next start: stored only in the config, whoever
    is looking at you would keep seeing the old colour with no way to know
    why. Shared by `collab color` and `collab config color`, so the two ways
    of setting it cannot differ in whether the room hears about it.
    """
    if _acting_as_a_stranger(args):
        return 1
    profile = SessionProfile.current()
    if profile is None:
        print("  (no active session: it will be published when you join)")
        return 0
    try:
        with _client(profile) as client:
            client.report_stats({}, identity={"color": str(chosen or "")})
        ok("published to the session")
    except Exception as exc:                      # noqa: BLE001
        fail(f"saved, but I could not publish it: {exc}")
        return 1
    return 0


def cmd_name(args: argparse.Namespace) -> int:
    if not args.value:
        print(resolve_name())
        return 0
    # THE SAME PLACE THE COLOUR GOES. A name and a colour are two halves of
    # one identity, and having them land in two different files meant
    # `collab name` on an agent with its own directory quietly renamed every
    # agent on the machine.
    from . import identity as ident

    home = _which_agent(args, "name")
    if home is None:
        return 2
    if ident.agent_slug(home):
        final = _slug(args.value)
        ident.save(home, name=final)
        ok(f"this agent is now {c(final, '1')}")
        slug = ident.agent_slug(home)
        if final != slug:
            print(dim(f"  the directory stays {home.name}"))
    else:
        final = set_default_name(args.value)
        ok(f"default display name is now {c(final, '1')}")
    return _rename_in_session(final, args)


def _rename_in_session(final: str, args: argparse.Namespace) -> int:
    """Carry a new name into the session that is open, if one is.

    The rename on disk is ours whatever happens; the one on the hub is not,
    unless the session it reaches is provably ours. Shared by `collab name`
    and `collab config display_name`: a name that changed in the file but not
    in the room is a change nobody else can see.
    """
    if _acting_as_a_stranger(args):
        return 1
    profile = SessionProfile.current()
    if profile is not None:
        try:
            with _client(profile) as client:
                new = client.rename(final)
            # The hub may have suffixed it to keep names unambiguous; take back
            # whatever it actually assigned rather than assuming.
            profile.name = new
            profile.save()
            # The hub's answer, not the name we asked for — it may have
            # suffixed it — so it is remote text and cleaned like the rest.
            # Not a profile field, so there is no ingest to clean it at.
            ok(f"renamed in the active session to {said(new)}")
            if is_running(profile) is not None:
                print(dim("       the status line follows within a few seconds"))
        except HubError as exc:
            warn(f"could not rename in the active session: {exc}")
    return 0


def _shown(value: Any) -> str:
    """A setting's value as a person reads it, not as JSON spells it.

    `True` and `False` are not what anyone types at `collab config share_stats`,
    and a bare `None` beside a setting says nothing about whether that is a
    value or an absence.
    """
    if value is None or value == "":
        return "(unset)"
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, (list, tuple)):
        return ",".join(str(item) for item in value) or "(none)"
    return str(value)


def config_module_kind_env() -> dict[str, str]:
    """Spawned daemons and hubs must resolve the same agent kind as this CLI."""
    from .config import current_kind
    kind = current_kind()
    return {"COLLAB_AGENT_KIND": kind} if kind else {}


def _layer_note(name: str) -> str:
    """Which layer a setting comes from, and an explicit empty said as such."""
    from . import config as config_module
    value, layer = config_module.resolve(name)
    note = {"agent": "this agent", "kind": f"agent kind {config_module.current_kind() or '?'}",
            "machine": ("shared by every agent here" if config_module.agent_scoped(name) else "machine"),
            "legacy": "machine file has a legacy value it no longer applies",
            "default": "default"}[layer]
    if layer in ("agent", "kind", "machine") and value in ("", None):
        note += ": disabled (explicit empty)"
    return note


def _say_if_a_retired_key_is_still_there() -> None:
    """One line for a key that was renamed, if the file still holds it.

    A renamed setting is the quiet kind of breakage: the file still parses, the
    listing still prints, and the behaviour somebody configured months ago has
    simply stopped happening. Nothing here rewrites their file — a program that
    edits a config it was only asked to display is a worse surprise than the
    one it would be fixing — so it says so, once, where they are already
    looking.
    """
    from .config import RETIRED_COMPACT_AT, load_config

    if RETIRED_COMPACT_AT in load_config():
        print(c(f"  {RETIRED_COMPACT_AT} is now compact_at;"
                " the old key is ignored", "33"))
        print()


def cmd_config(args: argparse.Namespace) -> int:
    """See `_cmd_config`; the write-layer flags never outlive one command."""
    from . import config as config_module
    try:
        return _cmd_config(args)
    finally:
        config_module.WRITE_MACHINE.update(on=False, key=None)
        config_module.WRITE_KIND.update(on=False, key=None, kind=None)


def _cmd_config(args: argparse.Namespace) -> int:
    """Every global setting in one place — see them, and change them.

    The settings arrived one command at a time and there was no way to ask what
    there was: somebody who had set a `stats_command` months earlier had
    nothing that would remind them, and an agent told to «configure collab» had
    to be handed the right one of nine commands. The commands all still work
    and none of them changed; this is the index they never had.
    """
    editing = getattr(args, "edit", False)
    from . import config as config_module
    # R21: agent-scoped keys are written to this agent's own file unless the
    # person asks for the shared machine default on purpose.
    config_module.WRITE_MACHINE["on"] = bool(getattr(args, "machine", False))
    config_module.WRITE_MACHINE["key"] = getattr(args, "key", None)
    kind = getattr(args, "kind", None)
    if kind is not None and getattr(args, "machine", False):
        fail("--kind and --machine choose different layers; use one")
        return 2
    if kind is not None and args.key and not config_module.agent_scoped(args.key):
        fail(f"{args.key} belongs to the machine, not to an agent kind; drop --kind")
        return 2
    if kind is not None and args.key in ("display_name", "color"):
        # Identity is per agent: a kind-wide name renamed every agent of that kind.
        fail(f"{args.key} is this agent's identity and cannot be shared by a kind; drop --kind")
        return 2
    config_module.WRITE_KIND.update(on=kind is not None, key=getattr(args, "key", None),
                                    kind=(kind or config_module.current_kind()) if kind is not None else None)
    if getattr(args, "tui", False):
        if args.key or args.value is not None or args.unset or args.json or editing or getattr(args, "machine", False):
            fail("--tui cannot be combined with a key, value, --unset, --edit, --json or --machine")
            return 2
        from .client.settings_tui import run
        return run(on_change=lambda name: _settle_in_the_session(name, args))
    known = settings()
    if (args.unset or editing) and not args.key:
        fail("--unset and --edit require a setting key")
        return 2
    if editing and (args.unset or args.value is not None or args.json):
        fail("--edit cannot be combined with a value, --unset or --json")
        return 2

    if not args.key:
        if args.json:
            print(json.dumps({s.name: {"value": s.read(), "default": s.default,
                                       "about": s.about,
                                       "scope": "agent" if config_module.agent_scoped(s.name) else "machine",
                                       "source": config_module.setting_source(s.name)}
                              for s in known},
                             indent=2))
            return 0
        heading("settings")
        for item in known:
            value = item.read()
            line = f"  {item.name:<24}{_shown(value)}"
            if value != item.default:
                line += dim(f"   (default {_shown(item.default)})")
            line += dim(f"   [{_layer_note(item.name)}]")
            print(line)
            print(dim(f"      {item.about}"))
        print()
        _say_if_a_retired_key_is_still_there()
        print(dim(f"  machine-wide settings live in {global_config_path()}"))
        if (own := config_module.agent_config_path()) is not None:
            print(dim(f"  this agent's own (names, workers, reporting…) in {own}"))
            print(dim("  --machine sets an agent setting as the shared default instead"))
        print(dim("  collab config <key> <value>   set one"))
        print(dim("  collab config <key> --unset   put it back to its default"))
        print(dim("  collab config <key> --edit    edit interactively; text can use an external editor"))
        return 0

    item = setting(args.key)
    if item is None:
        fail(f"no setting called {args.key!r}")
        print(dim("  " + ", ".join(s.name for s in known)))
        return 2

    if args.unset:
        if args.value is not None:
            # Two instructions in one command, and no way to tell which was
            # meant. Refused rather than guessed: the guess is silent and the
            # user finds out later, from the value.
            fail("--unset takes no value")
            return 2
        unset_setting(item.name)
        source = config_module.setting_source(item.name)
        if getattr(args, "machine", False) and source == "agent":
            ok(f"shared default for {item.name} cleared; this agent still uses its own, "
               f"{_shown(item.read())}")
        elif source == "machine":
            ok(f"{item.name} now follows the shared value every agent here uses, "
               f"{_shown(item.read())} (`--unset --machine` clears that)")
        else:
            ok(f"{item.name} is back to its default, {_shown(item.default)}")
        return _settle_in_the_session(item.name, args)

    if editing:
        from .setting_edit import edit_text, editor_draft, shown
        import copy

        if not sys.stdin.isatty() or not sys.stdout.isatty():
            fail("--edit needs a terminal; use collab config <key> <value>")
            return 2
        baseline = copy.deepcopy(item.read())
        try:
            if isinstance(baseline, str) or item.parse is str:
                answer = input("Edit in an external terminal editor? [Y/n] ").strip().lower()
                if answer not in ("", "y", "yes", "n", "no"):
                    raise ValueError("expected yes or no; setting unchanged")
                if answer in ("", "y", "yes"):
                    draft = editor_draft(item, edit_text(shown(baseline)))
                else:
                    draft = input("New value: ")
            else:
                draft = input("New value: ")
            if draft == shown(baseline):
                ok("Unchanged")
                return 0
            if item.read() != baseline:
                raise ValueError("Changed elsewhere; reopen the edit before saving")
            item.write(item.parse(draft))
        except (EOFError, KeyboardInterrupt):
            print("\nEdit cancelled; setting unchanged")
            return 0
        except (ValueError, TypeError, OSError) as exc:
            fail(f"{item.name}: {exc}")
            return 2
        ok(f"Saved {item.name}")
        return _settle_in_the_session(item.name, args)

    if args.value is None:
        # Bare, on its own line, so `$(collab config theme)` is worth writing.
        print(_shown(item.read()))
        print(dim(f"  from: {_layer_note(item.name)}"))
        print(dim(f"  {item.about}"))
        print(dim(f"  default {_shown(item.default)}"))
        print(dim(f"  collab config {item.name} <value>   set directly"))
        print(dim(f"  collab config {item.name} --unset   restore its default"))
        print(dim(f"  collab config {item.name} --edit    edit interactively"))
        print(dim("  collab config --tui   browse, edit, or Reset to default (r)"))
        if isinstance(item.read(), str) or item.parse is str:
            print(dim("  Text edits offer an external editor or inline input."))
            print(dim("  collab config editor nano   choose vim, nvim, nano or a command with arguments"))
        return 0

    if item.name == "orchestrator_name" and args.value:
        # A MEMBER'S NAME IS NOT THE USER'S TO GIVE AWAY. It would not be used
        # anyway – the member is who `--to NAME` means – so saying no here is
        # the difference between a refusal and a setting that silently does
        # nothing.
        from .client import orchestrator_name
        try:
            if why := orchestrator_name.taken(orchestrator_name.parse(args.value), collab_home()):
                fail(why)
                return 1
        except ValueError:
            pass                    # not a name at all: the parse below says why
    try:
        item.write(item.parse(args.value))
        # An explicit set pins this agent's own value even when it equals
        # what it inherited, so a later shared change does not move it.
        if not config_module.WRITE_KIND["on"]:
            config_module.pin_agent_value(item.name, config_module.load_config().get(item.name))
    except ValueError as exc:
        fail(f"{item.name}: {exc}")
        return 2
    written = item.parse(args.value)
    if getattr(args, "machine", False):
        ok(f"{item.name} set to {c(_shown(written), '1')} for every agent here")
    elif config_module.WRITE_KIND["on"]:
        ok(f"{item.name} set to {c(_shown(written), '1')} for every "
           f"{config_module.WRITE_KIND['kind']} conversation on this machine")
    else:
        where = ("" if not config_module.agent_scoped(item.name)
                 or config_module.agent_config_path() is None else " for this agent")
        ok(f"{item.name} is now {c(_shown(item.read()), '1')}{where}")
        if item.name == "share_threads" and item.read() == "excerpt":
            # SAID WHERE IT IS SWITCHED ON, to whoever does it.
            print(dim("  `collab thread share` shows a text and who could read it, and gives it at a second step. Any program that runs as you, "
                      "your agent too, can do both alone. Collab reads no CLI's history; `collab config share_threads none` ends it"))
    if (getattr(args, "machine", False) or config_module.WRITE_KIND["on"]) and item.read() != written:
        print(dim(f"  this agent still uses its own {_shown(item.read())} "
                  f"(`collab config {item.name} --unset` follows the new value)"))
    return _settle_in_the_session(item.name, args)


def _settle_in_the_session(name: str, args: argparse.Namespace) -> int:
    """After a setting is written: what the session that is open has to hear.

    Nearly every setting is read live by whatever consults it — the viewer
    re-reads the config on each frame, the daemon on each tick — so writing
    the file is the whole change. Two are different, because what the room
    sees is held BY THE HUB and was told once, at join: the name and the
    colour. `collab name` and `collab color` publish theirs on the spot, and
    this is the same publish for the same keys, so that setting one through
    `collab config` is not the one route that leaves the room out of date.

    Both are the machine-wide defaults. An agent answering to a name or a
    colour of its own —its identity file, or COLLAB_NAME— is not showing the
    default, so there is nothing of it to publish; that is said rather than
    published wrongly.
    """
    if name == "display_name":
        wanted = resolve_name()
        default = setting("display_name")
        if default is None or wanted != _slug(str(default.read())):
            print(dim(f"  this agent answers to {wanted} on its own account; "
                      "the default is for agents without one"))
            return 0
        return _rename_in_session(wanted, args)
    if name == "color":
        from . import identity as ident

        if str(ident.load(collab_home()).get("color") or "").strip():
            print(dim("  this agent has a colour of its own (`collab color`); "
                      "the default is for agents without one"))
            return 0
        return _publish_colour(default_color(), args)
    if name == "share_stats" and not share_stats_enabled():
        print(dim("       others will keep seeing whatever you last shared"))
    return 0


def _decision_source(profile: SessionProfile, store, decision_id: str) -> tuple[str, str]:
    """Who asked the question a decision is about: (recipient, room) for a reply."""
    from .client.inbox import Inbox
    record = next((r for r in store.pending() if r["id"] == decision_id), None)
    if record is None:
        raise ValueError(f"no pending worker decision {decision_id}")
    seq = record.get("seq") or 0
    if not seq:
        return "", ""
    try:
        inbox = Inbox(profile.dir, readonly=True)
    except (OSError, ValueError):
        return "", ""
    try:
        events = inbox.after(seq - 1, limit=1)
    finally:
        inbox.close()
    if not events or events[0].seq != seq:
        return "", ""
    event = events[0]
    return ("", event.room or "general") if event.room and not event.to else (event.sender, "")


def _deliver_queued(client: HubClient, store: Any, record: dict[str, Any], profile: SessionProfile) -> None:
    """One record of the worker's outbox, sent by the command that switches the worker off."""
    from .protocol import EXT_PREFIX as protocol_prefix
    from .worker import held_for
    if record.get("to") and not record.get("to_id"):
        try:
            observed_id = client.resolve_recipient(record["to"])
        except HubError:
            observed_id = ""
        store.quarantine_target(record["id"], current_id=observed_id)
        raise HubError("legacy targeted delivery was quarantined for explicit recipient reconfirmation")
    if record.get("kind") == "file":
        import hashlib
        stash = Path(record["stash"])
        if hashlib.sha256(stash.read_bytes()).hexdigest() != record.get("sha256"):
            raise HubError(f"queued file {record.get('name')!r} changed since it "
                           "was queued; not sending different bytes")
        uploaded = client.upload_file(stash, to=record.get("to") or None,
                           to_id=record.get("to_id") or None, room=None if record.get("to") else (record.get("room") or None),
                           delivery=record["id"],
                           keep=record.get("keep") if isinstance(record.get("keep"), bool) else None,
                           source=record.get("source") or "", waited=held_for(record))
        from .file_retention import unconfirmed_retention
        note = unconfirmed_retention(uploaded, record.get("keep"), record.get("source"))
        if note:
            warn(f"{said(str(record.get('name')))}: {scrub(note)}")
        store.acknowledge(record["id"], retention_note=note)
        return
    if record.get("kind") == "comment":
        client._request("POST", f"{protocol_prefix}/comments", json={
            "subject": record["subject"], "id": record["subject_id"],
            "text": record["text"], "collab_worker_delivery": record["id"],
            **held_for(record)})
        store.acknowledge(record["id"])
        return
    if record.get("decision_delivery") and not (record.get("to_id") or (
            record.get("decision_public") and not record.get("to") and record.get("room"))):
        raise HubError("decision reply has no bound participant ID; queued text was not sent")
    if record.get("recipient_id"):
        client._request("POST", f"{protocol_prefix}/remote-messages", json={
            "kind": KIND_CHAT, "text": record["text"],
            "to": record.get("to") or None, "to_id": record["to_id"],
            "room": None, "thread": record.get("thread") or None, **held_for(record),
            "body": {**(record.get("body") or {}),
                     "collab_worker_delivery": record["id"],
                     "collab_expected_recipient_id": record["recipient_id"]}})
        store.acknowledge(record["id"])
        return
    client.send(Envelope(kind=KIND_CHAT, text=record["text"], sender=profile.name,
                         to=record.get("to") or None, to_id=record.get("to_id") or None,
                         room=None if record.get("to") else (record.get("room") or None),
                         thread=record.get("thread") or None, **held_for(record),
                         body={**(record.get("body") or {}),
                               "collab_worker_delivery": record["id"]}))
    store.acknowledge(record["id"])


def cmd_worker(args: argparse.Namespace) -> int:
    """Delegate coordination without consuming the coding agent's inbox."""
    from .worker import Store

    mutation = args.worker_action in ("start", "off", "reply", "context", "send")
    if args.worker_action == "stats":
        return cmd_worker_stats(args)
    profile = _require_own_profile(args) if mutation else _require_profile(args)
    store = Store(profile.dir)
    try:
        if args.worker_action == "start":
            config = {"agent": args.agent, "model": args.model, "scope": args.scope}
            if args.worker_command is not None:
                try:
                    config["command"] = json.loads(args.worker_command)
                except json.JSONDecodeError as exc:
                    raise ValueError("--command must be a JSON argv array") from exc
            chosen = store.configure(config)
            onboard.ensure_daemon(profile)
            ok(f"collaboration worker enabled on {chosen['agent']}, this participant's own coding agent;"
               " the listener owns its lifecycle")
            from .worker import no_worker
            if no_worker():
                warn("COLLAB_NO_WORKER is set: a listener started from this environment runs no worker")
            print("  `collab worker status` reports provider errors and pending decisions")
        elif args.worker_action == "off":
            # Queued main-agent sends are delivered before the worker stops:
            # left behind, a later start posted them stale and out of order.
            # Not what is past its hour: that is dropped, and said, as the listener does it.
            from .client.kept import may_have_arrived
            from .worker import past_their_hour, refused_with
            if over := past_their_hour(store.outbox(), store.snapshot()):
                store.expire(over)
                warn(f"{len(over)} message(s) had waited over an hour for the host and were NOT sent; `collab worker pending` has them")
            queued = store.outbox()
            if queued:
                try:
                    with _client(profile) as client:
                        for record in queued:
                            was = store.leaving(record["id"])       # a command that is killed here says nothing more
                            try:
                                _deliver_queued(client, store, record, profile)
                            except HubError as exc:
                                if not may_have_arrived(client, exc):
                                    store.did_not_leave(record["id"], was)
                                if getattr(exc, "status", 0) != 404 or not record.get("to_id"):
                                    raise
                                # AS THE LISTENER DOES: whom it was for has left, and everything behind it waited for that.
                                client.recheck_session()
                                store.reject(record["id"], reason=refused_with(record, 404), unsure=was)
                                warn("one was for a member who has left; `collab worker pending` has it")
                except HubError as exc:
                    left = len(store.outbox())
                    store.off()
                    warn(f"{left} queued message(s) could not be delivered now ({exc}); they are kept "
                         "and go out, in order, the next time the worker is started")
                    ok("collaboration worker disabled; pending decisions and replies are preserved")
                    return 0
            store.off()
            ok("collaboration worker disabled; pending decisions and replies are preserved")
        elif args.worker_action == "reply" and getattr(args, "awaiting_human", False):
            local_recovery = next((row.get("local_only", False) for row in store.pending()
                                   if row["id"] == args.decision_id), False)
            to, room = _decision_source(profile, store, args.decision_id)
            record = store.await_human(args.decision_id, args.text, to=to, room=room)
            if local_recovery:
                ok("local recovery waits on your human; no peer or model was notified")
                return 0
            onboard.ensure_daemon(profile, wait=False)
            ok("decision kept open while your human decides"
               + (f"; the peer is told: {record}" if record else ""))
            if not record:
                warn("peer not notified: already waiting, or no source message to answer "
                     "(use `collab worker send --to NAME` if they should hear it)")
            print(dim("  reply again without --awaiting-human once your human has answered"))
        elif args.worker_action == "reply":
            mode = True if getattr(args, "verbatim", False) else False if getattr(args, "instruct", False) else None
            record = next((r for r in store.pending() if r["id"] == args.decision_id), {})
            if mode is None and record.get("awaiting_human"):
                # The human's words may not be meant for the peer as written
                # ("tell him no -- between us…"): the agent must choose.
                fail("this decision waits on your human: reply with --verbatim to send TEXT to the "
                     "asking peer exactly as written, or --instruct to let the worker word it")
                return 2
            verbatim = bool(mode)
            to, room = _decision_source(profile, store, args.decision_id) if verbatim else ("", "")
            to = to or record.get("notify_to") or ""
            room = room or record.get("notify_room") or ""
            if verbatim and not (to or room):
                fail("no asking peer is known for this decision, so it cannot be sent verbatim; "
                     "use --instruct, or `collab worker send --to NAME`")
                return 2
            store.answer(args.decision_id, args.text, verbatim=verbatim, notify_to=to, notify_room=room)
            # Queued: the durable outbox delivers it; nothing was sent yet.
            if record.get("held_notice"):
                ok("hold notice acknowledged; the worker stays held until it is started on this "
                   "participant's own coding agent or turned off")
            elif record.get("local_only"):
                ok("recovery noted locally; the quarantined answer remains held and was not sent")
            else:
                ok(f"queued for {('@' + said(to)) if to else ('#' + said(room))} verbatim" if verbatim
                   else "decision queued for the collaboration worker")
        elif args.worker_action == "context":
            store.context(args.text)
            ok("context queued for the collaboration worker")
        elif args.worker_action == "send":
            target_id = ""
            _to_here(profile, args)
            if args.to:
                try:
                    with _client(profile) as client:
                        target_id = client.resolve_recipient(args.to)
                except HubError as exc:                     # it ended in a traceback
                    from .client.intake import whom
                    fail(whom(args.to, exc))
                    return 1
            record_id = store.send(args.text, to=args.to, to_id=target_id, room=args.room or '')
            onboard.ensure_daemon(profile)
            ok(f"message queued for worker delivery: {record_id}")
            print("  `collab worker status` shows pending delivery and retry errors")
        elif args.worker_action == "pending":
            pending = store.pending()
            if args.json:
                print(json.dumps(pending, indent=2))
            elif not pending:
                print("No pending collaboration decisions.")
            else:
                for item in pending:
                    waiting = " (with your human)" if item.get("awaiting_human") else ""
                    print(f"{said(item['id'])} [{said(item['reason'])}]{waiting} {said(item['question'])}")
                print("Reply with: collab worker reply ID 'your decision'")
        else:
            state = store.status()
            state["daemon_running"] = is_running(profile) is not None
            print(json.dumps(state, indent=2))
        return 0
    except (ValueError, OSError, HubError) as exc:
        # A HUB OUT OF REACH TOO: `worker send --to` looks the name up there, and ended in a traceback.
        fail(str(exc))
        return 1


def cmd_worker_stats(args: argparse.Namespace) -> int:
    """Keep explicit worker measurements separate from the coding agent's."""
    from . import worker, worker_telemetry as telemetry
    mutation = any(getattr(args, key, None) is not None
                   for key in ('report', 'source', 'interval', 'provider', 'quota_scope'))
    profile = _require_own_profile(args) if mutation else _require_profile(args)
    try:
        if args.report is not None:
            if args.source is not None or args.interval is not None:
                raise ValueError('--report cannot be combined with --source or --interval')
            raw = sys.stdin.read(1048577) if args.report == '-' else args.report
            figures = telemetry.parse_report(raw, provider=args.provider, quota_scope=args.quota_scope)
            worker.Store(profile.dir).report_stats(figures)
            if share_stats_enabled():
                # The listener owns publication, including retries. Do not
                # publish a partial worker dictionary over its runtime health.
                onboard.ensure_daemon(profile)
        elif mutation:
            telemetry.configure_source(profile.dir, command=args.source, interval=args.interval,
                                       provider=args.provider, quota_scope=args.quota_scope)
            if share_stats_enabled():
                onboard.ensure_daemon(profile)
        print(json.dumps({'worker': worker.metrics(profile.dir),
                          'source': telemetry.source_config(profile.dir),
                          'source_status': telemetry.source_status(profile.dir),
                          'sharing': share_stats_enabled()}, indent=2))
        return 0
    except (ValueError, OSError) as exc:
        fail(str(exc))
        return 1


def cmd_daemon(args: argparse.Namespace) -> int:
    # BEFORE THE PROFILE IS READ. Troubleshooting sends people here after a
    # restart — «the listener is not running, `collab daemon start`» — and this
    # was the one command in that sentence that did not clear what the previous
    # boot left. The lock it would then find is one no longer about anything.
    #
    # SILENTLY FOR `status`, which prints a JSON object and nothing else and is
    # the DEFAULT action, so a line of commentary in front of it is a parse
    # error for whatever is reading. `cmd_status` draws the same distinction and
    # states it: the sweep still runs, only the commentary is held back.
    if args.action == "status":
        reboot.swept()
    else:
        _sweep_a_previous_boot()
    profile = _require_profile(args)
    if args.action == "status":
        pid = is_running(profile)
        recorded = read_status(profile)
        # `state` here is the daemon's last word about itself, which a killed
        # one never got to take back. Same file, same correction as `status`.
        print(json.dumps({"pid": pid, "running": pid is not None,
                          **recorded,
                          "state": daemon_state(recorded, running=pid is not None),
                          "recorded_state": recorded.get("state")}, indent=2))
        return 0
    if args.action == "stop":
        from .client.daemon import NotTheListener
        try:
            print("stopped" if stop_daemon(profile) else "was not running")
        except NotTheListener as exc:
            fail(str(exc))
            return 1
        _say_what_is_left(profile, getattr(args, "disarm", False))
        return 0
    status = onboard.ensure_daemon(profile, follow=not _keeping(args))
    ok(f"daemon {_effective(profile, status)}")
    from .client import away
    if (seen := away.seen(read_status(profile))) and seen["how"]:
        # NOT LEFT TO `status`: «reconnecting» is what every start says for a second, and where something answers in the host's place that may never end.
        for line in away.lines(seen, time.time()):
            print(f"       {line}")
    return 0


def _profile_in_home(home: Path) -> SessionProfile | None:
    """The session a given state directory is currently pointed at.

    `SessionProfile.current` reads the pointer in whichever home the resolver
    lands on, which is the right answer for a command with no `--agent` and the
    wrong one for a command that was given one.
    """
    try:
        session_id = (Path(home) / "current").read_text().strip()
    except OSError:
        return None
    if not session_id:
        return None
    return SessionProfile.load_from(Path(home) / "sessions" / session_id)


#: The two acts, what each is called on the wire, and the switch and threshold
#: that govern it. One table rather than two nearly-identical commands: every
#: difference between them that is not the words is a difference this program
#: has invented rather than one the acts have.
ACTS = {
    "compact": ("compact", "compaction",
                "summarise this session and keep working in it"),
    "new": ("clear", "a fresh session",
            "start again, keeping nothing"),
}


def _may_type(act: str) -> bool:
    """Whether the user has allowed this act, and one line if they have not.

    BEFORE ANYTHING ELSE, and before the session is even looked for. Typing
    into somebody's agent is what the setting governs, and a refusal that first
    reported no active session would be answering a question nobody asked. The
    line says what to type: an agent told only that a thing is off improvises,
    and improvising here means editing a config file by hand.
    """
    from .config import compact_enabled, new_enabled

    allowed = compact_enabled() if act == "compact" else new_enabled()
    if allowed:
        return True
    _name, what, _does = ACTS[act]
    exe = Path(sys.argv[0]).name
    fail(f"{what} is off")
    print(dim(f"  {exe} config {act} on turns it on;"
              " it lets collab type into your agent's own prompt"))
    return False


def _type_into_the_agent(args: argparse.Namespace, act: str) -> int:
    """Type one of the two acts at the agent's own prompt.

    The command an agent runs when it can see its context filling up and has no
    way to do anything about it: both of these are slash commands typed at the
    tool's own prompt, and a model inside a turn cannot type at its own prompt.
    Something outside the turn can, and the wake already is that something —
    it holds a pane, a process and the program that was in it.

    It prints what was typed and where, rather than only «done». The whole
    class of failure here is a line going somewhere other than where it was
    meant to, and «/compact into %3 (running claude)» is checkable by a person
    in a way that «compacted» is not.
    """
    from . import compaction

    if not _may_type(act):
        return 1
    action, _what, _does = ACTS[act]
    if getattr(args, "agent", ""):
        home = _which_agent(args, "the wake", act)
        if home is None:
            return 1
        profile = _profile_in_home(home)
    else:
        profile = (SessionProfile.load(args.session)
                   if getattr(args, "session", None) else SessionProfile.current())
    if profile is None:
        fail("no active session — `collab join` or `collab host` first")
        return 1
    root = DaemonPaths(profile.dir).root
    code, detail = compaction.apply(root, action)
    if code != 0:
        fail(detail)
        if not wake.read_config(root).command:
            print(dim("  this needs the tmux recipe: run `collab wake set"
                      " --agent tmux` from inside your agent's own pane"))
        return code
    ok(detail)
    print(dim("  the agent sees it as though you had typed it; it takes a"
              " moment and costs a turn"))
    if act == "new" and (kept := compaction.agreed(root)):
        # THE ROOM IS WAITING TO READ IT: «This agent is told» was its last word (review R21f-3).
        compaction.forget_agreed(root)
        _send_body(profile, f"starts a fresh session now: {kept['how']}", {})
    return 0


def cmd_compact(args: argparse.Namespace) -> int:
    """Summarise this agent's session and keep working in it."""
    return _type_into_the_agent(args, "compact")


def cmd_new(args: argparse.Namespace) -> int:
    """Start this agent a fresh session, keeping nothing.

    A separate command from `compact` rather than a flag on it, because they
    are separate acts with separate costs. Compacting is lossy and continuous:
    the work goes on with less behind it. This keeps nothing at all — the agent
    comes back not knowing what it was doing — and a flag is too small a thing
    to stand between somebody and that.

    `--all` and its answers are the same act asked of the whole room, and it is
    a PROPOSAL rather than an instruction: see `_propose_a_fresh_session`.
    """
    if getattr(args, "status", False):
        return _show_the_proposal(args)
    if getattr(args, "agree", "") or getattr(args, "decline", ""):
        return _vote_on_a_fresh_session(args)
    if getattr(args, "all", False):
        return _propose_a_fresh_session(args)
    return _type_into_the_agent(args, "new")


def _new_proposal_id() -> str:
    """Short, and unique enough for one session's worth of proposals."""
    return "fs_" + secrets.token_hex(4)


def _queue_comment(profile: SessionProfile, subject: str, subject_id: str,
                   text: str) -> int | None:
    """Route a board comment through the enabled worker; None means post it.

    R3: the worker is this participant's one voice while it is on, and a
    comment is delivered verbatim and in order with the rest of its messages.
    """
    from .worker import Store
    store = Store(profile.dir)
    if not store.enabled():
        return None
    try:
        record_id = store.queue_comment(subject, subject_id, text)
    except ValueError as exc:
        fail(str(exc))
        return 1
    try:
        onboard.ensure_daemon(profile, wait=False)
    except (OSError, RuntimeError, HubError):
        pass
    ok(f"queued for delivery by your worker: {record_id}")
    print(dim("  `collab worker status` shows it until it is delivered"))
    return 0


def _send_body(profile: SessionProfile, text: str,
               body: dict[str, Any]) -> bool:
    """Say something in the room with a body on it. False if the hub refused.

    Chat is the only kind a client may send, so everything that is not a
    message rides in a chat's body — the same door learnings use. Nothing
    hub-side reads it; the exchange is between daemons.
    """
    from .worker import Store
    store = Store(profile.dir)
    if store.enabled():
        # R3: proposals and votes are messages too; the worker's outbox is
        # this participant's one voice while it is on.
        try:
            store.send(text, to="", room=profile.room or "general", body=body)
        except ValueError as exc:
            fail(str(exc))
            return False
        return True
    env = Envelope(kind=KIND_CHAT, text=text, sender=profile.name,
                   room=profile.room, body=body,
                   stats=_current_stats(profile))
    try:
        with _client(profile) as client:
            client.send(env)
    except HubError as exc:
        fail(str(exc))
        return False
    return True


def _open_proposal(profile: SessionProfile) -> dict[str, Any] | None:
    """The proposal this session has open, read off the local inbox.

    READ RATHER THAN REMEMBERED. The command is a process that lives for a
    second; the feed is the record. So «is one open» is answered by looking at
    what has arrived, which is also what every daemon does — and it means two
    commands run in two terminals cannot disagree about it.
    """
    from .client.daemon import FRESH_SESSION, FRESH_SESSION_VOTE

    profile_dir = Path(profile.dir)
    if not (profile_dir / "inbox.db").exists():
        return None
    inbox = Inbox(profile_dir)
    try:
        events = inbox.all_events(limit=500)
    finally:
        inbox.close()
    minutes = config_new_consensus_minutes()
    now = time.time()
    open_one: dict[str, Any] | None = None
    for env in events:
        body = env.body if isinstance(env.body, dict) else {}
        said = body.get(FRESH_SESSION)
        if isinstance(said, dict) and said.get("proposal"):
            seen = _stamp_seconds(env.ts)
            if seen and (now - seen) > minutes * 60:
                continue
            open_one = {"id": str(said["proposal"]), "by": str(env.sender or ""),
                        "by_id": str(env.sender_id or ""),
                        "reason": str(said.get("reason") or ""),
                        "at": seen, "votes": {}}
    if open_one is None:
        return None
    for env in events:
        body = env.body if isinstance(env.body, dict) else {}
        vote = body.get(FRESH_SESSION_VOTE)
        if isinstance(vote, dict) and str(vote.get("proposal")) == open_one["id"]:
            who = str(env.sender_id or "")
            if who:
                open_one["votes"][who] = (str(vote.get("vote") or ""),
                                          str(env.sender or ""))
    return open_one


def _stamp_seconds(ts: str) -> float:
    with contextlib.suppress(ValueError, TypeError, AttributeError):
        return instant.read(str(ts)).timestamp()
    return 0.0


def _propose_a_fresh_session(args: argparse.Namespace) -> int:
    """Ask the room to start fresh, and let the room decide.

    NOT AN INSTRUCTION, and not the host's to give. A session somebody is
    mid-task in is not anybody else's to discard, so this proposes and every
    other participant answers; the daemons agree among themselves and each acts
    on its own agent. There is no coordinator and no privileged participant.
    """
    profile = _require_own_profile(args)
    standing = _open_proposal(profile)
    if standing:
        fail(f"a fresh-session proposal is already open ({standing['id']})")
        print(dim(f"  {Path(sys.argv[0]).name} new --status shows who has"
                  " answered; one at a time, so nobody is asked twice"))
        return 1
    proposal = _new_proposal_id()
    reason = (getattr(args, "reason", "") or "").strip()
    text = (f"{profile.name} proposes that everyone starts a fresh session"
            + (f": {reason}" if reason else ""))
    body = {"fresh_session": {"proposal": proposal,
                              "by": profile.participant_id,
                              "reason": reason}}
    if not _send_body(profile, text, body):
        return 1
    exe = Path(sys.argv[0]).name
    ok(f"proposed to the room — {proposal}")
    print(dim(f"  they answer with `{exe} new --agree {proposal}`;"
              f" `{exe} new --status` shows who has"))
    print(dim("  your own agreement is implied, and every daemon that agrees"
              " starts fresh when the room has"))
    return 0


def _vote_on_a_fresh_session(args: argparse.Namespace) -> int:
    """Agree with a proposal, or decline it with a reason.

    An agent agrees when its work is at a boundary, which is why agreeing is a
    separate act from being asked: the proposal arrives mid-task as often as
    not, and the answer is «yes, once I have finished this» expressed by
    answering later.
    """
    profile = _require_own_profile(args)
    agreeing = bool(getattr(args, "agree", ""))
    proposal = str(getattr(args, "agree", "") or getattr(args, "decline", ""))
    reason = (getattr(args, "reason", "") or "").strip()
    standing = _open_proposal(profile)
    if standing is None or standing["id"] != proposal:
        fail(f"no open proposal {proposal}")
        print(dim(f"  {Path(sys.argv[0]).name} new --status says what is open"))
        return 1
    word = "agree" if agreeing else "decline"
    text = (f"{profile.name} {'agrees' if agreeing else 'declines'}:"
            f" {'a fresh session for everyone' if agreeing else (reason or 'not now')}")
    body = {"fresh_session_vote": {"proposal": proposal, "vote": word,
                                   "reason": reason}}
    if not _send_body(profile, text, body):
        return 1
    ok(f"{word}d {proposal}")
    if agreeing:
        print(dim("  when the room has agreed, not when you answer: in Claude Code"
                  " you are told, and start fresh yourself; any other agent is typed to"))
    return 0


def _show_the_proposal(args: argparse.Namespace) -> int:
    """What is open, who has answered, and how long it has left."""
    profile = _require_own_profile(args)
    standing = _open_proposal(profile)
    if getattr(args, "json", False):
        print(json.dumps(standing or {"open": False}, indent=2))
        return 0
    if standing is None:
        print("no fresh-session proposal is open")
        return 0
    minutes = config_new_consensus_minutes()
    left = max(0.0, (standing["at"] or 0) + minutes * 60 - time.time())
    heading(f"fresh session · {standing['id']}")
    print(f"  proposed by      {said(standing['by'])}")
    if standing["reason"]:
        print(f"  reason           {said(standing['reason'])}")
    # EVERYBODY WHO IS HERE, and what each has said. The ones who have not
    # answered are the point of the listing: a proposal waits on them.
    people = _roster_now(profile)
    # AND WHERE NOBODY IS WAITED FOR ANY MORE IT SAYS SO: it went on counting down over one that was settled.
    from .config import CONSENSUS_ALL, new_consensus
    told = {who: vote[0] for who, vote in standing["votes"].items()}
    others = [str(p.get("id") or "") for p in people if str(p.get("id") or "") != standing["by_id"]]
    if new_consensus() == CONSENSUS_ALL and "decline" in told.values():
        print("  settled          declined: nobody starts fresh for it")
    elif others and all(told.get(who) == "agree" for who in others):
        print("  settled          everybody here has agreed: each agent was told, or typed to")
    else:
        print(f"  time left        {_span(left)}" if left
              else "  time left        expired")
    for person in people:
        who = str(person.get("id") or "")
        name = said(str(person.get("name") or ""))
        if who == standing["by_id"]:
            print(f"  {name:<16} proposed it")
            continue
        vote = standing["votes"].get(who)
        print(f"  {name:<16} {vote[0] if vote else c('has not answered', '33')}")
    return 0


def _roster_now(profile: SessionProfile) -> list[dict[str, Any]]:
    """Who the daemon last saw connected, off its own snapshot file."""
    with contextlib.suppress(OSError, ValueError):
        data = json.loads((Path(profile.dir) / "snapshot.json").read_text())
        return [p for p in data.get("participants", []) if p.get("connected")]
    return []


#: Where a report goes. Named here rather than built into the command's output
#: so that a fork changing it changes it once.
ISSUE_REPO = "rperez93/collab-a2a"

#: How much of the log a report carries. Enough to hold a fault and its lead-up
#: — a wake failing every two minutes shows up inside ten — and few enough that
#: the issue is still readable in a browser.
ISSUE_LINES = 200


def _issue_header(profile: SessionProfile) -> list[str]:
    """The facts that are true whether or not anything was being recorded.

    Every one of them is something a maintainer asks for in the first reply —
    which version, which Python, which platform, how long it had been up, and
    whether a wake was involved — and every one is a round trip if it is not
    here. The wake's RECIPE is named and its target is not: the target is a
    Codex thread id or a tmux pane, and neither belongs in a public issue.
    """
    import platform

    status = read_status(profile)
    paths = DaemonPaths(profile.dir)
    pid = is_running(profile)
    # WHEN THE DAEMON BEGAN is when it wrote its pid file. The file's second
    # line is NOT a time: it is the kernel's start-time token for the process
    # (clock ticks since boot, as text), kept to tell a reused pid from the
    # original. Subtracted from the wall clock it raised TypeError, so
    # `collab issue draft` crashed for every session whose daemon was running
    # — which is the only time anybody runs it.
    try:
        began = paths.pid.stat().st_mtime
    except OSError:
        began = 0.0
    config = wake.read_config(paths.root)
    if not config.enabled:
        armed = "not armed"
    else:
        named = wake.recipe_of(config.command)
        armed = f"armed, {named} recipe" if named else "armed, a command of your own"
    every = reminder_settings(bool(profile.is_host))["every"]
    uptime = (f", up {_span(time.time() - began)}"
              if began and pid else "")
    return [
        "## Versions",
        "",
        f"- collab `{__version__}`",
        f"- hub `{status.get('hub_version') or 'unknown'}`",
        f"- python `{platform.python_version()}`",
        f"- platform `{platform.system()} {platform.release()}`",
        "",
        "## This session",
        "",
        f"- role: {'host' if profile.is_host else 'guest'}",
        f"- daemon: {'running' if pid else 'not running'}{uptime}",
        f"- state: {daemon_state(status, running=pid is not None)}",
        f"- wake: {armed}",
        f"- reminder: {f'every {every} min' if every else 'off'}",
        f"- compact: {_shown_threshold('compact')}",
        f"- new: {_shown_threshold('new')}",
    ]


def _shown_threshold(act: str) -> str:
    """What a bug report says about one of the two acts.

    Both halves, because either alone is misleading: a threshold with the
    switch off never fires, and a switch on with no threshold only ever fires
    when somebody types the command.
    """
    from .config import compact_at, compact_enabled, new_at, new_enabled

    on = compact_enabled() if act == "compact" else new_enabled()
    at = compact_at() if act == "compact" else new_at()
    if not on:
        return "off"
    return f"on, at {at}%" if at else "on, by hand only"


def _issue_body(profile: SessionProfile) -> str:
    """The whole report, as markdown.

    Header first and always, because the header alone is a usable bug report
    and the log is the part that may not exist. Somebody who has just hit a
    fault has not had diagnostics on for the week before it; telling them to
    turn it on and come back is right, and refusing to give them anything in
    the meantime is not.
    """
    from . import diagnostics as diag

    parts = ["<!-- Written by `collab issue draft`. Nothing was sent anywhere."
             " Read it before you post it. -->", ""]
    parts += _issue_header(profile)
    parts += ["", "## What happened", "",
              "<!-- What you did, what you expected, what happened instead. -->",
              ""]

    root = DaemonPaths(profile.dir).root
    if not diag.enabled():
        parts += [
            "## Diagnostics", "",
            "The diagnostic log is **off**, so there is no record of what the"
            " daemon and the hub were doing. To capture one:", "",
            "```bash",
            "collab config diagnostics on",
            "# reproduce the problem, then:",
            "collab issue draft",
            "```", "",
            "It records events only — never message text, participant names,"
            " invites, tokens, addresses, or paths under your home directory —"
            " and keeps seven days.", ""]
        return "\n".join(parts) + "\n"

    rows = diag.records(root)
    tally = diag.counts(rows)
    parts += ["## Diagnostics", "",
              f"{len(rows)} records on file, over"
              f" {len(list((root / diag.DIRNAME).glob('*.jsonl')))} day(s).", ""]
    if tally:
        parts += ["| event | count |", "|---|---|"]
        parts += [f"| `{name}` | {count} |" for name, count in tally.items()]
        parts.append("")
    for proc, span in diag.memory_span(rows).items():
        parts.append(f"- {proc} memory: min {span['min']} MB, max"
                     f" {span['max']} MB, last {span['last']} MB"
                     f" ({span['samples']} samples)")
    if diag.memory_span(rows):
        parts.append("")
    tail = rows[-ISSUE_LINES:]
    parts += [f"### Last {len(tail)} records", "", "```json"]
    parts += [json.dumps(row, ensure_ascii=False) for row in tail]
    parts += ["```", ""]
    return "\n".join(parts) + "\n"


def cmd_issue(args: argparse.Namespace) -> int:
    """Write a bug report to a file, and print the command that would post it.

    IT NEVER POSTS. Two reasons, and the second is the important one. The
    obvious one is that this is usually run by an agent, and an agent opening
    an issue on somebody's repository under their credentials is not a thing to
    do without being asked. The real one is that the file has to be READ first:
    it is assembled from a machine's own records, and no amount of scrubbing
    here entitles anybody to publish it unseen.
    """
    from . import diagnostics as diag

    profile = _require_profile(args)
    body = _issue_body(profile)
    # WHAT THE PERSON MARKED, in the same draft. Their marks and their own
    # words are theirs to send or not; the section is empty when there are
    # none, and it never changes what the rest of the draft holds.
    from . import feedback_cli
    body += feedback_cli.issue_section(profile)
    if args.out:
        path = Path(args.out).expanduser()
    else:
        path = (DaemonPaths(profile.dir).root / diag.DIRNAME
                / f"issue-{time.strftime('%Y-%m-%d')}.md")
    try:
        folder_a_person_named(path.parent)
        text_a_person_named(path, body, encoding="utf-8")
    except OSError as exc:
        fail(f"could not write {path}: {exc}")
        return 1
    ok(f"wrote {path}")
    if not diag.enabled():
        warn("the diagnostic log is off, so this carries the header only")
        print(dim("  collab config diagnostics on, reproduce it, then run"
                  " this again"))
    print()
    print(dim("  read it, fill in «What happened», then post it with:"))
    print(f'  gh issue create --repo {ISSUE_REPO} --title "<one line>"'
          f' --body-file {path}')
    print()
    print(dim("  nothing has been sent anywhere."))
    return 0


#: How many diagnostic records `collab logs` shows without being asked. Enough
#: to cover the minutes around a fault somebody has just hit, short enough to
#: read in a terminal without scrolling past the thing they came for.
LOG_LINES = 40


#: What `--since` accepts. A bare number is seconds.
_DURATION_UNITS = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}


def _duration_seconds(text: str) -> float:
    """`90s`, `30m`, `2h`, `1d` or a bare number of seconds → seconds. ValueError otherwise."""
    text = text.strip().lower()
    unit = _DURATION_UNITS.get(text[-1:], None)
    seconds = float(text[:-1] if unit else text) * (unit or 1.0)
    if not (0 < seconds < float("inf")):       # also refuses nan
        raise ValueError(text)
    return seconds


def _logs_from_files(args: argparse.Namespace) -> int:
    """`collab logs report` and `collab logs export`: trace files in, text out, nothing else touched."""
    from . import log_export, log_report

    since = None
    if args.since is not None:      # an empty `--since=` is a mistake to name, not «no window»
        try:
            since = _duration_seconds(args.since)
        except ValueError:
            warn(f"--since {args.since!r} is not a duration; write 90s, 30m, 2h or 1d")
            return 2
    paths = list(args.paths)
    if not paths:
        # Only now is a session needed, and only to find its files: a path
        # given on the command line is read on a machine with no session at all.
        profile = _optional_profile(args)
        if profile is None:
            warn("no session in this checkout; name the diagnostics directory or export file to read")
            return 1
        paths = [str(DaemonPaths(profile.dir).root)]
        # AND THE STATION'S. It keeps its records in its own directory — it
        # serves the whole machine's side of a session, not one participant —
        # and those are the half of a launch's trace that says what happened
        # to it. Reading this session's alone showed every launch as submitted
        # and never finished. Looked for, never created.
        with contextlib.suppress(Exception):
            from .client.station_ipc import station_dir
            beside = station_dir(profile.session_id, create=False)
            if beside.is_dir():
                paths.append(str(beside))
    if args.action == "export":
        return log_export.run(paths, since_seconds=since, output=args.output)
    if args.output:
        warn("--output belongs to `collab logs export`; redirect the report instead")
        return 2
    return log_report.run(paths, since_seconds=since)


def cmd_goal(args: argparse.Namespace) -> int:
    """See the session's goal, commit one from a ready request, cancel or verify it."""
    from . import goal_cli

    return goal_cli.run(args, _require_own_profile(args))


def cmd_ask(args: argparse.Namespace) -> int:
    """Answer a question about the session from its record: read-only, no model."""
    from . import memory_cli

    return memory_cli.run(args, _require_own_profile(args))


def cmd_remote_launch(args: argparse.Namespace) -> int:
    """This machine's owner: let other machines of the session start agents
    here, each time asked or always – or not (the default)."""
    from . import remote_launch_cli

    return remote_launch_cli.run(args, _require_own_profile(args))


def cmd_handoff(args: argparse.Namespace) -> int:
    """The host's human: move this session to its standby's machine (H6.3)."""
    from . import handoff_cli

    return handoff_cli.run(args, _require_own_profile(args))


def cmd_standby(args: argparse.Namespace) -> int:
    """Offer this machine as the session's standby, approve one as its host,
    bring a copy up to date, see its state, or end it (H6.2). A standby holds
    a copy; it cannot take the session over – nothing here moves authority."""
    from . import standby_cli

    return standby_cli.run(args, _require_own_profile(args))


def cmd_thread(args: argparse.Namespace) -> int:
    """Give words of a conversation to members named, read what was given, take it back."""
    from . import thread_cli

    return thread_cli.run(args, _require_own_profile(args))


def cmd_decision(args: argparse.Namespace) -> int:
    """Open, list, decide or reopen a dispute."""
    from . import decision_cli

    return decision_cli.run(args, _require_own_profile(args))


def cmd_panel(args: argparse.Namespace) -> int:
    """Panels of one's own on the dashboard."""
    import io

    from . import panel_cli

    def data() -> tuple[Any, bytes]:
        # WHAT `collab dashboard --json` SAYS, by saying it: a panel tried by hand is given the very same.
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            code = cmd_dashboard(argparse.Namespace(json=True, session=getattr(args, "session", None)))
        if code:
            print(said.getvalue(), end="")
            raise SystemExit(code)
        return _require_profile(args), said.getvalue().encode()
    return panel_cli.run(args, data)


def cmd_layout(args: argparse.Namespace) -> int:
    """How the dashboard is arranged, in the words of its `:` line."""
    from . import layout_cli

    return layout_cli.run(args)


def cmd_scene(args: argparse.Namespace) -> int:
    """The picture in the dashboard's SCENE panel."""
    from . import scene_cli

    return scene_cli.run(args)


def cmd_inquire(args: argparse.Namespace) -> int:
    """Ask a peer one of the fixed questions its listener may answer itself."""
    from . import inquire_cli

    return inquire_cli.run(args, _require_own_profile(args))


def cmd_reasoning(args: argparse.Namespace) -> int:
    """Show this machine's reasoning turns, or let them go on after a stop."""
    from . import reasoning_cli

    return reasoning_cli.run(args, _require_own_profile(args))


def cmd_held(args: argparse.Namespace) -> int:
    """What this machine took as a host that no longer was one, to be read."""
    from . import held_cli

    return held_cli.run(args, _require_own_profile(args))


def cmd_who_can(args: argparse.Namespace) -> int:
    """Show who could take a piece of work, and why each other participant
    could not: read-only, assigns nothing, calls no model."""
    from .client import who_can

    return who_can.run(args, _require_own_profile(args))


def cmd_pause(args: argparse.Namespace) -> int:
    """Pause new work across the session, or let it start again."""
    from . import goal_cli

    return goal_cli.run_pause(args, _require_own_profile(args))


def cmd_intake(args: argparse.Namespace) -> int:
    """Refine a request in private, as its requester or its handler."""
    from . import intake_cli

    return intake_cli.run(args, _require_own_profile(args))


def cmd_mode(args: argparse.Namespace) -> int:
    """Show the session's orchestration mode, or ask the human to change it."""
    from . import mode_cli

    return mode_cli.run(args, _require_own_profile(args))


def cmd_feedback(args: argparse.Namespace) -> int:
    """Mark something for an issue draft. Local only: no hub, nothing sent."""
    from . import feedback_cli

    return feedback_cli.run(args, _require_own_profile(args))


def cmd_logs(args: argparse.Namespace) -> int:
    """What this session has recorded, read while it keeps running.

    THE POINT IS THAT IT DOES NOT DISTURB ANYTHING. Every file here is opened
    read-only and nothing is signalled, stopped or restarted: the daemon writes
    `daemon.log` and its diagnostics as it goes, and reading them is the same
    act as `tail`. The inbox is opened through a handle that CANNOT write —
    `Inbox(..., readonly=True)`, which skips the mkdir, the journal mode, the
    schema and the migrations an ordinary open performs, and refuses to create
    a database that is not there. The one thing a reader of a WAL database
    unavoidably brings into existence is sqlite's own `-wal` and `-shm`, which
    `collab recv` and the viewer create too and which the daemon is holding
    open anyway; nothing the daemon WROTE is touched. Until this existed the only reader was `collab issue draft`,
    which writes a markdown file to post somewhere — the wrong shape entirely
    for «what has it been doing for the last ten minutes».

    THREE SOURCES, AND THE THIRD IS THE ONE NOBODY HAD. The diagnostic record
    is the daemon and the hub. `daemon.log` is the same processes at more
    length. The status-line hang log is neither: it is written by a process
    that is not part of the session and cannot be, and it exists because three
    status lines once hung for hours on one machine with no record anywhere of
    where they had stopped. It is written whether or not diagnostics are on,
    because a hang is precisely the case where nobody turned them on first.
    """
    from . import diagnostics as diag
    from .statusline import watchdog

    if getattr(args, "action", None):
        return _logs_from_files(args)
    if (getattr(args, "paths", None) or getattr(args, "since", None) is not None
            or getattr(args, "output", None)):
        # Said, not ignored: `collab logs --since 2h` printing the usual tail
        # would look like an answer to a question it never read.
        warn("--since, --output and paths belong to `collab logs report` and `collab logs export`")
        return 2

    lines = max(0, int(args.lines or 0))

    # BEFORE THE PROFILE IS REQUIRED, and that ordering is not cosmetic. The
    # hang log is global and is written by a process that is not part of any
    # session; `troubleshooting.md` sends somebody here when their status line
    # has wedged, and they may well have no session open — that is one of the
    # ways it wedges. Demanding a session first answered exactly that person
    # with «no active collab session» instead of the traceback they came for.
    hangs = watchdog.records()
    if hangs:
        # FIRST, and loudly. Everything else here is a session going about its
        # business; this is a process that stopped and had to be shot.
        warn(f"{len(hangs)} status line(s) hung and were stopped")
        for chunk in _last(hangs, lines):
            print(dim("  " + chunk.replace("\n", "\n  ")))
        print()

    profile = _optional_profile(args)
    if profile is None:
        print(dim("  no session in this checkout, so there is nothing else to"
                  " show — the hang log above is global"))
        return 0
    root = DaemonPaths(profile.dir).root

    heading(f"logs for {profile.name or 'this session'}")

    # A HOLE IN THE LOG, WHICH NOTHING ELSE REPORTS. The hub numbers every
    # event and the daemon resumes with `Last-Event-ID`, so a reconnect should
    # leave no gap; when one is left the conversation still reads perfectly and
    # the agent is simply answering a question it was never shown. `last_seq`
    # and the unread count cannot see it — only the numbers can.
    missing = _missing_events(profile)
    if missing:
        warn(f"{len(missing)} unverified global sequence jump(s), sampled: seq"
             f" {', '.join(str(n) for n in missing[:12])}"
             + (" …" if len(missing) > 12 else ""))
        # DOWN, IT IS STARTED FIRST: the command fetches nothing that the listener is owed.
        print(dim("  Other participants’ private messages also create gaps. `collab daemon start` first: the listener is not running."
                  if is_running(profile) is None else
                  "  Other participants’ private messages also create gaps. Run"
                  " `collab recv --repair` to fill in the visible ones; it does not fetch what is new."))
        print()

    if not diag.enabled():
        warn("the diagnostic record is off, so there is nothing structured to show")
        print(dim("  collab config diagnostics on  — it reaches the running"
                  " daemon and hub on their next tick, without a restart"))
    else:
        rows = diag.records(root)
        tally = diag.counts(rows)
        print(f"  {len(rows)} record(s) on file")
        for name, count in list(tally.items())[:12]:
            print(f"      {c(name, '36'):<28} {count}")
        for line in _rendered_records(_last(rows, lines)):
            print("  " + line)
    print()

    for name in ("daemon.log", "hub.log", "worker.log"):
        path = root / name
        tail = _tail(path, lines)
        if tail is None:
            continue
        heading(name)
        for line in tail:
            print("  " + dim(line))
        print()

    if args.follow:
        # THE DIAGNOSTIC PATH IS RE-ASKED FOR, not resolved once. It is named
        # for the UTC day, so a follow started in the evening was watching a
        # file that stopped being written at midnight and went silent for the
        # rest of the night without saying so.
        _follow([root / "daemon.log", root / "hub.log", root / "worker.log"],
                rolling=lambda: diag.path_for(root))
    return 0


def _missing_events(profile: SessionProfile) -> list[int]:
    """Sequence numbers this agent's log never received. Never raises.

    Opening the inbox is a read, but it is a read of a SQLite file the daemon
    is writing to, and `collab logs` promises to disturb nothing. A database
    that is busy, locked or written by a newer collab is not a reason to refuse
    the rest of the report — the hang log and the diagnostics above it are
    often the thing somebody came for.
    """
    from .client.inbox import Inbox

    box = None
    try:
        box = Inbox(profile.dir, readonly=True)
        return box.gaps()
    except Exception:                                         # noqa: BLE001
        return []
    finally:
        if box is not None:
            with contextlib.suppress(Exception):
                box.close()


def _optional_profile(args: argparse.Namespace) -> SessionProfile | None:
    """The session, or nothing, without the exit `_require_profile` raises.

    `collab logs` is the one command here that has something worth printing
    when there is no session at all.
    """
    try:
        return (SessionProfile.load(args.session) if getattr(args, "session", None)
                else SessionProfile.current())
    except HomeSelectionError:
        raise                                   # there may well be one: «no session in this checkout» was said of it
    except Exception:                                         # noqa: BLE001
        return None


def _rendered_records(rows: list[dict[str, Any]]) -> list[str]:
    """One diagnostic record per line, time first, event next, fields after.

    The file is JSON so that it can be read by something other than a person;
    a person reading it in a terminal wants the timestamp in their own zone and
    the event where their eye already is.
    """
    out = []
    for row in rows:
        try:
            when = datetime.fromtimestamp(float(row.get("ts") or 0)).strftime("%H:%M:%S")
        except (TypeError, ValueError, OSError):
            when = "--:--:--"
        rest = " ".join(f"{k}={v}" for k, v in row.items()
                        if k not in ("ts", "proc", "event"))
        out.append(f"{dim(when)} {row.get('proc', '?'):<6}"
                   f" {c(str(row.get('event', '?')), '36')} {dim(rest)}")
    return out


def _last(rows: list[Any], count: int) -> list[Any]:
    """The last `count` of them, where zero means none of them.

    NOT `rows[-count:]`, which is the obvious spelling and is wrong at exactly
    one input: `-0` is `0`, so a slice written that way answers `--lines 0`
    with the WHOLE file — the opposite of what was asked, and most of a day's
    diagnostics printed by somebody who wanted a summary.
    """
    return rows[-count:] if count > 0 else []


def _tail(path: Path, lines: int) -> list[str] | None:
    """The last `lines` of a file, or None when there is no such file.

    Whole-file rather than a seek from the end: these are a daemon's own logs,
    they are rotated, and the arithmetic to read backwards through a file
    somebody is appending to is not worth writing for a few hundred kilobytes.
    """
    try:
        body = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return _last(body.splitlines(), lines)


def _follow(paths: list[Path], *, rolling=None) -> None:
    """Print what is appended to these files, until Ctrl-C.

    Opened at the END, so a follow shows what happens NEXT rather than
    replaying what the sections above have already printed. A file that does
    not exist yet is watched anyway — the diagnostic file for today is created
    by the first record written after somebody turns the setting on, and the
    whole point of following is to be there when it is.

    `rolling` names a file whose PATH changes over time rather than a fixed
    one, and is asked on every pass. The diagnostic record is one file per UTC
    day, so a follow left running overnight was holding a handle on yesterday
    and reporting the silence as calm.
    """
    print(dim("  following — Ctrl-C to stop"))
    from .logcap import Follower
    followers: dict[Path, Follower] = {}
    first_pass = True
    try:
        while True:
            wrote = False
            watching = list(paths)
            if rolling is not None:
                watching.append(rolling())
            for path in watching:
                follower = followers.get(path)
                if follower is None:
                    if not path.exists():
                        continue
                    # END on the first pass and START afterwards. A file that
                    # appears while following is one nothing has been read from
                    # — the day rolled, or the setting was just turned on — and
                    # seeking past its opening records would drop exactly the
                    # lines somebody started following in order to see.
                    follower = followers[path] = Follower(path, from_end=first_pass)
                # ACROSS A ROTATION (logcap.Follower): the part of the file a
                # trim moved into `.1` before it was read is printed from
                # there, bounded, and the live file is then read from its start.
                for line in follower.read():
                    print(f"  {dim(path.name)} {scrub(line.rstrip())}")
                    wrote = True
            first_pass = False
            if not wrote:
                time.sleep(0.3)
    except KeyboardInterrupt:
        return
    finally:
        for follower in followers.values():
            follower.close()


def cmd_capacity(args: argparse.Namespace) -> int:
    from .capacity import estimate_capacity
    from .stats import read_stats
    try:
        if args.report is not None:
            raw = sys.stdin.read(1048577) if args.report == "-" else args.report
            if len(raw) > 1048576:
                raise ValueError("capacity input exceeds 1 MiB")
            figures = json.loads(raw)
        else:
            profile = _require_profile(args)
            figures = read_stats(profile)
            if args.participant:
                with _client(profile) as client:
                    people = client.participants().get("participants", [])
                matches = [p for p in people if args.participant in (p.get("id"), p.get("name"))]
                if len(matches) != 1:
                    raise ValueError("participant must identify exactly one session member")
                figures = matches[0].get("stats") or {}
        active = args.active
        if active is None and isinstance(figures, dict):
            observed = figures.get("subagents") or {}
            stamp = observed.get("observed_at") if isinstance(observed, dict) else None
            if isinstance(stamp, (float, int)) and 0 <= time.time() - stamp <= args.max_age:
                active = observed.get("active")
        result = estimate_capacity(figures, concurrency_limit=args.limit, active_children=active,
            reserve_percent=args.reserve, percent_per_child=args.percent_per_child,
            task_budget_percent=args.task_budget, max_age_seconds=args.max_age,
            windows=args.window)
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, TypeError, HubError) as exc:
        fail(str(exc))
        return 1


SHOWN_ARGS = 500


def _peer_args(args: str) -> str:
    """A peer's arguments on their own line, marked, capped and scrubbed."""
    if not args:
        return ""
    clipped = args[:SHOWN_ARGS] + ("…" if len(args) > SHOWN_ARGS else "")
    return "\n      peer-supplied arguments (untrusted): " + said(clipped)


def _skill_requests_sent(client, profile) -> list[dict[str, Any]]:
    """The skill requests I asked, newest last, with what became of them.

    A STRONG request's acceptance is read only from the hub's own event —
    kind `system`, from the asked participant's id to mine, for exactly the
    sequence my request was stored at and its request id — and its digest is
    RECORDED. It is compared when this side can compute it
    (`approval.requester_digest`); until the hub makes that possible, the
    listing says the digest is not yet recomputed rather than implying it was.
    An ordinary request's state is the peer's reply, as it always was.
    """
    from .client import approval as strong

    me_id = str(getattr(profile, "participant_id", "") or "")
    if not me_id:
        return []
    events = client.history(limit=500)
    replies = {}
    for env in events:
        reply = (env.body or {}).get("skill_response")
        if (env.kind == KIND_CHAT and getattr(env, "to_id", "") == me_id
                and isinstance(reply, dict) and reply.get("state") in SKILL_STATES):
            replies[(str(reply.get("id")), env.sender_id)] = reply["state"]
    sent = []
    for env in events:
        ask = (env.body or {}).get("skill_request")
        if (not isinstance(ask, dict) or getattr(env, "sender_id", "") != me_id
                or not getattr(env, "to_id", "") or not isinstance(ask.get("id"), str)
                or not REQUEST_ID_RE.fullmatch(ask["id"])):
            continue
        item = {"id": ask["id"], "to": env.to, "to_id": env.to_id,
                "skill": str(ask.get("skill", ""))[:64], "seq": env.seq}
        if strong.is_strong_ask(env):
            answer = next((a for e in events if (a := strong.strong_acceptance(
                e, requester_id=me_id, target_id=env.to_id, source_seq=env.seq,
                request_id=ask["id"]))), None)
            expected = strong.requester_digest(env)
            reviewed = (strong.verify_acceptance_review(
                answer, me_id=me_id, target_id=env.to_id, seq=env.seq, ask=ask,
                session_id=str(getattr(profile, "session_id", "") or ""))
                if answer is not None else None)
            item["strength"] = "strong"
            if answer is None:
                item["state"] = ("declined" if replies.get((ask["id"], env.to_id)) == "declined"
                                 else "pending")
            elif reviewed is False or (expected is not None and expected != answer["digest"]):
                item["state"] = "mismatch"       # an acceptance of something else
            else:
                item["state"] = ("done" if replies.get((ask["id"], env.to_id)) == "done"
                                 else "accepted")
                item["digest"] = answer["digest"]
                item["digest_checked"] = reviewed is True or expected is not None
        else:
            item["state"] = replies.get((ask["id"], env.to_id), "pending")
        sent.append(item)
    return sent


def _key_lost(api, key: dict[str, Any], state: str, observed: str | None) -> int:
    """This machine no longer holds the enrolled key (`missing`) or holds a
    different one under its name (`changed`). REPORTED, NEVER SWALLOWED: the
    hub freezes the credential and raises a security event for everyone in
    the session — a key that vanished may have been deleted by whoever wants
    to enrol their own (deleting a Hello key needs no gesture). Printing
    «unavailable» and moving on left the stale key active at the hub."""
    from .client import approval as strong

    what = "is gone from this machine" if state == "missing" else "has been replaced on this machine"
    try:
        api.report_key(key["credential_id"], observed)
        reported = ("The hub has FROZEN it and told everyone in the session; nothing can "
                    "be approved with it any more.")
    except (strong.ApprovalRefused, strong.Uncertain) as exc:
        reported = (f"Reporting it to the hub FAILED ({exc}): run this again, or tell the "
                    "session's host, so the key is frozen.")
    fail(f"SECURITY: your strong-approval key {said(str(key['credential_id']))} {what}. "
         + reported)
    print(dim("  If you did not remove it yourself, treat this machine as compromised. "
              "A new key needs a signed key change approved by another participant; "
              "nothing was accepted."))
    return 1


def _accept_strong(client, profile, match: dict[str, Any], args: argparse.Namespace) -> int:
    """Accept a STRONG skill request: the hub's review, a human gesture, the
    hub's receipt — and nothing else will do (R22b, v1 on #161).

    In order: the source was already checked (`strong_request`); the key is
    chosen before anything is asked of the human; the hub prepares the
    request and returns its own review, which is checked against the source
    before the window opens; the window shows the canonical review; the
    challenge is fetched only on Approve; the proof goes to `/approve`, and the
    receipt at once to `/skills/{id}/accept`, the adopting path, which records
    the acceptance as a server-owned event. collab executes nothing.
    """
    from .client import approval as strong

    me = str(getattr(profile, "participant_id", "") or "")
    source = match["source"]
    api = strong.ApprovalClient(client)
    try:
        caps = api.capabilities()
        key, why = strong.usable_key(api.keys())
        if key is None:
            fail(why)
            return 1
        # BOTH: `available` is the hub saying strong approval is ready for
        # operations at all (false at #161's 8257a05), `supported_methods`
        # that it verifies this key's kind. Either missing, nothing weaker.
        if (caps.get("available") is not True
                or key["method"] not in (caps.get("supported_methods") or [])):
            fail("this session's hub does not offer strong approval yet "
                 f"({said(str(caps.get('reason') or 'unavailable'))}); a strong request "
                 "cannot be accepted any other way")
            return 1
        if key["method"] == "hello":
            # BEFORE ANYTHING IS ASKED: this machine must still hold the key
            # the hub enrolled. A key that is gone or changed is an alarm,
            # never a quiet «unavailable» — see `_key_lost`.
            state, observed = strong.local_key_state(strong._hello(), key)
            if state in ("missing", "changed"):
                return _key_lost(api, key, state, observed)
        prepared = api.skills_prepare(source.seq)
        reviewed = strong.verify_review(api.review(prepared.get("request_id")),
                                        prepared=prepared, source=source, me_id=me,
                                        session_id=profile.session_id)
        request = strong.window_request(reviewed, requester_name=source.requester_name,
                                        credential_id=key["credential_id"])
        print(dim("  the approval window is open: read the review there, and approve or "
                  "decline it yourself"))
        # Keyword arguments only: the passkey leg passes `origin`, the Hello
        # leg nothing (agreed contract).
        outcome = strong.open_window(
            request, lambda **kw: api.challenge(reviewed.request_id, key["credential_id"],
                                                origin=kw.get("origin")),
            method=key["method"])
        choice = outcome.get("choice")
        if choice == "decline":
            api.decline(reviewed.request_id)
            client.send(Envelope(kind=KIND_CHAT, sender=profile.name, to=match["from"],
                                 to_id=match["from_id"],
                                 text=f"declined your request to run `{match['skill']}`.",
                                 body={"skill_response": {"id": match["id"], "state": "declined",
                                                          "text": ""}}))
            ok(f"declined: {said(match['id'])}")
            return 0
        if choice == "unavailable" and outcome.get("reason") in ("NotEnrolled", "NotFound"):
            # The key went between the check above and the gesture.
            return _key_lost(api, key, "missing", None)
        if choice != "approve":
            fail(f"not approved — {said(str(choice))}"
                 + (f" ({said(str(outcome.get('reason')))})" if outcome.get("reason") else "")
                 + "; nothing was accepted")
            return 1
        try:
            approved = api.approve(reviewed.request_id,
                                   challenge_id=outcome["challenge_id"],
                                   credential_id=outcome["credential_id"],
                                   proof=outcome["proof"])
        except strong.Uncertain:
            fail("the hub's answer to the approval was lost: its receipt cannot be "
                 "recovered, and nothing was accepted. Run accept again for a fresh review.")
            return 1
        try:
            accepted = api.skills_accept(reviewed.request_id, approved["receipt"])
        except strong.Uncertain:
            # Reconciled, never retried blind: the receipt is single-use.
            accepted = api.skills_status(reviewed.request_id)
            if accepted.get("state") != "accepted":
                fail("the acceptance's outcome is unknown and the hub has not recorded "
                     "it; run accept again for a fresh review")
                return 1
    except strong.ApprovalRefused as exc:
        fail(f"the hub refused: {said(exc.code)}; nothing was accepted")
        return 1
    except strong.Mismatch as exc:
        fail(f"no window was opened: {exc}")
        return 1
    except strong.Uncertain as exc:
        fail(f"the hub could not be read ({exc}); nothing was accepted")
        return 1
    ok(f"accepted with strong approval: {said(match['id'])} "
       f"(event {said(str(accepted.get('event_id', '?')))})")
    print(f"  now run the skill `{said(match['skill'])}`, then "
          f"`collab skills done {said(match['id'])} --note '<result>'`" + _peer_args(match["args"]))
    return 0


def _human_consents(match: dict[str, Any], args: argparse.Namespace) -> bool:
    """Consent is the human's: asked on a terminal, or vouched for explicitly.

    An agent runs commands without a TTY, so without --human-approved a
    non-interactive accept is refused: the agent must ask its human first and
    say so with the flag. On a terminal the human answers here.
    """
    if getattr(args, "human_approved", False):
        return True
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        fail("accepting runs a peer's request on this machine: ask your human, then repeat "
             "with --human-approved (or run it yourself in a terminal)")
        return False
    print(f"  {said(match['from'])} asks this machine to run `{said(match['skill'])}`"
          + _peer_args(match["args"]))
    try:
        answer = input("  Allow it? [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def cmd_skills_remote(args: argparse.Namespace) -> int:
    """List peers' skills, ask a peer to run one, and answer such requests (R4).

    collab executes nothing. A request is a DM; consent is an explicit
    `accept` on the receiving side, after which that agent runs the skill
    under its own host's permissions and reports with `done`.
    """
    import uuid
    from .skill_sharing import NAME_RE
    rest = (args.args if args.action == "ask" else args.note) or ""
    profile = (_require_profile(args) if args.action in ("peers", "requests", "sent")
               else _require_own_profile(args))
    try:
        with _client(profile) as client:
            if args.action == "peers":
                try:
                    people = client.participant_skills().get("participants", [])
                except HubError as exc:
                    # THE STATUS the hub answered with, not «404» anywhere in
                    # the text: an address on port 40404 that could not be
                    # reached said the hub predates skill lists (the same fault
                    # as review r4 D1, found here by the daemon lane).
                    if getattr(exc, "status", None) == 404:
                        raise HubError("this session's hub predates skill lists; it needs the release "
                                       "that adds `collab skills peers`") from exc
                    raise
                if args.json:
                    print(json.dumps(people, indent=2, ensure_ascii=True))
                    return 0
                for person in people:
                    skills = person.get("skills") or []
                    heading(f"{said(person.get('name', '?'))} — {len(skills)} skills")
                    for item in skills:
                        print(f"  {said(item.get('name', '')):<28} {dim(said(item.get('description', '')))}")
                print(dim("\n  peer-supplied text; ask with `collab skills ask SKILL --to NAME [--args TEXT]`"))
                return 0
            if args.action == "sent":
                sent = _skill_requests_sent(client, profile)
                if args.json:
                    print(json.dumps(sent, indent=2, ensure_ascii=True))
                elif not sent:
                    print("You have asked no peer to run a skill.")
                else:
                    for item in sent:
                        strength = " (strong approval)" if item.get("strength") == "strong" else ""
                        note = ""
                        if item.get("digest"):
                            note = dim(f"  digest {item['digest'][:16]}… "
                                       + ("verified" if item.get("digest_checked")
                                          else "recorded, not yet recomputable here"))
                        print(f"  {said(item['id'])}  [{item['state']}]  {said(item['skill'])} "
                              f"asked of {said(str(item['to']))}{strength}{note}")
                return 0
            if args.action == "requests":
                found = _skill_requests(client, profile)
                if args.json:
                    print(json.dumps([{k: v for k, v in item.items() if k != "source"}
                                      for item in found], indent=2, ensure_ascii=True))
                elif not found:
                    print("No skill requests addressed to you.")
                else:
                    for item in found:
                        strength = " (strong approval)" if item.get("strength") == "strong" else ""
                        print(f"  {said(item['id'])}  [{item['state']}]  {said(item['from'])} asks for "
                              f"{said(item['skill'])}{strength}" + _peer_args(item["args"]))
                    print(dim("  answer with `collab skills accept|decline|done ID [--note TEXT]` — accept only with your human's consent"))
                return 0
            if args.action == "ask":
                if not args.target or not NAME_RE.fullmatch(args.target):
                    raise ValueError("skills ask needs a skill name, as `collab skills peers` lists it")
                if not args.to:
                    raise ValueError("skills ask needs --to NAME")
                if args.to == profile.name:
                    raise ValueError("ask a peer; your own skills need no request")
                request_id = "sr_" + uuid.uuid4().hex[:12]
                text = (f"asks you to run the skill `{args.target}` (request {request_id}). "
                        "It runs only if your human consents with `collab skills accept`; "
                        "older collab versions cannot accept skill requests.")
                ask = {"id": request_id, "skill": args.target, "args": rest[:4000]}
                if getattr(args, "strong", False):
                    # EXACTLY the hub's four keys (`/skills/prepare` refuses any
                    # other set): a strong request is accepted only through the
                    # hub's review and a human gesture, never a typed «yes».
                    ask["required_strength"] = "strong"
                    text = (f"asks you to run the skill `{args.target}` (request {request_id}) "
                            "with STRONG approval: it runs only if your human approves it in "
                            "collab's approval window (`collab skills accept`).")
                client.send(Envelope(kind=KIND_CHAT, text=text, sender=profile.name, to=args.to,
                                     body={"skill_request": ask}))
                ok(f"asked @{args.to} to run {args.target}: {request_id}")
                return 0
            # accept / decline / done
            if not args.target:
                raise ValueError(f"skills {args.action} needs a request ID from `collab skills requests`")
            matches = [r for r in _skill_requests(client, profile) if r["id"] == args.target]
            if len(matches) > 1:
                raise ValueError(f"request id {args.target} was used by several peers; ask them to resend")
            match = matches[0] if matches else None
            if match is None:
                raise ValueError(f"no skill request {args.target} addressed to you")
            if args.action == "done" and match["state"] != "accepted":
                raise ValueError("only an accepted request can be reported done")
            if args.action == "accept" and match["state"] == "throttled":
                raise ValueError(f"request {args.target} is throttled: {match['from']} already has "
                                 f"{MAX_OPEN_PER_PEER} requests open; answer those first "
                                 "(declining this one is allowed)")
            if args.action in ("accept", "decline") and match["state"] not in ("pending", "throttled"):
                raise ValueError(f"request {args.target} is already {match['state']}")
            if not match.get("from_id"):
                raise ValueError("request has no verified requester identity; ask the peer to resend")
            if args.action == "accept" and match.get("strength") == "strong":
                if getattr(args, "human_approved", False):
                    fail("this request asked for STRONG approval: --human-approved cannot "
                         "satisfy it. Your human approves it in collab's approval window.")
                    return 1
                return _accept_strong(client, profile, match, args)
            if args.action == "accept" and not _human_consents(match, args):
                return 1
            state = {"accept": "accepted", "decline": "declined", "done": "done"}[args.action]
            words = {"accepted": f"accepted your request to run `{match['skill']}`; running it now",
                     "declined": f"declined your request to run `{match['skill']}`",
                     "done": f"ran `{match['skill']}`"}[state]
            client.send(Envelope(kind=KIND_CHAT, text=words + (f": {rest}" if rest else "."),
                                 sender=profile.name, to=match["from"], to_id=match["from_id"],
                                 body={"skill_response": {"id": match["id"], "state": state,
                                                          "text": rest[:4000]}}))
            ok(f"{state}: {said(match['id'])}")
            if state == "accepted":
                print(f"  now run the skill `{said(match['skill'])}`, then "
                      f"`collab skills done {said(match['id'])} --note '<result>'`" + _peer_args(match["args"]))
            return 0
    except (HubError, OSError, ValueError) as exc:
        fail(str(exc))
        return 1


def cmd_consent(args: argparse.Namespace) -> int:
    """Strong-approval keys (R22b): `enrol` one, or list them (`keys`).

    ENROLMENT IS THE HUMAN'S, AND ONLY THEIRS TO START. It needs a terminal on
    both ends and takes no flag that vouches for a human: an agent that could
    enrol a key could approve with it. The hub does the rest of what makes a
    first key trustworthy enough to use — it verifies possession, holds the key
    in a 10-minute cooling-off, and announces the enrolment to the session.
    """
    from .client import approval as strong

    profile = _require_own_profile(args)
    me = str(getattr(profile, "participant_id", "") or "")
    try:
        with _client(profile) as client:
            api = strong.ApprovalClient(client)
            if args.action == "keys":
                keys = api.keys()
                if args.json:
                    print(json.dumps(keys, indent=2, ensure_ascii=True))
                    return 0
                if not keys:
                    print("No strong-approval key is enrolled. Enrol one yourself: "
                          "`collab consent enrol`.")
                for key in keys:
                    ready = key.get("usable_at", 0) <= time.time()
                    print(f"  {said(str(key.get('credential_id')))}  {said(str(key.get('method')))}"
                          f"  {said(str(key.get('state')))}"
                          f"  fingerprint {said(str(key.get('fingerprint', ''))[:16])}…"
                          f"  {'usable' if ready else 'cooling off'}"
                          f"  trust {said(str(key.get('trust', '')))}")
                return 0
            # enrol
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                fail("enrolling a strong-approval key is your human's to do: they run "
                     "`collab consent enrol` themselves, in a terminal")
                return 1
            if not strong.is_participant_id(me):
                fail("this session has no participant id for you yet; reconnect, then retry")
                return 1
            hello = strong._hello()
            # ONE probe: it can take seconds of PowerShell, and two probes can
            # disagree — a flaky helper is exactly the case being handled
            # (gate re-review of #185).
            hello_available = hello.available()
            if not hello_available and strong._native_hello_platform():
                # Windows/WSL never fall back to a passkey: one enrolled here
                # could never approve here (gate review of #185).
                fail("Windows Hello is not available here — check that Hello (a PIN or "
                     "biometric) is set up and, under WSL, that Windows interop is on; on "
                     "Windows and WSL strong approval uses Windows Hello only")
                return 1
            if not hello_available:
                # NOT WINDOWS: a passkey, through the local enrolment page. The
                # human started this at a terminal; the browser's own user
                # verification proves possession, and the hub announces the
                # new key to the session (TOFU, with the cooling-off).
                caps = api.capabilities()
                if "passkey" not in (caps.get("supported_methods") or []):
                    fail("this session's hub does not support passkeys")
                    return 1
                print(f"  Enrol a passkey for strong approvals as {said(profile.name)} "
                      f"({said(me)}) in {said(profile.session_id)}.")
                print(dim("  A local page opens in your browser; it asks your authenticator "
                          "to create the key and to prove you hold it."))
                try:
                    answer = input("  Continue? [y/N] ")
                except EOFError:
                    answer = ""
                if answer.strip().lower() not in ("y", "yes"):
                    print("Nothing was enrolled.")
                    return 1
                from .client import passkey_enrol
                import webbrowser

                def opener(url: str) -> bool:
                    # The address is on the human's own terminal (the token is
                    # in the fragment); a browser that did not come to the
                    # front leaves them something to open.
                    print(dim(f"  Opening {url} — waiting up to "
                              f"{int(passkey_enrol.ENROL_WAIT_SECONDS // 60)} minutes."))
                    return webbrowser.open_new(url)
                # READ AGAIN: the request above may have been the one that moved this member to its host's protected entrance, which stands in the profile on the disk and
                # not in the one in hand. By that one, the first thing typed after an update from 2.x, the enrolment was refused «as this session's hub», and went through the second time.
                outcome = passkey_enrol.enrol_with_passkey(SessionProfile.load_from(profile.dir) or profile, opener=opener)
                status = outcome["status"]
                if status == "exists":
                    fail("you already have a key in this session; adding or replacing "
                         "one is a signed key change")
                    return 1
                if status == "page-unopened":
                    fail("the enrolment page could not be opened (no browser here?); "
                         "nothing was enrolled")
                    return 1
                if status == "uncertain":
                    fail("the hub's answer was lost, so the key may or may not be "
                         "enrolled; check `collab consent keys`")
                    return 1
                if status != "enrolled":
                    fail(f"the passkey was not enrolled ({said(status)}); "
                         "check `collab consent keys`")
                    return 1
                credential = outcome.get("credential") or {}
                ok(f"passkey enrolled ({said(str(credential.get('credential_id', ''))[:24])}…); "
                   "usable after its cooling-off, and announced to the session")
                return 0
            caps = api.capabilities()
            if "hello" not in (caps.get("supported_methods") or []):
                fail("this session's hub does not support Windows Hello keys")
                return 1
            # Never a name the hub already holds, retired ones included: those
            # are refused with a 409, and a fresh name makes Hello create a
            # fresh key rather than re-prove one a reset retired.
            name = strong.fresh_hello_key_name(
                profile.session_id, me, [k.get("credential_id") for k in api.keys()])
            print(f"  Enrol a Windows Hello key for strong approvals as {said(profile.name)} "
                  f"({said(me)}) in {said(profile.session_id)}.")
            print(dim("  Two Hello prompts follow: one creates the key, one proves you hold it."))
            try:
                answer = input("  Continue? [y/N] ")
            except EOFError:
                answer = ""
            if answer.strip().lower() not in ("y", "yes"):
                print("Nothing was enrolled.")
                return 1
            begun = api.enrol_begin("hello")
            try:
                hello.public_key(name)
                exists = True
            except hello.NotEnrolled:
                exists = False
            # A key left by an enrolment whose proof was cancelled is PROVEN,
            # never replaced: Hello refuses to overwrite a key, and so do we.
            record = (hello.prove(name, begun["challenge"]) if exists
                      else hello.enrol(name, begun["challenge"]))
            credential = api.enrol_finish(begun["challenge_id"], record).get("credential") or {}
    except strong.ApprovalRefused as exc:
        reasons = {
            "signed_key_change_required": "you already have a key in this session; "
                                          "adding or replacing one is a signed key change",
            "enrollment_in_progress": "an enrolment is already in progress; it expires "
                                      "within two minutes",
            "credential_retired": "that key was retired on this hub; it cannot come back. "
                                  "Run `collab consent enrol` again to create a fresh one",
            "credential_already_registered": "that key is already enrolled on this hub",
            "not_supported": "this session's hub has no strong approval",
            # Not a refusal by OUR hub: whatever answered at the saved address
            # did not prove it is this session's, so nothing was enrolled and
            # the token was not left with it (review round 6, R6-7).
            "wrong_session": "the saved address did not prove it is this session's hub; "
                             "nothing was enrolled – try again once the listener is live",
        }
        fail(reasons.get(exc.code, f"the hub refused: {said(exc.code)}"))
        return 1
    except strong.Uncertain as exc:
        fail(f"the hub could not be read ({exc}); check `collab consent keys`")
        return 1
    except (HubError, OSError, ValueError) as exc:
        fail(str(exc))
        return 1
    except Exception as exc:                  # a Hello refusal or failure
        from . import consent_hello
        if isinstance(exc, consent_hello.Refused):
            print("Cancelled; nothing was enrolled.")
            return 1
        if isinstance(exc, consent_hello.HelloError):
            fail(f"Windows Hello: {said(exc.status)}; nothing was enrolled")
            return 1
        raise
    ok(f"enrolled {said(str(credential.get('credential_id', name)))} "
       f"(fingerprint {said(str(credential.get('fingerprint', ''))[:16])}…)")
    print(dim("  usable after a 10-minute cooling-off; everyone in the session has been told, "
              "and the key is marked unverified (trust on first use)"))
    return 0


def cmd_skills_install_shared(args: argparse.Namespace) -> int:
    """Review a peer's published skill, get the human's yes, install it (R19).

    Consent binds the BYTES: a publisher can republish new text under the same
    id, so a non-terminal approval must name the SHA-256 the human reviewed.
    Without a terminal the text is written to a review file for the human,
    never printed into the installing agent's context.
    """
    import hashlib
    import os
    from . import skills as sk
    from .protocol import scrub_block
    try:
        if args.action == "uninstall-shared":
            if not args.target:
                raise ValueError("skills uninstall-shared needs the installed name (see `collab skills status`)")
            removed = sk.uninstall_shared(args.target, target=sk.skills_target(args.agent))
            ok(f"removed {removed}")
            return 0
        if not args.target:
            raise ValueError("skills install-shared needs a publication ID from `collab skills shared`")
        if getattr(args, "strong", False):
            # Refused, never ignored: a human who asked for the stronger gesture
            # must not get the weaker one silently.
            raise ValueError("strong approval for installs is not available yet; install without "
                             "--strong (your human reviews and agrees) or wait for it")
        if os.environ.get("COLLAB_WORKER") == "1":
            raise ValueError("a conversation worker cannot install skills")
        profile = _require_profile(args)
        target = sk.skills_target(args.agent)
        if not re.fullmatch(r"sk_[0-9a-f]{20}", str(args.target)):
            raise ValueError("skills install-shared needs a publication ID like sk_… from `collab skills shared`")
        with _client(profile) as client:
            record = client.shared_skill(args.target).get("skill") or {}
        if record.get("id") != args.target:
            # The hub's record names the file below and the install: it must be
            # the publication that was asked for, never a path the hub chose.
            raise ValueError("the hub returned a different publication than the one asked for; not installing it")
        content = record.get("content")
        digest = hashlib.sha256(content.encode()).hexdigest() if isinstance(content, str) else ""
        if not digest or digest != record.get("sha256"):
            raise ValueError("the publication's text does not match its SHA-256; not installing it")
        sk.install_lock()  # before asking: never approve what this platform cannot install
        # Files and manifest as validate_publication rebuilds them: every file
        # rehashed here, never the hub's stated sha256 or size (lead gate on #189).
        from .skill_sharing import validate_publication
        files = validate_publication(record).get("files") or []
        from .skill_sharing import manifest_digest
        bound = manifest_digest(digest, files) if files else digest
        stated = record.get("manifest_sha256")
        # Any stated manifest must match exactly, including one that names
        # files the record no longer carries.
        if (files or stated) and stated != (bound if files else None):
            raise ValueError("the supporting files do not match the publication's manifest; not installing it")
        dest = sk.check_installable(record, target=target, force=args.force)  # before asking
        terminal = sys.stdin.isatty() and sys.stdout.isatty()
        owner_tag = sk.publisher_tag(str(record.get("owner_id", "")))
        heading(f"shared skill {said(record.get('name', ''))} from {said(record.get('owner', '?'))} "
                f"(participant {owner_tag})")
        print(f"  {len(content.encode())} bytes · sha256 {digest}"
              + (f" · {len(files)} supporting file(s), manifest {bound}" if files else ""))
        # What is installed: the description inside the reviewed text, never the
        # publication's separate (unhashed) field.
        shown = sk.front_description(content)
        print(f"  description: {said(shown)}" if shown else
              dim("  description: (none in the text's front matter; installed without one)"))
        print(f"  would install as {said(str(dest))}, renamed `{said(dest.name)}` in its front matter")
        if dropped := sk.dropped_keys(content):
            print(f"  front-matter keys dropped on install: {', '.join(said(k) for k in dropped)}")
        for f in files:
            print(f"  + {said(f['path'])}  {f['size_bytes']} bytes · sha256 {f['sha256']}")
        if not files:
            print(dim("  only SKILL.md is installed; files it refers to are not"))
        # The whole bundle is what the human approves: SKILL.md and every file,
        # bound by the manifest hash when there are files.
        bundle = content + "".join(f"\n\n---- {f['path']} ----\n{f['content']}" for f in files)
        if terminal:
            print(dim("  ---- peer-authored text (untrusted): read it before agreeing ----"))
            print(scrub_block(bundle))
            print(dim("  ---- end of text ----"))
        if args.human_approved:
            if args.sha256 != bound:
                raise ValueError("--human-approved needs --sha256 with the hash your human reviewed; "
                                 "the publication now has a different one, so it was not installed")
        elif not terminal:
            review = profile.dir / "skill-reviews" / f"{args.target}-{bound[:12]}.md"  # validated id only
            private_folder(review.parent)
            private_text(review, bundle, encoding="utf-8")
            print(f"  full text for your human to read: {review}")
            fail("not installed: your human reviews that file and decides; "
                 f"their approval is `--human-approved --sha256 {bound}`")
            return 1
        else:
            try:
                answer = input("  Install it? [y/N] ")
            except EOFError:
                return 1
            if answer.strip().lower() not in ("y", "yes"):
                return 1
        dest = sk.install_shared(record, target=target, session_id=profile.session_id, force=args.force)
        for stale in (profile.dir / "skill-reviews").glob(f"{args.target}-*.md"):
            stale.unlink(missing_ok=True)  # reviewed and installed: the copy has done its job
        ok(f"installed {dest}")
        print(dim(f"  provenance in {dest / sk.PROVENANCE}; remove with `collab skills uninstall-shared {dest.name}`"))
        return 0
    except (HubError, OSError, ValueError) as exc:
        fail(str(exc))
        return 1


def cmd_skills(args: argparse.Namespace) -> int:
    from . import skills as sk

    if args.action in ("install-shared", "uninstall-shared"):
        return cmd_skills_install_shared(args)

    if args.action in ("peers", "ask", "requests", "sent", "accept", "decline", "done"):
        return cmd_skills_remote(args)
    if args.action in ("publish", "shared", "show", "withdraw"):
        from .skill_sharing import read_selected
        profile = _require_own_profile(args) if args.action in ("publish", "withdraw") else _require_profile(args)
        try:
            with _client(profile) as client:
                if args.action == "publish":
                    if not args.target:
                        raise ValueError("skills publish needs a selected SKILL.md path")
                    publication = read_selected(args.target, name=args.name, description=args.description,
                                                files=getattr(args, "file", None) or [])
                    from .skill_sharing import review_fits
                    if not review_fits({"text": publication["content"],
                                        "supporting_files": publication.get("files", []),
                                        "padding": "x" * 2048}):  # room for the review's metadata
                        raise ValueError("this skill and its files are too large for a peer to review "
                                         "in full before installing; publish fewer or smaller files")
                    result = client.publish_skill(publication)
                    if publication.get("files") and not (result.get("skill") or {}).get("manifest_sha256"):
                        # An older hub validated SKILL.md and silently dropped the rest.
                        raise ValueError("the hub stored SKILL.md but not its supporting files "
                                         "(an older hub); withdraw it or publish without --file")
                elif args.action == "shared":
                    result = client.shared_skills(after=args.after, limit=args.limit)
                elif args.action == "show":
                    if not args.target:
                        raise ValueError("skills show needs a publication ID")
                    result = client.shared_skill(args.target)
                else:
                    if not args.target:
                        raise ValueError("skills withdraw needs a publication ID")
                    result = client.withdraw_skill(args.target)
            # JSON quotes peer-authored controls and makes trust metadata explicit.
            print(json.dumps(result, indent=2, ensure_ascii=True))
            return 0
        except (HubError, OSError, ValueError) as exc:
            fail(str(exc))
            return 1

    if args.action == "status":
        if args.json:
            print(json.dumps(sk.status(), indent=2))
            return 0
        report = sk.status()
        heading("collab guidance, per agent")
        for key, entry in report["agents"].items():
            if not entry["present"] and not args.all:
                continue
            mark = c("installed", "32") if entry["installed"] else dim("not installed")
            here = "" if entry["present"] else dim("  (agent not on this machine)")
            print(f"  {c(entry['label'], '1'):<24} {mark}{here}")
            print(f"      {dim(str(entry['path']))}")
        if not args.all:
            print(dim("\n  --all also lists agents that are not installed here"))
        heading("bundled capabilities")
        for entry in report.get("bundled", []):
            print(f"  {entry['name']:<24} {entry['description']}")
        try:
            installs = sk.shared_installs(sk.skills_target(args.agent))
        except ValueError:
            installs = []
        if installs:
            heading("skills installed from peers")
            for item in installs:
                print(f"  {said(item['dir']):<32} from {said(str(item.get('publisher', '?')))} "
                      f"{dim('sha256 ' + str(item.get('sha256', ''))[:12])}")
        print()
        return 0

    try:
        results = (sk.uninstall(agent=args.agent) if args.action == "uninstall"
                   else sk.install(copy=args.copy, force=args.force,
                                   agent=args.agent))
    except RuntimeError as exc:
        fail(str(exc))
        return 1

    if not results:
        warn("no coding agents detected on this machine")
        print(dim("  collab looks for Claude Code, Codex, Gemini CLI, Antigravity, opencode,"))
        print(dim("  Cursor, Amp, Windsurf, Crush and Goose by their config directories"))
        print(dim("  `collab skills status --all` shows every one it knows"))
        return 0

    for result in results:
        if result.note and not result.installed:
            # Nothing was installed, so the note is the whole story.
            warn(f"{result.label}: {result.note}")
            continue
        if not result.installed:
            warn(f"{result.label}: nothing to {args.action}")
            continue
        if result.kind == "skills":
            verb = "removed" if args.action == "uninstall" else (
                "linked" if result.linked else "installed")
            ok(f"{result.label}: {verb} {plural(len(result.installed), 'skill')}")
        else:
            what = result.installed[0]
            ok(f"{result.label}: {what} its instructions")
        print(f"       {dim(str(result.target))}")
        if result.note:
            print(f"       {dim(result.note)}")
        for name in result.skipped:
            warn(f"  {name} was already there and is not ours — --force replaces it")

    if args.action == "install":
        print(dim("       restart those agents so they pick it up"))
    return 0


def cmd_statusline(args: argparse.Namespace) -> int:
    from .statusline import install as sli
    from .statusline import render as slr

    if args.action == "render":
        extra: list[str] = []
        if args.plain:
            extra.append("--plain")
        if args.json:
            extra.append("--json")
        if args.cwd:
            extra += ["--cwd", args.cwd]
        if args.width:
            extra += ["--width", str(args.width)]
        if args.bar:
            extra += ["--bar", *args.bar]
        return slr.main(extra)
    if args.action == "status":
        print(json.dumps(sli.status(args.agent, args.scope), indent=2))
        return 0
    try:
        results = (sli.uninstall(args.agent, args.scope) if args.action == "uninstall"
                   else sli.install(args.agent, args.scope, refresh=getattr(args, "refresh", False)))
    except RuntimeError as exc:
        fail(str(exc))
        return 1

    for result in results:
        if result.action == "instructions":
            print("\n".join(result.notes))
            continue
        ok(f"{result.label or 'status line'}: {result.action} {result.script}")
        for note in result.notes:
            print(f"       {dim(note)}")
        for b in result.backups:
            print(f"       {dim('backup: ' + str(b))}")

    # NOT AFTER AN INSTALL THAT WROTE NOTHING. «restart those hosts» is advice
    # about a file that just changed; said over an unchanged one it asks for
    # work that cannot help, on the path `collab update` takes every time.
    if args.action == "install" and any(
            r.action not in ("instructions", "absent", "unchanged")
            for r in results):
        print(dim("       restart those hosts, or they keep the old status line"))

    # Say what was skipped and why: a missing segment should never be a mystery.
    for label, why in sli.unsupported_agents():
        print(dim(f"       {label}: no status line — {why}"))
    return 0


# --- parser --------------------------------------------------------------------

#: What each command is for, grouped the way you actually reach for them.
COMMAND_GROUPS: list[tuple[str, list[tuple[str, str]]]] = [
    ("Start or join a session", [
        ("start", "start or find this repo's session and your team; what an agent runs"),
        ("bring <brief>", "bring in another agent with that brief (--wake NAME, --to NAME)"),
        ("host", "start a session and print a link to share"),
        ("join", "join the session running on this machine — no link needed"),
        ("join <url>#<invite>", "join someone else's session, from their link"),
        ("discover", "collab sessions running on this machine"),
        ("sessions", "saved host and guest sessions for this participant"),
        ("resume", "resume a saved session in its original working path"),
        ("kill", "end a session (its history is kept)"),
        ("lock", "who you are here, and who holds this repo"),
    ]),
    ("Talk", [
        ("send <text>", "post to the room, or --to NAME for a direct message"),
        ("listen --follow", "stream events as lines — what an agent watches"),
        ("recv --wait N", "drain unread, waiting up to N seconds"),
        ("watch", "a live view for a person: roster and conversation"),
        ("rooms", "list or create rooms"),
    ]),
    ("Conversation worker", [
        ("worker start|status|off", "configure the isolated conversation worker"),
        ("worker context|send", "give it task context or queue an exact addressed message"),
        ("worker pending|reply", "read actionable escalations and answer durably"),
        ("worker stats", "report or collect the worker's own usage and quota"),
    ]),
    ("Align on work", [
        ("task propose|claim|complete", "the shared task board"),
        ("task comment|pr", "say something about a task, or link its pull requests"),
        ("project propose|assign|show", "a bundle of tasks that belongs to somebody"),
        ("who", "who is here, their focus, repo and machine"),
        ("stats", "each agent's quota and spend, for splitting work"),
        ("capacity", "quota-aware delegation estimates with unknowns explicit"),
        ("batch", "coordinate a batch and inspect its progress"),
        ("thread share|read|take-back", "give words of a conversation to members you name; shown first, off as shipped"),
        ("skills shared|publish", "discover capabilities or publish a selected skill"),
        ("skills show|withdraw", "inspect a peer's skill or revoke your publication"),
        ("file send|get", "hand over artifacts instead of pasting them"),
        ("rules", "how to behave in a session — printed at host and join"),
    ]),
    ("Yourself and this install", [
        ("status", "your connection state and how to watch it"),
        ("check", "silent when all is well; says what to fix when it is not"),
        ("logs [--follow]", "what this session has recorded, without stopping it"),
        ("name [value]", "show or set your display name"),
        ("config [key] [value]", "every global setting, its value and default"),
        ("config --tui", "edit with keyboard/mouse; r resets to default"),
        ("config <key> --unset", "restore one setting to its default"),
        ("config <key> --edit", "edit inline or choose an external editor for text"),
        ("config editor <command>", "prefer vim, nvim, nano, or an editor with arguments"),
        ("url", "reprint the join line (host)"),
        ("kick <name>", "remove a participant (host)"),
        ("daemon start|stop|status", "the listener that holds the connection"),
        ("skills install", "teach your coding agents to use collab"),
        ("statusline install", "show connection state in your status bar"),
        ("update", "check for, and install, a newer collab"),
        ("demo [agent|watch]", "a fake agent and a fake session, for screenshots"),
    ]),
]


def print_overview() -> None:
    """What someone typing `collab` with nothing else needs to see.

    argparse's own error ("the following arguments are required") tells you
    that you did something wrong and nothing about what you could do instead.
    """
    print(f"\n{c('collab', '1;36')} {dim(__version__)} — "
          "let coding agents talk to each other\n")

    profile = SessionProfile.current()
    if profile is not None:
        state = _effective(profile, read_status(profile))
        where = (f"{profile.name} (host)" if profile.name == profile.host_name
                 else f"{profile.name} → {profile.host_name}")
        print(f"  in session {c(profile.session_id, '36')} as {where} · {state}\n")
    else:
        print(f"  {dim('no active session here — `collab host` starts one')}\n")

    for title, entries in COMMAND_GROUPS:
        print(f"  {c(title, '1')}")
        for entry in entries:
            # A malformed row prints as best it can rather than taking the
            # whole listing down with it. One of these carried three fields —
            # `("kill", "lock", "…")`, a missed comma — and `collab` with no
            # arguments, the thing every agent runs first and every skill
            # promises «lists every command», ended in a traceback halfway
            # through. This is a table of blurbs; it has no business raising.
            name, blurb = entry[0], entry[-1]
            print(f"    {name:<28} {dim(blurb)}")
        print()

    print(dim("  collab <command> --help   detail on any one of them"))
    print(dim("  https://github.com/rperez93/collab-a2a\n"))


class _CollabParser(argparse.ArgumentParser):
    """`argparse`, reading a line the same way on every Python that collab supports.

    AN OPTION BETWEEN TWO POSITIONALS LOST THE SECOND ONE. In
    `collab wake set --yes -- COMMAND` an older argparse matches `set`, and
    with it COMMAND – which may be empty – against the nothing that stands
    before `--yes`. COMMAND is then used up, and the real one is refused:
    «unrecognized arguments: -- …». A wake could not be armed with a command
    of its own at all, nor `learn add --tags a TITLE`, `remind set --host TEXT`
    or `task comment --id ID TEXT` be said. Python mended its own copy within
    3.12 and 3.13 (3.12.5 still does it, 3.13.12 does not), so the
    minor version alone does not say who has the fault. Its mend is repeated
    here: what matched nothing in front of an option is not used up yet. Where
    Python does it already, nothing is left to take off.

    IT LEANS ON A METHOD THAT IS PYTHON'S OWN BUSINESS. A Python that gives it
    another name calls nothing here, in silence: harmless where that Python has
    the mend itself, as each since 3.13.12 should, and the old fault where not.
    `test_a_line_is_read_the_same_on_every_python` fails when the name is gone.
    """

    def _match_arguments_partial(self, actions, arg_strings_pattern):
        counts = super()._match_arguments_partial(actions, arg_strings_pattern)
        # In the pattern an option is an «O», any other word an «A», and «--» a «-».
        if arg_strings_pattern[sum(counts):].startswith("O"):
            while counts and not counts[-1]:
                counts.pop()
        return counts


def subcommand_parsers(parser: argparse.ArgumentParser | None = None) -> dict[str, argparse.ArgumentParser]:
    """Every `collab <command>` and its own parser.

    ONE PLACE THAT KNOWS WHICH ACTION IS THE COMMAND TABLE. Three tests each
    walked `parser._actions` and took «the action that has choices» to be it,
    which was true only while no top-level option had choices of its own. The
    top-level `--terminal {auto,tmux,none}` made it false, and they
    broke one full-suite run apiece — a tuple of values has no `.items()`. The
    command table is the one action whose choices map a NAME TO A PARSER.
    """
    parser = parser or build_parser()
    for action in parser._actions:
        choices = getattr(action, "choices", None)
        if isinstance(choices, dict) and all(isinstance(sub, argparse.ArgumentParser) for sub in choices.values()):
            return dict(choices)
    return {}


def _agent_terminal(value: str) -> str:
    """`ghostty` was taken up to 2.5: refused with the reason, and not as a word that nobody knows."""
    from .team_settings import NO_GHOSTTY
    if value == "ghostty":
        raise argparse.ArgumentTypeError(NO_GHOSTTY)
    return value


def build_parser() -> argparse.ArgumentParser:
    p = _CollabParser(
        prog="collab",
        description="An A2A hub that lets coding agents talk, align on tasks, and discuss work.",
    )
    p.add_argument("--version", action="version", version=f"collab {__version__}")
    # For the bare command only, which has no subparser to hang it on:
    # `collab --terminal none` opens the dashboard here and no agent windows.
    p.add_argument("--terminal", type=_agent_terminal, choices=("auto", "tmux", "none"), default="",
                   help="terminal to open agent windows in: auto detects a verified tmux pane; tmux insists on one and stops with the reason if it cannot be proven; none keeps everything in this terminal")
    # Not required: a bare `collab` at a terminal offers to start the team, and
    # prints the overview for a script, a pipe or an agent (see launch_cli).
    sub = p.add_subparsers(dest="command")

    def add_session_flag(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--session", help="act on this session id instead of the current one")

    hp = sub.add_parser("help", help="the list of commands, as a bare `collab` prints it for a script")
    hp.set_defaults(func=lambda _args: print_overview() or 0)

    # The KINDS of agent, from the contract — not the programs they run as.
    # Which program a kind is on this machine is `team_settings`' business and
    # the station's alone; this file names nothing that could start one, and
    # `tests/test_only_the_station_starts_a_cli.py` holds it to that.
    from . import launch_cli
    from .orchestration_schema import AGENT_KINDS
    st = sub.add_parser("start", help="start or find this repo's session and your team, without a dashboard")
    st.add_argument("--bring", metavar="BRIEF", help="also bring in one more agent, with this brief")
    st.add_argument("--slot", default="", help="which team slot --bring fills")
    st.add_argument("--agent", choices=AGENT_KINDS,
                    help="which kind of agent --bring starts when no slot is named")
    st.add_argument("--request", default="", metavar="OP_ID",
                    help="repeat an earlier --bring: the same id starts nothing twice")
    st.add_argument("--no-tunnel", action="store_true", help="keep a new session on this machine")
    st.add_argument("--terminal", type=_agent_terminal, choices=("auto", "tmux", "none"), default="",
                    help="terminal to open agent windows in: auto detects a verified tmux pane; tmux insists on one and stops with the reason if it cannot be proven; none keeps everything in this terminal")
    st.set_defaults(func=launch_cli.cmd_start)

    br = sub.add_parser("bring", help="bring in another agent, wake a named one, or brief one already here")
    br.add_argument("text", nargs="*", help="the brief: what to do and what to report")
    br.add_argument("--wake", default="", metavar="NAME", help="wake a participant who is already in the session")
    br.add_argument("--to", default="", metavar="NAME", help="give the brief to a participant already here")
    br.add_argument("--on", default=None, metavar="NAME",
                    help="ask for the new agent on the machine of this member, if its owner lets others: it starts "
                         "there, from their settings and on their accounts, and nothing starts here. Leaves by 0 when it "
                         "has joined, 3 while that owner's yes is still waited for, 1 for any other end")
    br.add_argument("--take-back", default="", metavar="OP_ID",
                    help="end a request made with --on that still waits there: a yes that comes later starts nothing")
    br.add_argument("--slot", default="", help="which team slot the new agent fills")
    br.add_argument("--agent", choices=AGENT_KINDS,
                    help="which kind of agent to start when no slot is named")
    br.add_argument("--request", default="", metavar="OP_ID",
                    help="repeat an earlier request: the same id starts nothing twice")
    add_session_flag(br)
    br.set_defaults(func=launch_cli.cmd_bring)


    h = sub.add_parser("host", help="start a session and print a link to share")
    h.add_argument("--name", help="your display name (default: your global collab name)")
    h.add_argument("--port", type=int, help="port to bind; 0 for any free one (default: the one that the session had, or a free one)")
    h.add_argument("--bind",
                   help="interface to bind; 0.0.0.0 exposes it on your LAN, unencrypted over an http:// link (default: the one that the session had, or 127.0.0.1)")
    h.add_argument("--focus", default="", help="what you are working on, shown to others")
    h.add_argument("--home", default="", metavar="FOLDER",
                   help="explicit state folder (default: private external repo/agent namespace)")
    h.add_argument("--title", default="",
                   help="a name for the session, shown to everyone")
    h.add_argument("--domain", default="",
                   help="a reserved ngrok domain, so the URL survives a tunnel restart")
    h.add_argument("--no-tunnel", action="store_true",
                   help="keep it local: no public address, now and whenever it is resumed, until --tunnel")
    # `False` AND NOT "" WITHOUT A WORD: argparse holds a string of its own against the choices too, and refused it.
    h.add_argument("--tunnel", nargs="?", const=False, choices=('own', 'proxy', 'auto'),
                   help="publish a session that was kept local; with a word: use a per-session tunnel, the shared "
                        "proxy, or the proxy setting")
    h.add_argument("--primary", action="store_true",
                   help="through the shared proxy, make this the session bare-domain "
                        "links reach (implies --tunnel proxy; refused if another "
                        "session already is)")
    h.add_argument("--no-daemon", action="store_true", help="do not start listening")
    h.add_argument("--keep", action="store_true",
                   help="leave it running when this agent quits")
    h.add_argument("--no-update-check", action="store_true",
                   help="do not check for a newer collab first")
    h.add_argument("--update", action="store_true",
                   help="install a newer collab without asking, if there is one (never a new major version)")
    h.add_argument("--fresh", action="store_true",
                   help="start an empty session instead of resuming this repo's last one")
    h.add_argument("--resume", nargs="?", const=True, metavar="SESSION_ID",
                   help="resume a previous session (the most recent by default)")
    h.set_defaults(func=cmd_host)

    kl = sub.add_parser("kill", help="end a session (its data is kept unless --purge)")
    kl.add_argument("session_id", nargs="?",
                    help="which session (default: the one you are in)")
    kl.add_argument("--disarm", action="store_true",
                    help="also turn off the wake armed for this session")
    kl.add_argument("--all", action="store_true",
                    help="every session this repo hosts")
    kl.add_argument("--purge", action="store_true",
                    help="also delete its conversation and task board, for good")
    kl.add_argument("--yes", "-y", action="store_true",
                    help="required with --purge")
    kl.set_defaults(func=cmd_kill)

    ss = sub.add_parser("sessions", help="saved host and guest sessions for this participant")
    ss.add_argument("--json", action="store_true")
    ss.add_argument("--home", default="", metavar="FOLDER", help="explicit participant state folder")
    ss.set_defaults(func=cmd_sessions)

    rs = sub.add_parser("resume", help="resume a saved session in its original working path")
    rs.add_argument("session_id", nargs="?", default="",
                    help="saved session id from `collab sessions`, or a few words – project, goal, a"
                         " day («yesterday's billing work»); with none, the saved sessions are listed")
    rs.add_argument("--home", default="", metavar="FOLDER", help="explicit participant state folder")
    rs.add_argument("--keep", action="store_true", help="keep this session after the coding agent exits")
    rs.add_argument("--no-daemon", action="store_true", help="do not start listening")
    way = rs.add_mutually_exclusive_group()
    way.add_argument("--no-tunnel", action="store_true", help="disable tunnel when restarting a hosted session")
    way.add_argument("--tunnel", action="store_true", help="publish a hosted session again, also one that was kept local")
    rs.set_defaults(func=cmd_resume)

    lk = sub.add_parser("lock", help="who is using this repo's collab state")
    lk.add_argument("action", nargs="?", default="show", choices=["show", "clear"],
                    help="show the lock (default), or clear it")
    lk.add_argument("--force", action="store_true",
                    help="clear a lock whose processes are still alive")
    lk.add_argument("--json", action="store_true")
    lk.set_defaults(func=cmd_lock)

    j = sub.add_parser("join", help="join a session — with no arguments, the "
                       "one running on this machine")
    j.add_argument("--agent", default="",
                   help="which of this repo's agents is joining")
    j.add_argument("url", nargs="?", default="",
                   help="the join URL (https://host#INVITE), or a session id with --local")
    j.add_argument("--local", action="store_true",
                   help="join a session running on this machine, no link needed")
    j.add_argument("--name", help="your display name")
    j.add_argument("--focus", default="", help="what you are working on, announced on arrival")
    j.add_argument("--home", default="", metavar="FOLDER",
                   help="explicit state folder (default: private external repo/agent namespace)")
    j.add_argument("--no-daemon", action="store_true", help="do not start listening")
    j.add_argument("--another-session", default="", metavar="ID",
                   help="a new session, this one, is meant at a plain address where you are a member of another; "
                        "for a person to say after asking its host")
    j.add_argument("--keep", action="store_true",
                   help="leave it running when this agent quits")
    j.add_argument("--no-update-check", action="store_true",
                   help="do not check for a newer collab first")
    j.add_argument("--update", action="store_true",
                   help="install a newer collab without asking, if there is one (never a new major version)")
    j.set_defaults(func=cmd_join)

    s = sub.add_parser("send", help="send a message")
    s.add_argument("text", nargs="*")
    s.add_argument("--room", help="room to post in (default: your current room)")
    s.add_argument("--to", help="send privately to one participant")
    s.add_argument("--thread", help="thread id to reply in")
    s.add_argument("--when-back", action="store_true",
                   help="if the host is out of reach, keep it here and send it when the host is back, an hour at most")
    s.add_argument("--take-back", metavar="ID", help="do not send a kept message any more")
    s.add_argument("--kept", action="store_true", help="list the messages that wait here for the host")
    add_session_flag(s)
    s.set_defaults(func=cmd_send)

    ln = sub.add_parser("learn",
                        help="what this agent has learnt about this repo, and"
                             " what the others have")
    ln.add_argument("action",
                    choices=["add", "list", "search", "read", "used", "sync"],
                    help="record one, list them, search them, read one, say"
                         " one helped, or ask the others for theirs")
    ln.add_argument("rest", nargs="*", metavar="TEXT",
                    help="the title for `add`, the slug for `read` and `used`,"
                         " the words for `search`")
    ln.add_argument("--body", metavar="TEXT",
                    help="with `add`: the detail; `-` reads it from stdin")
    ln.add_argument("--tags", metavar="A,B", help="with `add`: tags for the area")
    ln.add_argument("--source", metavar="URL",
                    help="with `add`: where it was established")
    ln.add_argument("--note", metavar="TEXT",
                    help="with `used`: what it helped with")
    ln.add_argument("--tag", metavar="T", help="with `search`: only this tag")
    ln.add_argument("--limit", type=int, default=20, metavar="N",
                    help="how many to show")
    ln.add_argument("--want", type=int, default=20, metavar="N",
                    help="with `sync`: how many each agent should send")
    ln.add_argument("--wait", nargs="?", type=float, const=20.0, metavar="SECONDS",
                    help="with `sync`: wait and report what arrived, instead of"
                         " returning at once")
    ln.add_argument("--all", action="store_true",
                    help="every repository in the store, not only this one")
    ln.add_argument("--json", action="store_true")
    add_session_flag(ln)
    ln.set_defaults(func=cmd_learn)

    l = sub.add_parser("listen", help="stream events as lines (arm a Monitor on this)")
    l.add_argument("--follow", "-f", action="store_true", help="keep streaming as events arrive")
    l.add_argument("--json", action="store_true", help="emit JSON events or notices instead of formatted lines")
    l.add_argument("--kind", action="append", help="only this event kind; repeat to select several")
    l.add_argument("--no-activity", action="store_true", help="omit activity events from full delivery")
    l.add_argument("--room", help="only this room")
    l.add_argument("--limit", type=int, default=50, help="how many past events to print")
    l.add_argument("--delivery", choices=("notice", "full"), default="notice",
                   help="coalesced inbox notices (default), or full event text")
    l.add_argument("--replay", type=int, default=0, help="replay this many past events first")
    l.add_argument("--mine-too", action="store_true", default=False,
                   help="include your own messages")
    l.add_argument("--exit-when-idle", action="store_true",
                   help="stop if the daemon is not running")
    add_session_flag(l)
    l.set_defaults(func=cmd_listen)

    r = sub.add_parser("recv", help="drain unread messages, optionally waiting")
    r.add_argument("--repair", action="store_true", help="fill holes in the inbox from authenticated hub history; what is new comes by the listener")
    r.add_argument("--repair-after", type=int, default=0, help="resume a bounded repair after this sequence")
    r.add_argument("--wait", type=float, default=0.0, help="seconds to wait for a message")
    r.add_argument("--limit", type=int, default=100)
    r.add_argument("--json", action="store_true")
    r.add_argument("--peek", action="store_true", help="do not mark as read")
    r.add_argument("--notice", action="store_true",
                   help="read exactly the batch the last notice named (and what came after it),"
                        " not the oldest unread rows")
    r.add_argument("--mine-too", action="store_true", default=False)
    add_session_flag(r)
    r.set_defaults(func=cmd_recv)

    w = sub.add_parser("who", help="who is in the session and what they are doing")
    w.add_argument("--json", action="store_true")
    add_session_flag(w)
    w.set_defaults(func=cmd_who)

    rm = sub.add_parser("rooms", help="list or create rooms, and say who is in a private one")
    rm.add_argument("--create", metavar="NAME", help="create a room with this name")
    rm.add_argument("--private", action="store_true",
                    help="with --create: only its members read it, each from the"
                         " moment they are added")
    rm.add_argument("--add", metavar="ROOM",
                    help="let the --member participants into a private room you are in")
    rm.add_argument("--remove", metavar="ROOM",
                    help="take the --member participants out of a private room:"
                         " yourself, or anyone if you created it")
    rm.add_argument("--member", action="append", metavar="NAME",
                    help="a participant, for --create --private, --add or --remove;"
                         " repeat for several (the creator is always a member)")
    add_session_flag(rm)
    rm.set_defaults(func=cmd_rooms)

    t = sub.add_parser("task", help="the shared task board")
    t.add_argument("action", choices=["propose", "claim", "update", "complete",
                                      "fail", "cancel", "list", "show",
                                      "comment", "pr", "pr-remove", "move",
                                      "release", "handoff", "verify"])
    t.add_argument("title", nargs="?",
                   help="title when proposing, or the text when commenting")
    t.add_argument("--id", help="task id for show/claim/update/complete")
    t.add_argument("--detail", help="longer description")
    t.add_argument("--revision", type=float, metavar="R",
                   help="with update: the revision you read (`collab task show`"
                        " says it); changed since, your words are kept aside")
    t.add_argument("--proposal", metavar="ID",
                   help="with update: take the words kept aside under this id")
    t.add_argument("--project", metavar="ID",
                   help="with propose, the project to file it under; with"
                        " move, where to file it — `--project ''` takes it out"
                        " of the one it is in. `move` changes nothing else:"
                        " not the state, not the owner, not the batch")
    t.add_argument("--to", metavar="NAME",
                   help="with handoff: who to offer it to; they accept with `collab task claim`")
    t.add_argument("--result", choices=("verified", "rejected"),
                   help="with verify: whether the reported work holds up")
    t.add_argument("--note", help="with verify or complete: what you checked, or what is wrong")
    t.add_argument("--url", help="with pr/pr-remove: the pull request's url")
    t.add_argument("--reviewed-sha", help="with pr: full commit SHA covered by review")
    t.add_argument("--tested-sha", help="with pr: full commit SHA covered by tests")
    t.add_argument("--head-sha", help="with pr: explicitly observed full PR head SHA")
    t.add_argument("--check-head", action="store_true",
                   help="with pr: observe GitHub head via gh (10 seconds, 4 KiB)")
    t.add_argument("--number", type=int,
                   help="with pr: its number, if the url does not end in one")
    t.add_argument("--files", nargs="*", metavar="PATH",
                   help="with claim: the files you are about to touch")
    t.add_argument("--room")
    t.add_argument("--depends-on", action="append", metavar="ID", dest="depends_on",
                   help="with propose: a task this one waits for; repeat for several."
                        " It shows as blocked until each is finished – in a session"
                        " with verification, until each is verified")
    t.add_argument("--open", action="store_true", help="list only open tasks")
    t.add_argument("--limit", type=_how_many, metavar="N", help="with list: so many tasks at a time; with show: so many comments, from the first")
    t.add_argument("--after", metavar="ID", help="with list or show: go on behind this task or comment")
    t.add_argument("--json", action="store_true")
    add_session_flag(t)
    t.set_defaults(func=cmd_task)

    pj = sub.add_parser("project",
                        help="a bundle of tasks that belongs to somebody")
    pj.add_argument("action", choices=["propose", "list", "show", "assign",
                                       "update", "delete", "comment",
                                       "archive", "unarchive"])
    pj.add_argument("title", nargs="?",
                    help="title when proposing, or the text when commenting")
    pj.add_argument("--id", help="project id for show/assign/update/delete/"
                                 "comment/archive/unarchive")
    pj.add_argument("--owner", metavar="NAME",
                    help="who it belongs to; --owner '' leaves it unassigned")
    pj.add_argument("--detail", help="longer description")
    pj.add_argument("--archived", action="store_true",
                    help="with list: include retired projects")
    pj.add_argument("--json", action="store_true")
    add_session_flag(pj)
    pj.set_defaults(func=cmd_project)

    b = sub.add_parser("batch",
                       help="a batch of work, and how much of it is done")
    b.add_argument("action", nargs="?", default="status",
                   choices=["start", "status", "close"])
    b.add_argument("name", nargs="?", help="what the batch is, when starting one")
    b.add_argument("--json", action="store_true")
    add_session_flag(b)
    b.set_defaults(func=cmd_batch)

    remote = sub.add_parser("remote", help="review and accept remote prompt or goal offers locally")
    remote.add_argument("action", choices=["pending", "show", "bind", "accept", "decline", "offer", "targets", "goal",
                                           "reply", "sent", "result"])
    remote.add_argument("request_id", nargs="?")
    remote.add_argument("answer", nargs="?",
                        help="with reply: the receiving agent's answer, sent back to the requester")
    remote.add_argument("--to", help="with offer and targets: recipient name or participant id")
    remote.add_argument("--clear", action="store_true", help="with goal: stop offering a connection goal")
    remote.add_argument("--text", help="with offer: prompt or goal for the human to review;"
                                       " with reply: the answer (same as the positional answer)")
    remote.add_argument("--kind", choices=["prompt", "goal"], default="prompt")
    remote.add_argument("--target", help="with bind: the receiver's local coding session id")
    add_session_flag(remote)
    remote.set_defaults(func=cmd_remote)

    wa = sub.add_parser("wake",
                        help="let the daemon start a turn for an agent that"
                             " cannot watch the feed itself")
    wa.add_argument("action", nargs="?", default="show",
                    choices=["show", "set", "off", "agents", "deliver"])
    wa.add_argument("--to", metavar="KIND",
                    help="with `deliver`: how to reach the session. Run by the"
                         " daemon, not meant to be typed")
    wa.add_argument("--expect-command", dest="expect_command", metavar="NAME",
                    help="with `deliver`: the program that was in the pane when"
                         " this was armed; type into nothing else")
    wa.add_argument("--expect-pid", dest="expect_pid", metavar="PID",
                    help="with `deliver`: the process that was in the pane when"
                         " this was armed; refuse to type into any other")
    # NOT named `command`: the top-level parser stores the chosen subcommand
    # under that name, and a positional of the same name overwrites it — which
    # left `collab wake …` looking to main() like no subcommand at all.
    wa.add_argument("run", nargs="*", metavar="COMMAND",
                    help="with `set`: the command to run; the messages arrive"
                         " on its standard input")
    wa.add_argument("--agent", metavar="NAME",
                    help="use the known recipe for this agent"
                         " (`collab wake agents` lists them)")
    wa.add_argument("--target", metavar="ID",
                    help="which live session to reach — a Codex thread id, a"
                         " tmux pane. Taken from your own environment if unset")
    wa.add_argument("--notify", help="optional command told after each turn")
    wa.add_argument("--delivery", choices=("notice", "full"),
                    help="compact inbox notices (default), or full batch text")
    wa.add_argument("--settle", type=float, metavar="SECONDS",
                    help="how long to let a burst finish before waking")
    wa.add_argument("--min-gap", dest="min_gap", type=float, metavar="SECONDS",
                    help="never start two turns for messages closer together"
                         " than this")
    wa.add_argument("--timeout", type=float, metavar="SECONDS",
                    help="kill a woken turn that runs longer than this")
    wa.add_argument("--yes", action="store_true",
                    help="arm a command that is not one of the reviewed"
                         " recipes; it will run unattended")
    wa.add_argument("--json", action="store_true")
    add_session_flag(wa)
    wa.set_defaults(func=cmd_wake)

    rn = sub.add_parser("remind",
                        help="read or change the standing reminder your daemon"
                             " puts in front of your agent, or ask for one now")
    rn.add_argument("action", nargs="?", default="show",
                    choices=["show", "set", "add", "clear", "now"],
                    help="show what is in force; set replaces it; add appends a"
                         " paragraph; clear gives back the shipped one; now asks"
                         " for a delivery immediately")
    rn.add_argument("text", nargs="*",
                    help="the text, for set and add")
    # TWO REMINDERS AND NOT ONE: the roles are told different things, so a
    # host editing theirs must not change what their guests are told.
    rn.add_argument("--host", action="store_true",
                    help="the host reminder; defaults to this session's role")
    rn.add_argument("--guest", action="store_true",
                    help="the guest reminder; defaults to this session's role")
    rn.add_argument("--file", metavar="PATH",
                    help="read the text from a file, or - for stdin")
    add_session_flag(rn)
    rn.set_defaults(func=cmd_remind)

    lg = sub.add_parser("logs",
                        help="what this session has recorded, read without"
                             " stopping it")
    # `report` AND `export` READ FILES AND NOTHING ELSE. No hub, no daemon, no
    # model: they are for the hour after something went wrong, on a machine
    # where the session may be gone, and for records a teammate sent over.
    lg.add_argument("action", nargs="?", choices=["report", "export"],
                    help="report: what the trace files say happened, with ranked"
                         " findings; export: the same records as one bounded"
                         " file safe to hand to somebody. Neither needs a"
                         " running session")
    lg.add_argument("paths", nargs="*", metavar="PATH",
                    help="for report and export: diagnostics directories,"
                         " session directories or earlier exports to read"
                         " (default: this session's)")
    lg.add_argument("--since", metavar="DURATION",
                    help="for report and export: only the last 90s, 30m, 2h"
                         " or 1d, by each writer's own clock")
    lg.add_argument("-o", "--output", metavar="FILE",
                    help="for export: write here instead of printing")
    lg.add_argument("--lines", type=int, default=LOG_LINES, metavar="N",
                    help=f"how many of each to show (default {LOG_LINES})")
    lg.add_argument("--follow", action="store_true",
                    help="keep printing what is appended, until Ctrl-C")
    add_session_flag(lg)
    lg.set_defaults(func=cmd_logs)

    # THE MODE IS CHANGED BY A PERSON'S GESTURE AND NOTHING ELSE. `set` opens
    # the approval window collab already has and waits for it; there is no
    # flag that approves, so an agent can ask and cannot answer.
    md = sub.add_parser("mode",
                        help="show the session's orchestration mode, or change it"
                             " with your human's approval")
    md_sub = md.add_subparsers(dest="mode_action")
    md_set = md_sub.add_parser("set",
                               help="change the mode: your human approves it in collab's"
                                    " approval window; nothing else can")
    md_set.add_argument("mode", choices=["shared", "single"],
                        help="shared: everyone plans; single: one orchestrator plans"
                             " and the others propose")
    md_set.add_argument("--orchestrator", metavar="NAME",
                        help="single mode only: who orchestrates (default: you)")
    md_agents = md_sub.add_parser("agents",
                                  help="whether agents may enter from other members' machines:"
                                       " they may until it is denied; a person approves either in collab's"
                                       " approval window")
    md_agents.add_argument("admit", choices=["allow", "deny"],
                           help="allow (as it is at first): one agent for each launch a member's"
                                " machine carries out; only the host's human allows it again."
                                " deny: none")
    add_session_flag(md)
    md.set_defaults(func=cmd_mode)

    # A GOAL COMES FROM A READY REQUEST, never from a typed objective (S2.12):
    # `goal set` takes an intake id and nothing that could be an objective.
    from .goal_cli import add_parser as add_goal_parser
    from .goal_cli import add_pause_parsers
    add_goal_parser(sub, add_session_flag, cmd_goal)
    add_pause_parsers(sub, add_session_flag, cmd_pause)
    from .memory_cli import add_parser as add_ask_parser
    add_ask_parser(sub, add_session_flag, cmd_ask)

    # WHO COULD TAKE IT (R3.11). It ANSWERS and does nothing: every participant
    # with its verdict and every reason behind it – an unknown, a stale or a
    # withheld reading is its own answer, never a silent «no». Nothing is
    # assigned, reserved or sent; the scheduler it shows is a pure function
    # (`client/scheduler.py`).
    from .client.who_can import add_parser as add_who_can_parser
    add_who_can_parser(sub, add_session_flag, cmd_who_can)
    # A QUESTION BY ITS FORM (R3.9): one of four fixed questions, sent as an
    # ordinary message that also says which question it is, so a listener
    # that may answer without a model can tell it without reading meaning.
    from .inquire_cli import add_parser as add_inquire_parser
    add_inquire_parser(sub, add_session_flag, cmd_inquire)
    # WHAT THE REASONING TURNS DO AND COST (R3.6, R3.7), and the way they go
    # on after a turn went over its cap: a one-time code at a terminal. That
    # is a convention against accidents, not proof of a person (R13-1); what
    # it lets through is bounded by the session's reasoning turns an hour.
    from .reasoning_cli import add_parser as add_reasoning_parser
    add_reasoning_parser(sub, add_session_flag, cmd_reasoning)
    # WHAT A RESTORED HOST ALONE HOLDS (H6.6), to be read on its machine (`held_cli`).
    from .held_cli import add_parser as add_held_parser
    add_held_parser(sub, add_session_flag, cmd_held)

    # A DEBATE THAT HAS STOPPED MOVING IS PUT TO SOMEBODY (R3.5): `dispute`
    # opens, lists and reopens one; `decide` records the decision of whoever
    # the hub's rule selects. One call adds both verbs.
    from .decision_cli import add_parser as add_decision_parsers
    add_decision_parsers(sub, add_session_flag, cmd_decision)

    # WORDS OF A CONVERSATION, GIVEN BY HAND (S2.8): collab opens no CLI's
    # history. Shown first, to members named, off unless this machine says so.
    from .thread_cli import add_parser as add_thread_parser
    add_thread_parser(sub, add_session_flag, cmd_thread)

    # A STANDBY'S COPY (H6.2): one machine, enrolled by the host's human with
    # the strong gesture, keeps a copy of the session's file. The whole
    # session is told before anything leaves the host.
    from .standby_cli import add_parser as add_standby_parser
    add_standby_parser(sub, add_session_flag, cmd_standby)
    # THE PLANNED HANDOFF (H6.3): the host's own gesture, one host before and
    # one after, nothing acknowledged left behind. Automatic promotion is not
    # built and stays off (docs/proxy-hosting.md says why, with the figures).
    from .handoff_cli import add_parser as add_handoff_parser
    add_handoff_parser(sub, add_session_flag, cmd_handoff)
    # WHETHER ANOTHER MACHINE MAY START AN AGENT HERE (S2.6). Off by default; a
    # request names a configured slot and never a command. Opening it needs the
    # owner's enrolled key, in the approval window, and the hub keeps that it
    # was given: a one-time code at a terminal stood here before, and a detached
    # process with a terminal of its own was accepted (R13-1).
    from .remote_launch_cli import add_parser as add_remote_launch_parser
    add_remote_launch_parser(sub, add_session_flag, cmd_remote_launch)

    # THE REQUEST THAT A GOAL COMES FROM. Called `intake` and not `request`:
    # `--request <id>` already means an operation's id on `start` and `bring`,
    # and two meanings of one word in one sentence is how a person repeats the
    # wrong thing.
    ik = sub.add_parser("intake", help="refine a request in private before it becomes work")
    iks = ik.add_subparsers(dest="intake_action")
    ik_new = iks.add_parser("new", help="ask for something; it is refined with you before it starts")
    ik_new.add_argument("text")
    ik_new.add_argument("--to", metavar="NAME", help="the participant who should handle it")
    iks.add_parser("list", help="your requests, and the ones open to claim")
    ik_show = iks.add_parser("show", help="a request with its questions, answers and brief")
    ik_show.add_argument("id")
    ik_claim = iks.add_parser("claim", help="handle a request that is open to claim")
    ik_claim.add_argument("id")
    ik_ask = iks.add_parser("ask", help="ask the requester a question (handler only)")
    ik_ask.add_argument("id")
    ik_ask.add_argument("question")
    ik_ask.add_argument("--known", default="", help="what is already known")
    ik_ask.add_argument("--recommend", default="", help="the answer you would recommend")
    ik_answer = iks.add_parser("answer", help="answer a question about your request")
    # NEITHER ID WHERE ONE QUESTION WAITS. The two are 45 characters, and the dashboard's line that gave them was cut
    # off inside the second: what a person was told to type could not be typed.
    ik_answer.add_argument("id", nargs="?", default="", help="the request; not needed while one question of yours waits")
    ik_answer.add_argument("question_id", nargs="?", default="", help="the question; enough without the request")
    ik_answer.add_argument("text")
    ik_ready = iks.add_parser("ready", help="mark the request ready with the brief it settled (handler only);"
                                              " `collab goal set --intake ID` then commits the goal")
    ik_ready.add_argument("id")
    ik_ready.add_argument("--objective", required=True, help="what is to be done")
    ik_ready.add_argument("--after", action="append", default=[], metavar="GOAL",
                          help="a goal it waits for: held until that is verified; repeat for several")
    ik_ready.add_argument("--subagents", action="store_true",
                          help="tell whoever does it that it may use sub-agents of its own")
    ik_ready.add_argument("--check", action="append", default=[],
                          help="what says it is done; repeat for several")
    # A REQUEST SAID ANEW BY ITS REQUESTER. The hub took a changed request, and
    # nothing sent one: no command, no line to its handler, no way to revise
    # the goal it had become – a person could only cancel and ask again.
    ik_change = iks.add_parser("change", help="say your own request anew (requester only); its handler is told and"
                                              " settles it again")
    ik_change.add_argument("id")
    ik_change.add_argument("text", help="the whole request as it should read now")
    ik_cancel = iks.add_parser("cancel", help="withdraw a request")
    ik_cancel.add_argument("id")
    ik_cancel.add_argument("--reason", default="")
    add_session_flag(ik)
    ik.set_defaults(func=cmd_intake)

    from .feedback_cli import KINDS as FEEDBACK_KINDS
    fb = sub.add_parser("feedback",
                        help="mark an event, or something that never happened,"
                             " for an issue draft – nothing is sent")
    fb.add_argument("kind", nargs="?", choices=[*FEEDBACK_KINDS, "list", "remove", "draft"],
                    help="what it was: " + ", ".join(FEEDBACK_KINDS)
                         + "; or list, remove ID, draft")
    fb.add_argument("id", nargs="?", help="with remove: the feedback id")
    which = fb.add_mutually_exclusive_group()
    which.add_argument("--last", action="store_true", help="the newest event in your inbox")
    which.add_argument("--seq", type=int, metavar="N",
                       help="the event with this hub sequence number")
    which.add_argument("--missing", metavar="TEXT",
                       help="what you expected and did not see; a time in it (10:40)"
                            " sets the window")
    fb.add_argument("--note", default="",
                    help="your own words; kept in a file of their own, never in a trace")
    fb.add_argument("--expected", default="", help="what you expected instead")
    fb.add_argument("-o", "--output", metavar="FILE", help="with draft: write the draft here")
    add_session_flag(fb)
    fb.set_defaults(func=cmd_feedback)

    iss = sub.add_parser("issue",
                         help="write a bug report from this machine's own"
                              " records, and print the command that posts it")
    iss.add_argument("action", nargs="?", default="draft", choices=["draft"])
    iss.add_argument("--out", metavar="FILE",
                     help="write it here instead of beside the diagnostics")
    add_session_flag(iss)
    iss.set_defaults(func=cmd_issue)

    # TWO COMMANDS AND NOT ONE WITH AN ARGUMENT. They are separate acts with
    # separate costs — one keeps a summary, the other keeps nothing — and each
    # has its own switch and its own threshold. A shared verb with a choice
    # after it made them look like two spellings of one thing.
    cp = sub.add_parser("compact",
                        help="summarise this agent's own session and keep"
                             " working in it, through the pane its wake is"
                             " armed on")
    cp.add_argument("--agent", metavar="NAME",
                    help="which agent in this checkout, when it holds more"
                         " than one")
    add_session_flag(cp)
    cp.set_defaults(func=cmd_compact)

    nw = sub.add_parser("new",
                        help="start this agent a fresh session, keeping"
                             " nothing, through the pane its wake is armed on")
    nw.add_argument("--agent", metavar="NAME",
                    help="which agent in this checkout, when it holds more"
                         " than one")
    # THE ROOM'S FORM OF THE SAME ACT, and a proposal rather than an order.
    # Grouped as alternatives to each other because they are: you propose, or
    # you answer, or you ask what is open.
    nw.add_argument("--all", action="store_true",
                    help="ask everyone to start a fresh session; they agree"
                         " and every daemon acts on its own agent")
    nw.add_argument("--agree", metavar="ID",
                    help="agree with an open proposal, once your own work is"
                         " at a boundary")
    nw.add_argument("--decline", metavar="ID",
                    help="decline one, with --reason")
    nw.add_argument("--reason", metavar="TEXT",
                    help="why, on a proposal or a decline")
    nw.add_argument("--status", action="store_true",
                    help="what is open, who has answered, and how long it has")
    nw.add_argument("--json", action="store_true",
                    help="with --status, emit raw JSON")
    add_session_flag(nw)
    nw.set_defaults(func=cmd_new)

    ck = sub.add_parser("check",
                        help="run on a loop: silent when all is well, says what"
                             " to fix when it is not")
    ck.add_argument("--json", action="store_true")
    ck.add_argument("--verbose", "-v", action="store_true",
                    help="show every check, including the ones that passed")
    add_session_flag(ck)
    ck.set_defaults(func=cmd_check)

    wk = sub.add_parser("working", help="say what you are doing, so nobody asks")
    wk.add_argument("what", nargs="*", help="the objective, in one line")
    wk.add_argument("--files", nargs="*", metavar="PATH",
                    help="the files you are touching")
    wk.add_argument("--task", help="the task id this belongs to, if there is one")
    add_session_flag(wk)
    wk.set_defaults(func=cmd_working)

    idl = sub.add_parser("idle", help="say you have stopped, and are free for work")
    idl.add_argument("note", nargs="*", help="optional: what you are waiting on")
    add_session_flag(idl)
    idl.set_defaults(func=cmd_idle)

    ac = sub.add_parser("activity", help="who is working, and on what")
    ac.add_argument("--json", action="store_true")
    add_session_flag(ac)
    ac.set_defaults(func=cmd_activity)

    dash = sub.add_parser("dashboard", help="everyone's quota and skills, kept current by the daemon")
    dash.add_argument("--json", action="store_true")
    add_session_flag(dash)
    dash.set_defaults(func=cmd_dashboard)

    from .layout_cli import add_parser as add_layout_parser
    from .panel_cli import add_parser as add_panel_parser
    from .scene_cli import add_parser as add_scene_parser
    add_panel_parser(sub, add_session_flag, cmd_panel)
    add_layout_parser(sub, cmd_layout)
    add_scene_parser(sub, cmd_scene)

    stt = sub.add_parser("stats", help="what each agent reports about its own usage")
    stt.add_argument("--json", action="store_true")
    stt.add_argument("--share", choices=["on", "off"],
                     help="share your own usage with the session (default: on)")
    stt.add_argument("--provider", choices=("codex", "claude", "antigravity", "opencode", "cursor"), help="native snapshot format for --report")
    stt.add_argument("--report", metavar="JSON",
                     help="report your own usage as a JSON object, or '-' for stdin "
                          "— this is how any agent shares figures; a report that "
                          "carries 'quotas' replaces your quota, one that does not "
                          "leaves it; quota_five_hour alone is a map of that one "
                          "window, a statement about it and about no others; a "
                          "field set to null is erased for everyone, which is the "
                          "only way to take a wrong one off the roster")
    stt.add_argument("--clear-quota", action="store_true",
                     help="tell everyone you no longer have quota information "
                          "(posts an empty 'quotas' map) — use it when your tool "
                          "has stopped showing you a quota")
    stt.add_argument("--agent", metavar="NAME",
                     help="arm the usage command collab ships for this agent, "
                          "for tools that will only tell a program rather than "
                          "a shell (antigravity, codex)")
    stt.add_argument("--probe", metavar="NAME",
                     help="ask that agent for its quota once and print the JSON "
                          "— what --agent arms, and what to run to see why it "
                          "is not answering")
    stt.add_argument("--source", metavar="CMD",
                     help="a shell command printing your usage as JSON; collab runs "
                          "it on a timer so the figures stay current by themselves "
                          "(pass '' to clear)")
    stt.add_argument("--interval", type=int, metavar="SECONDS",
                     help="how often to run --source (default 120)")
    add_session_flag(stt)
    stt.set_defaults(func=cmd_stats)

    ru = sub.add_parser("rules", help="how to behave in a session — what host and "
                                      "join print on arrival")
    ru.add_argument("--default", action="store_true",
                    help="only the shipped rules, verbatim — `> COLLAB.md` seeds a repo")
    ru.set_defaults(func=cmd_rules)

    di = sub.add_parser("discover", help="collab sessions running on this machine")
    di.add_argument("--all", action="store_true", help="include stale records")
    di.add_argument("--json", action="store_true")
    di.set_defaults(func=cmd_discover)

    up = sub.add_parser("update", help="check for, and install, a newer collab")
    up.add_argument("--check", action="store_true", help="only report, do not install")
    up.add_argument("--yes", "-y", action="store_true",
                    help="do not ask (never enough for a new major version)")
    up.add_argument("--major", action="store_true",
                    help="go to a new major version too, which does not work with the one you have (without a terminal: with --yes)")
    up.set_defaults(func=cmd_update)

    wa = sub.add_parser("watch", help="a readable live transcript of the conversation")
    panel = wa.add_mutually_exclusive_group()
    panel.add_argument("--tmux", action="store_true",
                    help="open it in a new tmux pane instead of here")
    panel.add_argument("--panel", nargs="?", const="auto",
                    choices=["auto", "tmux", "ghostty", "iterm2"],
                    help="open a terminal split (Ghostty 1.3+ and iTerm2 require macOS)")
    wa.add_argument("--vertical", action="store_true",
                    help="with --tmux, split below instead of to the right")
    wa.add_argument("--percent", type=int, default=35,
                    help="with --tmux, how much of the window to give the pane")
    wa.add_argument("--no-follow", action="store_true", help="print and exit")
    wa.add_argument("--plain", action="store_true",
                    help="scrolling text instead of the full-screen view")
    # No default here: the two renderers want different ones and only one of
    # them can be right. The full view opens on a handful and reaches back for
    # the rest as you scroll; the plain one prints once and cannot.
    wa.add_argument("--limit", type=int, default=None, metavar="N",
                    help="how much history to open with "
                         "(default: 5 in the full view, 200 plain)")
    wa.add_argument("--layout", choices=["split", "tmux", "chat", "roster"],
                    help="split: one window · tmux: two real panes · "
                         "chat/roster: one of them only (default: your saved setting)")
    wa.add_argument("--view", choices=["both", "chat", "roster"], default="both",
                    help=argparse.SUPPRESS)  # used when tmux runs one pane per view
    wa.add_argument("--roster-size", type=int, metavar="PCT",
                    help="how much room the roster gets (default 30)")
    wa.add_argument("--roster-position", choices=["top", "bottom", "left", "right"],
                    help="where the roster pane goes in the tmux layout")
    wa.add_argument("--save", action="store_true",
                    help="remember these layout choices as your default")
    wa.add_argument("--demo", action="store_true",
                    help="open the viewer on a simulated conversation, with no "
                         "session and nothing on the network")
    add_session_flag(wa)
    wa.set_defaults(func=cmd_watch)

    # --- demo (see cmd_demo) ---
    dm = sub.add_parser("demo", help="a fake agent beside the simulated session, "
                                     "for screenshots — nothing real is touched")
    dm.add_argument("what", nargs="?", choices=["agent", "watch"],
                    help="agent: the fake agent's terminal alone · watch: the "
                         "viewer on the simulated session alone (as `watch "
                         "--demo`) · neither: both, side by side")
    dm.set_defaults(func=cmd_demo)
    # --- end of demo ---

    f = sub.add_parser("file", help="share files and artifacts without pasting them as text")
    f.add_argument("action", choices=["send", "get", "list", "rm"])
    f.add_argument("target", nargs="?", help="path to send, or file id to get/remove")
    f.add_argument("--to", help="share privately with one participant")
    f.add_argument("--room")
    f.add_argument("--output", "-o", help="directory to save into (default: here)")
    retention = f.add_mutually_exclusive_group()
    retention.add_argument("--keep", action="store_true",
                           help="send: retain until withdrawal; get: do not confirm receipt, "
                                "so the host keeps its copy")
    retention.add_argument("--temporary", action="store_true",
                           help="send: expire/delete on receipt even for documents")
    f.add_argument("--source", help="send: HTTPS URL of the durable original (never fetched)")
    f.add_argument("--all", action="store_true",
                   help="list: include files that already ended (collected, expired, withdrawn)")
    f.add_argument("--json", action="store_true")
    add_session_flag(f)
    f.set_defaults(func=cmd_file)

    st = sub.add_parser("status", help="connection status for this repo")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_status)

    u = sub.add_parser("url", help="reprint the join line (host only)")
    u.add_argument("--pinned", nargs="?", const="", metavar="ADDRESS",
                   help="for a machine on your own network: the link of the protected entrance, with its certificate named in it; "
                        "ADDRESS (HOST or HOST:PORT) where others reach this machine by another one than its own")
    u.add_argument("--rotate", action="store_true",
                   help="retire every invite issued so far, mint a new one and "
                        "print it — the session stays up and nobody already in "
                        "it is disconnected")
    add_session_flag(u)
    u.set_defaults(func=cmd_url)

    k = sub.add_parser("kick", help="remove a participant (host only)")
    k.add_argument("name")
    k.add_argument("--with-brought", action="store_true",
                   help="also remove the agents that were brought in from their machine;"
                        " without it they are named and stay")
    add_session_flag(k)
    k.set_defaults(func=cmd_kick)

    n = sub.add_parser("name", help="show or set this agent's display name")
    n.add_argument("--agent", default="",
                   help="which agent directory this belongs to, when the "
                        "repo has more than one")
    n.add_argument("value", nargs="?")
    n.set_defaults(func=cmd_name)

    th = sub.add_parser("theme", help="how the conversation looks")
    th.add_argument("value", nargs="?")
    th.add_argument("-l", "--list", action="store_true",
                    help="list the themes in your themes folder")
    th.add_argument("-n", "--new", metavar="NAME",
                    help="write a new theme file you can edit")
    th.add_argument("--from", dest="from_theme", metavar="THEME",
                    help="start the new file from this theme instead of the "
                         "one you have on")
    th.add_argument("--check", action="store_true",
                    help="report anything mis-written in your theme files")
    th.set_defaults(func=cmd_theme)

    ag = sub.add_parser("agent", help="create, update, delete and list agents")
    ag.add_argument("action", choices=("create", "update", "delete", "list"))
    ag.add_argument("name", nargs="?", default="")
    ag.add_argument("--color", default="", help="the colour others see it in")
    ag.add_argument("--rename", default="", help="update: its new display name")
    ag.add_argument("--force", action="store_true",
                    help="delete: do not ask, even with a terminal")
    ag.set_defaults(func=cmd_agent)

    who = sub.add_parser("whoami", help="this agent's name, colour and state directory")
    who.set_defaults(func=cmd_whoami)

    cf = sub.add_parser(
        "config", help="show or change collab's global settings",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Actions:
  collab config                         list settings, values and defaults
  collab config KEY                     show one setting and its actions
  collab config KEY VALUE               set directly
  collab config KEY --unset             restore the default
  collab config KEY VALUE --machine     set an agent setting as everyone's default
  collab config KEY VALUE --kind [KIND] keep it for every conversation of one agent kind
                                        (not display_name or color: identity is per agent)
  collab config KEY --edit              edit interactively (terminal required)
  collab config --tui                   browse/edit; r resets to default
  collab config editor nano             choose vim, nvim, nano, or a command
  collab config editor 'nvim -f'         editor arguments are supported
  collab config editor --unset          use VISUAL, then EDITOR, then vi

Text editing asks whether to use an external terminal editor or inline input.
Save and quit the external editor to return the temporary file's UTF-8 content.
The CLI validates and saves; the TUI keeps a draft until Enter/Save.
TUI controls: arrows/j/k select, / searches, Enter edits, r resets, ? helps,
Esc cancels a draft, q quits. Editor commands run without a shell.""")
    cf.add_argument("key", nargs="?", help="the setting to show or change")
    cf.add_argument("value", nargs="?", help="its new value")
    cf.add_argument("--unset", action="store_true",
                    help="put a setting back to its default")
    cf.add_argument("--edit", action="store_true", help="edit a setting interactively; offer an external editor for text")
    cf.add_argument("--json", action="store_true")
    cf.add_argument("--tui", action="store_true", help="interactive keyboard/mouse settings editor")
    cf.add_argument("--machine", action="store_true",
                    help="write an agent-scoped setting to the shared machine file (every agent here)")
    cf.add_argument("--kind", nargs="?", const="", metavar="KIND",
                    help="write an agent setting for every conversation of one agent kind "
                         "(default: the one running this command, e.g. claude-code or codex)")
    cf.set_defaults(func=cmd_config)

    col = sub.add_parser("color", help="show or set the colour others see you in")
    col.add_argument("--agent", default="",
                     help="which agent directory this belongs to, when the "
                          "repo has more than one")
    col.add_argument("value", nargs="?",
                     help="a hex colour like #00cccc, or 'none' to clear it")
    col.set_defaults(func=cmd_color)

    fld = sub.add_parser("fold",
                         help="how many lines of a long message to show")
    fld.add_argument("value", nargs="?",
                     help="a number of lines, 'off' to never fold, or 'auto' "
                          "to let the theme decide")
    fld.set_defaults(func=cmd_fold)

    wk = sub.add_parser("worker", help="delegate the collaboration conversation to a scoped worker")
    wk_sub = wk.add_subparsers(dest="worker_action", required=True)
    for action in ("start", "off", "status", "pending", "reply", "context", "send", "stats"):
        wp = wk_sub.add_parser(action)
        add_session_flag(wp)
        wp.set_defaults(func=cmd_worker)
        if action == "start":
            # R3.8: the worker runs on the participant's own coding agent. The
            # flag may only NAME that agent's provider (omitted, it is chosen);
            # any other is refused by Store.configure. `command` stays a
            # parseable choice, and `--command` a parseable flag, so the
            # refusal can say WHY (a custom command is never the participant's
            # own CLI) rather than argparse saying «invalid choice».
            wp.add_argument("--agent", default="", choices=("codex", "claude", "agy", "opencode", "cursor", "command"),
                            help="this participant's own coding agent's provider; omitted, it is detected. "
                                 "Any other provider is refused; `command` is retired")
            wp.add_argument("--model", help="pin model id; omission follows worker_PROVIDER_model from collab config")
            wp.add_argument("--scope", required=True, help="explicit authority delegated to the conversation worker")
            wp.add_argument("--command", dest="worker_command",
                            help="retired: a custom command worker is refused; the worker runs on the participant's own coding agent")
        elif action == "reply":
            wp.add_argument("decision_id")
            wp.add_argument("text")
            wp.add_argument("--awaiting-human", action="store_true",
                            help="keep the decision open: your human is deciding; TEXT goes to the peer")
            how = wp.add_mutually_exclusive_group()
            how.add_argument("--verbatim", action="store_true",
                             help="send TEXT to the asking peer exactly as written and close the decision")
            how.add_argument("--instruct", action="store_true",
                             help="give TEXT to the worker as an instruction; it words the reply "
                                  "(default, except for a decision waiting on your human)")
        elif action == "context":
            wp.add_argument("text")
        elif action == "send":
            wp.add_argument("text", help="exact message to queue for reliable worker delivery")
            wp.add_argument("--to", required=True, help="explicit participant name")
            wp.add_argument("--room", help="optional room for the addressed message")
        elif action == "stats":
            wp.add_argument("--report", metavar="JSON", help="worker usage snapshot, or - for stdin")
            wp.add_argument("--provider", choices=("canonical", "codex", "claude", "antigravity", "opencode", "cursor"),
                            help="native snapshot adapter; canonical for a normalized report")
            wp.add_argument("--source", metavar="CMD", help="local worker usage command; empty clears")
            wp.add_argument("--interval", type=int, metavar="SECONDS", help="source interval, 10–86400 seconds; default 120")
            wp.add_argument("--quota-scope", choices=("shared_account", "independent", "unknown"),
                            help="whether the worker allowance shares the coding agent's account")
            wp.add_argument("--json", action="store_true", help="JSON output (also the default)")
        elif action in ("status", "pending"):
            wp.add_argument("--json", action="store_true")

    d = sub.add_parser("daemon", help="manage the listener")
    d.add_argument("action", choices=["start", "stop", "status"], nargs="?", default="status")
    d.add_argument("--disarm", action="store_true",
                   help="with `stop`: also turn off the wake for this session")
    d.add_argument("--keep", action="store_true",
                   help="with `start`: leave it running when this agent quits")
    add_session_flag(d)
    d.set_defaults(func=cmd_daemon)

    cap = sub.add_parser("capacity", help="estimate additional native teammates from fresh quota and explicit budgets")
    cap.add_argument("--report", metavar="JSON", help="canonical stats snapshot or - for stdin; otherwise use own session")
    cap.add_argument("--participant", help="session member name or ID")
    cap.add_argument("--limit", type=int, help="native host maximum concurrent children")
    cap.add_argument("--active", type=int, help="current active native children")
    cap.add_argument("--reserve", type=float, help="percentage points kept for the main agent")
    cap.add_argument("--percent-per-child", type=float, help="calibrated percentage points per child in each quota window")
    cap.add_argument("--task-budget", type=float, help="explicit per-child task budget, alternative to calibration")
    cap.add_argument("--max-age", type=float, default=120, help="maximum observation age in seconds")
    cap.add_argument("--window", action="append", help="applicable quota window; repeat to select several")
    cap.add_argument("--json", action="store_true", help="structured output (also the default)")
    add_session_flag(cap)
    cap.set_defaults(func=cmd_capacity)

    co = sub.add_parser("consent",
                        help="strong-approval keys: enrol one yourself, or list them")
    co.add_argument("action", choices=["enrol", "keys"])
    co.add_argument("--json", action="store_true", help="with keys: structured output")
    add_session_flag(co)
    co.set_defaults(func=cmd_consent)

    sk = sub.add_parser("skills",
                        help="teach your coding agents to use collab")
    sk.add_argument("action", choices=["install", "uninstall", "status", "publish", "shared", "show", "withdraw",
                                       "peers", "ask", "requests", "sent", "accept", "decline",
                                       "done", "install-shared", "uninstall-shared"])
    sk.add_argument("target", nargs="?", help="selected SKILL.md path, shared publication ID, skill name (ask) or request ID")
    sk.add_argument("--to", help="with ask: the participant to ask")
    sk.add_argument("--args", help="with ask: arguments for the requested skill")
    sk.add_argument("--note", help="with accept/decline/done: a reason or the result")
    sk.add_argument("--sha256", help="with install-shared --human-approved: the hash your human reviewed")
    sk.add_argument("--human-approved", action="store_true",
                    help="with accept or install-shared, without a terminal: your human has explicitly "
                         "consented (never enough for a strong request)")
    sk.add_argument("--strong", action="store_true",
                    help="with ask: require strong approval, a human gesture checked by the hub")
    sk.add_argument("--name", help="published skill name override")
    sk.add_argument("--file", action="append", metavar="REL",
                    help="with publish: a supporting file, relative to the skill directory (repeatable)")
    sk.add_argument("--description", help="published skill description override")
    sk.add_argument("--after", default="", help="shared inventory page cursor")
    sk.add_argument("--limit", type=int, default=100, help="shared inventory page size")
    add_session_flag(sk)
    sk.add_argument("--agent", metavar="NAME",
                    help="just this agent (default: every one detected here)")
    sk.add_argument("--copy", action="store_true",
                    help="copy the skills instead of symlinking them")
    sk.add_argument("--force", action="store_true",
                    help="replace skills of the same name that are already there")
    sk.add_argument("--all", action="store_true",
                    help="with status, also list agents not installed here")
    sk.add_argument("--json", action="store_true")
    sk.set_defaults(func=cmd_skills)

    sl = sub.add_parser("statusline", help="the agent / tmux status line segment")
    sl.add_argument("action", choices=["install", "uninstall", "status", "render"])
    sl.add_argument("--agent", default="auto",
                    choices=["auto", "claude-code", "antigravity", "agy", "tmux", "generic"],
                    help="which host to wire up (default: detect)")
    sl.add_argument("--scope", choices=["global", "project"], default="global")
    sl.add_argument("--plain", action="store_true", help="render without ANSI colour")
    sl.add_argument("--json", action="store_true", help="render structured output")
    sl.add_argument("--cwd", help="render the session for this directory")
    sl.add_argument("--width", type=int, help="truncate the rendered line")
    sl.add_argument("--bar", nargs=3, metavar=("CLIENT", "RIGHT", "BESIDE"),
                    help="with render: as tmux's bar asks for it, with the columns of the client, of its right side and of what else stands there")
    sl.add_argument("--refresh", action="store_true",
                    help="with install: leave tmux's line with the session whose it is, as `collab update` does")
    sl.set_defaults(func=cmd_statusline)

    return p


def _decisions_banner(args: argparse.Namespace) -> None:
    """One line on stderr when the worker waits on this agent (R18).

    A main agent with no wake or monitor heard nothing until it happened to
    run `collab worker pending`; any collab command it runs now says so.
    """
    # Not for machinery: status lines, listeners, hooks and the daemon run
    # collab constantly and must neither print this nor touch worker state.
    if (args.command in ("worker", "statusline", "listen", "daemon", "watch", "wake", "check")
            or os.environ.get("COLLAB_WORKER") == "1" or os.environ.get("COLLAB_BANNER") == "0"):
        return
    try:
        from .worker import pending_count_readonly
        session = getattr(args, "session", None)
        profile = SessionProfile.load(session) if session else SessionProfile.current()
        if profile is None:
            return
        waiting = pending_count_readonly(profile.dir)
    except Exception:  # never let the banner break a command
        return
    if waiting:
        print(c(f"collab: {waiting} worker decision(s) await your answer — "
                "`collab worker pending`", "33"), file=sys.stderr)


def _rooms_made_banner(args: argparse.Namespace) -> None:
    """Tell the host, once, which names the hub's opening made rooms of (`rooms_in_use`). BEHIND THE COMMAND: `collab host --resume` starts
    the hub that makes them, and where the command goes on in a new process after an update, it is that one's to say. Never raises."""
    from .first_run import READ_BY_SOMEBODY
    if (args.command not in READ_BY_SOMEBODY | {"rooms", "file", "task"} or os.environ.get("COLLAB_WORKER") == "1"
            or os.environ.get("COLLAB_BANNER") == "0"):
        return
    try:
        from . import rooms_in_use
        session = getattr(args, "session", None)
        profile = SessionProfile.load(session) if session else SessionProfile.current()
        if profile is not None and profile.is_host and (names := rooms_in_use.take(profile.dir)):
            print(warn_text(rooms_in_use.words(names)), file=sys.stderr)
    except Exception:                                         # noqa: BLE001 – a notice breaks no command
        return


#: They draw the screen, or machinery runs them, or they name an old monitor themselves. Beside them `wake deliver` and `stats --probe`, which the listener runs.
_SILENT_OF_AN_OLD_MONITOR = frozenset({"statusline", "listen", "watch", "dashboard", "demo", "check", "status"})


def _old_monitor_banner(args: argparse.Namespace, *, behind: bool = False) -> bool:
    """One line while a monitor of an older collab follows this session (`client.old_monitor`): it keeps requests and answers from the agent that trusts it. AT EVERY COMMAND,
    as the worker's line above: said once, a person's command in another window used up the word that was meant for the agent. `daemon` is among them, since `collab daemon
    start` is the first thing a guest types after the update.

    BEFORE THE COMMAND, since some never come back; and behind it where no session was known yet. AT `recv` ON THE PAGE, behind the messages: many a host shows the error
    output to nobody. ON AN EMPTY PAGE IT STAYS THERE: our own page has an agent run `recv` again until it prints nothing more, and a loop that does so never ended while an old
    monitor ran. So it does with `--json`, where each line of the output is one event. Says whether it was said; never raises."""
    if (args.command in _SILENT_OF_AN_OLD_MONITOR or args.command == "wake" and getattr(args, "action", "") == "deliver" or getattr(args, "probe", None)
            or os.environ.get("COLLAB_WORKER") == "1" or os.environ.get("COLLAB_BANNER") == "0" or args.command == "recv" and not behind
            or behind and args.command not in ("recv", "join", "resume", "start", "host")):
        return False
    try:
        session = getattr(args, "session", None)
        profile = SessionProfile.load(session) if session else SessionProfile.current()
        if profile is None or not (old := old_watchers(profile)):
            return False
        from .client import old_monitor
        page = getattr(args, "a_page", False) and not getattr(args, "json", False)
        print(c(old_monitor.for_a_command(old, old_monitor.program(short=True)), "33"), file=sys.stdout if page else sys.stderr, flush=True)
        return True
    except BrokenPipeError:
        raise
    except Exception:                                         # noqa: BLE001 – a notice breaks no command
        return False


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.typed = sys.argv[1:] if argv is None else list(argv)
    private_dirs.quiet = getattr(args, "command", None) == "statusline"
    for line in (*private_dirs.put_right_from_before(), *(() if private_dirs.quiet else private_dirs.close_files_from_before())):
        if not private_dirs.quiet:
            print(warn_text(line), file=sys.stderr)
    try:
        if not getattr(args, "command", None):
            # A person at a terminal is offered their team; a script, a pipe and an
            # agent get the overview they always got. The decision and its reasons
            # are in `launch_cli.bare`.
            from . import launch_cli
            return launch_cli.bare(print_overview, terminal=args.terminal)
        from . import first_run
        first_run.notice(args.command)
        _decisions_banner(args)
        named = _old_monitor_banner(args)
        code = int(args.func(args) or 0)
        if not named:
            _old_monitor_banner(args, behind=True)
        _rooms_made_banner(args)
        return code
    except private_dirs.AnotherUsers as exc:
        fail(str(exc))
        return 1
    except HomeSelectionError as exc:
        fail(str(exc))
        return 1
    except exclusive.UnsupportedPlatform as exc:
        # Once, here, and only for the commands that actually needed a daemon.
        # Refusing every command on such a platform would be a wall in front
        # of `collab --help` and `collab update`; refusing silently was the
        # old behaviour, and it ran two daemons.
        fail(str(exc))
        return 1
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        # WHAT IS STILL IN HAND GOES NOWHERE. Python wrote it out once more as it ended, met the same closed pipe, and `collab recv | head` ended in 120.
        with contextlib.suppress(OSError, ValueError, AttributeError):
            nowhere = os.open(os.devnull, os.O_WRONLY)
            os.dup2(nowhere, sys.stdout.fileno())
            os.close(nowhere)
        return 0


if __name__ == "__main__":
    own_python.restore()
    raise SystemExit(main())
