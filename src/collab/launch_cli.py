"""`collab` with nothing after it, `collab start` and `collab bring`.

THE BARE COMMAND SHOWS BEFORE IT STARTS. Typing `collab` in a project is the
way in, and what it does is start programs and — on a machine set up for it —
make a session reachable from the internet. Neither should be a surprise, so
the first thing it draws is the plan: which CLIs will start and where, who is
expected from elsewhere, and whether anything becomes public. Nothing has
happened until Enter.

AND IT IS ONLY INTERACTIVE FOR A PERSON AT A TERMINAL. A script, a pipe, a CI
job and — above all — an agent that ran `collab` to orient itself all get the
overview they got before, and exit 0. Every skill tells an agent that the bare
command «lists every command»; an agent that typed it and found itself inside a
full-screen dashboard, with the dashboard reading the agent's own input stream,
is the failure this module's first function exists to rule out. An agent that
WANTS a session says so: `collab start`.

This module decides and draws. It starts nothing itself: every program is
started by the station (`client.station`), the one component allowed to.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

from . import team_settings
from .private_dirs import private_folder, private_text

#: What a slot's `launch` setting becomes in the preview, in the user's words.
_ACTIONS = {"auto": "launch", "attach": "attach if running", "on_demand": "on demand",
            "disabled": "left alone"}


def bare_mode(*, stdin_tty: bool, stdout_tty: bool, agent_kind: str, enabled: bool) -> str:
    """`launch` only for a person at a terminal who has not turned it off; else `overview`.

    `agent_kind` is what `hosttool.detect` says is running this command ("" for
    none). ANY recognised agent — and `nested`, which means «an agent, we
    cannot tell which» — gets the overview. The check is on the caller and not
    only on the terminal because an agent's shell tool can hand its child a
    real pty: «is this a terminal» is then true, and the reader of that
    terminal is still a model.
    """
    if not enabled or not stdin_tty or not stdout_tty or agent_kind:
        return "overview"
    return "launch"


@dataclass(frozen=True)
class SlotPlan:
    slot: str
    agent: str
    action: str                  # launch | attach if running | on demand | left alone | you | missing: …
    program: str = ""
    starts: bool = False         # a process will be started when the plan is accepted


@dataclass(frozen=True)
class LaunchPlan:
    project: str
    directory: str
    session: str                 # "" when there is none yet
    live: bool                   # a hub for it is already running
    terminal: str                # one line: where windows will open, or why none will
    slots: tuple[SlotPlan, ...] = ()
    expected: tuple[str, ...] = ()
    public: str = ""             # "" means local only; otherwise what becomes reachable
    notes: tuple[str, ...] = field(default_factory=tuple)
    joining: bool = False        # accepting enrols THIS terminal in a session that is already running
    unsaid: str = ""             # what [t] makes it, where no record says whether it was kept local; "" where one does
    network: str = ""            # the address on which this machine's network reaches it; "" for this machine alone

    @property
    def starting(self) -> tuple[SlotPlan, ...]:
        return tuple(slot for slot in self.slots if slot.starts)


def build_plan(*, directory: Path, team: list[dict[str, Any]], profiles: Mapping[str, dict[str, Any]],
               expected: list[dict[str, str]], terminal: str, automation: bool,
               session: str = "", live: bool = False, public: str = "",
               running: Mapping[str, str] | None = None, caller_slot: str = "", joining: bool = False, unsaid: str = "", bind: str = "",
               which: Callable[[str], str | None] = shutil.which) -> LaunchPlan:
    """What accepting would do, worked out without doing any of it.

    `bind` is the address that the session is, or will be, on.

    `running` maps a slot to the participant already filling it, so a second
    `collab` in a live session plans to start NOTHING for those — attaching
    twice must not spawn duplicates. `caller_slot` is the slot the calling
    agent was matched to (`collab start` from inside an agent).

    A missing program is reported on its slot and never substituted: «codex is
    not installed, so I started claude» is a different team from the one the
    user configured, and one they did not ask for.
    """
    running = running or {}
    slots, notes = [], []
    for slot in team:
        name, agent = slot["slot"], slot["agent"]
        try:
            profile = team_settings.profile_for(slot, dict(profiles))
        except KeyError as error:
            slots.append(SlotPlan(name, agent, f"missing: {error.args[0]}"))
            continue
        program = profile["argv"][0]
        if name == caller_slot:
            slots.append(SlotPlan(name, agent, "you", program))
        elif name in running:
            slots.append(SlotPlan(name, agent, f"running as {running[name]}", program))
        elif team_settings.launch_of(slot) != "auto":
            slots.append(SlotPlan(name, agent, _ACTIONS[team_settings.launch_of(slot)], program))
        elif not which(program):
            slots.append(SlotPlan(name, agent, f"missing: {program} not on PATH", program))
        elif not automation:
            # No window can be opened for it here. Said on the slot, with the
            # way to do it by hand in the notes — never a silent skip, and
            # never a quiet switch to some other terminal that could.
            slots.append(SlotPlan(name, agent, "start it yourself (no window automation here)", program))
        else:
            slots.append(SlotPlan(name, agent, "launch", program, starts=True))
    if team and not automation:
        notes.append("open a terminal for each agent, start its CLI there and run `collab join`")
    if not team:
        notes.append("no team configured – `collab config team` sets one; `collab host` starts a session without one")
    return LaunchPlan(
        project=directory.name or str(directory), directory=str(directory), session=session,
        live=live, terminal=terminal, slots=tuple(slots),
        expected=tuple(entry["name"] + (f" ({entry['machine']})" if entry.get("machine") else "")
                       for entry in expected),
        public=public, notes=tuple(notes), joining=joining, unsaid=unsaid, network=_open_to(bind))


def _open_to(bind: str) -> str:
    """`bind` where others on this machine's network can come in by it; "" for an address of this machine alone, and for none."""
    import ipaddress
    try:
        return "" if ipaddress.ip_address(bind.split("%")[0]).is_loopback else bind
    except ValueError:
        return "" if bind in ("", "localhost") else bind


def render_preview(plan: LaunchPlan, *, home: str | None = None) -> str:
    """The plan as the user reads it. Plain text: it is also what a test reads."""
    home = home if home is not None else os.path.expanduser("~")
    where = plan.directory
    if home and (where == home or where.startswith(home + os.sep)):
        where = "~" + where[len(home):]
    state = (f"session {plan.session} is running" if plan.live else
             f"session {plan.session} is saved, not running" if plan.session else "no session yet")
    lines = [f"collab · {plan.project} · {state}", f"  {plan.terminal}"]
    if plan.slots:
        lines.append("  Your team:")
        wide = max(len(slot.slot) for slot in plan.slots)
        for slot in plan.slots:
            lines.append(f"    {slot.slot:<{wide}}  {slot.agent:<12} {where}   {slot.action}")
    if plan.expected:
        lines.append("  Expected to join:  " + ", ".join(plan.expected) + "  – not yet connected")
    # THE ONE LINE THAT IS NEVER OMITTED. «Local only» is said as plainly as
    # «public», so its absence can never be read as either.
    # AND WHERE IT IS OPEN TO ONE'S NETWORK, that is said: «stays on this machine» stood over an Enter that opened 0.0.0.0.
    none = f"none – but open to your network, on {plan.network}" if plan.network else "none – this session stays on this machine"
    if plan.live:
        lines.append("  Public access:     " + ("already reachable from outside this machine through " + plan.public
                                                if plan.public else none))
    elif plan.unsaid:
        # From before 2.2.0. Drawn as public, Enter answered for the person what `collab host` asks (cmd_host).
        lines.append("  Public access:     not on record – the session is from before collab 2.2.0; [t] chooses, "
                     "and without it nothing is started")
    else:
        lines.append("  Public access:     " + (plan.public + " – this makes the session reachable" if plan.public else none))
    for note in plan.notes:
        lines.append(f"  Note: {note}")
    if plan.joining:
        lines.append("  You are not in this session yet: Enter joins it from this terminal as a new participant")
    count = len(plan.starting)
    doing = [f"start {count} agent" + ("s" if count != 1 else "")] if count else []
    doing = (["join the session"] if plan.joining else []) + doing
    # The tunnel key is offered only when this command is about to host: for a
    # session that is already running it would be a key that does nothing.
    toggle = "" if plan.live else f"   [t] {plan.unsaid or ('no tunnel' if plan.public else 'tunnel')}"
    lines.append(f"  [Enter] {' and '.join(doing) if doing else 'open the dashboard'}{toggle}   [q] quit"
                 # Of a session that runs, with nothing left to start, it was said under a list of running agents.
                 + ("            nothing has started" if doing or not plan.live else ""))
    return "\n".join(lines)


def being_started(plan: LaunchPlan) -> str:
    """What Enter has begun, for the line that takes the place of the keys; "" where there is only a screen to open."""
    first = "joining the session" if plan.joining else "" if plan.live else "starting the session"
    names = [slot.slot for slot in plan.starting]
    then = (", ".join(names[:-1]) + " and " if len(names) > 1 else "") + names[-1] if names else ""
    said = f"{first}, then {then}" if first and then else first or then and f"starting {then}"
    return f"  {said[0].upper()}{said[1:]} …" if said else ""


def _say_what_begins(plan: LaunchPlan, out: Callable[[str], None]) -> None:
    """AT ONCE, IN PLACE OF THE KEYS. The plan stood there with «nothing has started» until the session was up – 32 and 52 seconds on a
    new person's machine with a slow disk (2026-12-27) – so nobody could tell that Enter had been taken. Where this is no terminal, or
    the row with the keys cannot be found again by its height, the line goes under it."""
    line = being_started(plan)
    if not line:
        return
    if out is print and sys.stdout.isatty() and os.environ.get("TERM", "dumb") != "dumb":
        keys = render_preview(plan).splitlines()[-1]
        rows = 1 + -(-len(keys) // max(1, shutil.get_terminal_size().columns))         # the row where Enter was typed, and that of the keys
        out(f"\x1b[{rows}A\x1b[J{line}")
        sys.stdout.flush()
    else:
        out(line)


def read_choice(prompt: Callable[[str], str] = input) -> str:
    """One line from the person: Enter accepts, `t` toggles the tunnel, anything else quits.

    «Anything else quits» is deliberate. The accepting key starts programs; a
    stray keypress, a pasted line or an EOF must land on the side that does
    nothing.
    """
    try:
        answer = prompt("").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return "quit"
    return {"": "start", "t": "tunnel"}.get(answer, "quit")


def stdio_is_a_terminal() -> tuple[bool, bool]:
    try:
        return sys.stdin.isatty(), sys.stdout.isatty()
    except (AttributeError, ValueError):   # a closed or replaced stream is not a terminal
        return False, False


# --------------------------------------------------------------------------
# The interactive entry. Everything above is pure; everything below acts.
# --------------------------------------------------------------------------

def bare(overview: Callable[[], None], *, terminal: str = "") -> int:
    """`collab` with no arguments: the launcher for a person, the overview for everybody else."""
    from . import hosttool, runtime_settings

    stdin_tty, stdout_tty = stdio_is_a_terminal()
    mode = bare_mode(stdin_tty=stdin_tty, stdout_tty=stdout_tty, agent_kind=hosttool.detect(),
                     enabled=bool(runtime_settings.get("launch_on_bare_command")))
    if mode == "overview":
        overview()
        return 0
    return run_bare(overview, terminal=terminal)


def terminal_line(setting: str) -> tuple[str, bool, Any]:
    """(what to tell the user, whether windows can be opened, the detected context).

    Detection lives in `client.terminal_context`; this only words its verdict.
    It runs HERE, in the foreground command, and never in the station: a
    detached process has no terminal and no pane above it, so it could only
    ever conclude «conflict». The verdict is handed to the station as data.

    A VERDICT THAT SAYS STOP IS RAISED, not softened into «in place». `stop`
    means the signals disagree — `TMUX` set and no such pane, or an override
    naming a terminal that cannot be proven — and opening the dashboard here
    anyway would be guessing which of two terminals the user meant.

    A detector that cannot be imported or that raises is reported as «no
    automation» — the launcher then offers the same-terminal path — because the
    alternative is a traceback as the first thing a new user sees.
    """
    try:
        from .client import terminal_context
        found = terminal_context.decide(None if setting == "auto" else setting)
    except Exception as error:   # noqa: BLE001 - any failure here means «open nothing»
        return f"Dashboard opens here (terminal not detected: {type(error).__name__})", False, None
    if found.stop:
        raise TerminalUnclear(found.reason)
    if found.backend == "none" or not found.automation:
        return f"Dashboard opens here ({found.reason})", False, found
    # HOW IT WAS PROVEN IS NOT THE PERSON'S BUSINESS where it was: «(tmux pane %0 on /tmp/tmux-1977/demo verified …)».
    return f"Agent windows open in {found.backend}", True, found


class TerminalUnclear(RuntimeError):
    """The terminal could not be identified without guessing. The message says why."""


def public_line(*, no_tunnel: bool, saved_no_tunnel: bool, which: Callable[[str], str | None] = shutil.which) -> str:
    """What `collab host` would publish, said before it does. "" means nothing.

    The same three inputs `cmd_host` reads, in the same order: an explicit «no»
    now, a «no» recorded for this session before, then whether there is an
    ngrok to publish with at all. It reports the DEFAULT honestly rather than
    changing it — a bare `collab` and `collab host` must not disagree about
    whether a session goes public.
    """
    from . import config

    if no_tunnel or saved_no_tunnel or os.environ.get("COLLAB_NO_TUNNEL") == "1" or not which("ngrok"):
        return ""
    domain = config.ngrok_domain()
    shared = config.proxy_mode() != "off"
    return ("shared tunnel" if shared else "tunnel") + (f" on {domain}" if domain else "")


#: The file in a state home that says «a person's bare `collab` hosted this
#: session from here». It is how the same person, typing `collab` in ANOTHER
#: terminal, is recognised as that host and not enrolled a second time: a new
#: terminal has a different agent key, so nothing else connects the two.
LAUNCHER_MARK = "launcher.json"

#: How long one «find or start this repository's session» waits for another.
#: The holder may be hosting, and `collab host` waits up to 45 s for its hub
#: and then starts a daemon (20 s); ninety covers both with room. Past that the
#: holder is stuck and the waiter says so instead of starting a second session.
LAUNCH_LOCK_WAIT = 90.0


class LaunchBusy(RuntimeError):
    """Another `collab` has been starting this repository's session for too long."""


def repository_lock(wait: float | None = None):
    """One «find or start this repository's session» at a time, per machine and user.

    TWO BARE `collab` IN TWO PANES MADE TWO SESSIONS. Each looked, each found
    none, each hosted: two hubs and two stations for one project, and a team
    split across them. `collab host` cannot settle it alone — the two commands
    are different «agents» to collab (a terminal is its own identity), so each
    is entitled to a session of its own. What makes them one is the question
    this lock serialises: is there already a session for THIS repository? The
    second command waits, finds the first one's, and uses it.

    Proceeds unlocked where there is nothing to lock with, as the session
    locks do: a platform without `flock` still gets a working `collab`.
    """
    import contextlib
    import time

    from .client import workspace

    @contextlib.contextmanager
    def held():
        try:
            import fcntl
        except ImportError:
            yield
            return
        try:
            root = workspace.repository_dir(Path.cwd())
            private_folder(root)
            fd = os.open(root / "launch.lock", os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            yield
            return
        try:
            deadline = time.monotonic() + (LAUNCH_LOCK_WAIT if wait is None else wait)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise LaunchBusy("another `collab` has been starting this repository's session "
                                         f"for more than {LAUNCH_LOCK_WAIT:.0f} s; try again") from None
                    time.sleep(0.1)
                except OSError:
                    break                    # a filesystem that cannot lock
            yield
        finally:
            os.close(fd)

    return held()


def live_sessions() -> dict[str, list[dict[str, Any]]]:
    """session id → its rows, for this repository's sessions that are running on this machine."""
    from .client import workspace

    found: dict[str, list[dict[str, Any]]] = {}
    for row in workspace.find(Path.cwd()):
        if row.get("daemon") == "live":
            found.setdefault(row["session_id"], []).append(row)
    return found


def look_existing(out: Callable[[str], None], *, as_launcher: bool) -> tuple[str, Any]:
    """What re-entering this repository's running session would mean — WITHOUT doing it.

    Returns one of:
      ("none", None)        nothing is running here;
      ("many", None)        more than one session is, and they have been listed;
      ("adopt", row)        a person's bare `collab` hosted it from another terminal — the same
                            person takes that identity back (only for `as_launcher`);
      ("join", session_id)  the caller would join it as itself.

    LOOKING IS SEPARATE FROM ACTING because the launcher looks before it draws
    its plan and may act only after Enter. Joined in one function, a person
    who typed `collab`, read the plan and pressed `q` had already been enrolled
    as a new participant with a listener running — under a screen that said
    «nothing has started».

    THE MARK MUST NAME THIS SESSION. A state home outlives the session a bare
    `collab` once hosted from it; checked by existence alone, the mark would
    hand a person the host identity of whatever session that home holds now.
    """
    import json

    sessions = live_sessions()
    if not sessions:
        from .client import workspace
        for line in workspace.refused(Path.cwd()):
            out(f"collab: {line}")
        return "none", None
    if len(sessions) > 1:
        out("collab: this repository has more than one session running here:")
        for session_id, rows in sessions.items():
            out(f"  {session_id}   " + ", ".join(sorted({f"{row['name']} ({row['role']})" for row in rows})))
        out("  choose one: `collab resume <id>`, or `collab join <id> --local`")
        return "many", None
    (session_id, rows), = sessions.items()
    if as_launcher:
        for row in rows:
            if row["role"] != "host":
                continue
            try:
                marked = json.loads((Path(row["home"]) / LAUNCHER_MARK).read_text()).get("session")
            except (OSError, ValueError, AttributeError):
                continue
            if marked == session_id:
                return "adopt", row
    return "join", session_id


def enter_existing(out: Callable[[str], None], *, as_launcher: bool, typed: bool = False) -> tuple[Any, int]:
    """(profile, 0) once this process is in the repository's running session; (None, code) otherwise.

    The ACTING half of `look_existing`: it adopts the launcher's identity or
    joins through the local route. (None, 0) means there is no session to
    enter. Two running sessions are never chosen between.
    """
    from . import cli
    from .config import SessionProfile

    kind, found = look_existing(out, as_launcher=as_launcher)
    if kind == "none":
        return None, 0
    if kind == "many":
        return None, 1
    if kind == "adopt":
        os.environ["COLLAB_HOME"] = found["home"]
        return SessionProfile.current(), 0
    args = cli.build_parser().parse_args(["join", found, "--local"])
    args.at_the_plan = as_launcher or ("typed" if typed else False)              # `cli._arrival`: an agent's briefing is not for the person at the plan
    code = cli.cmd_join(args)
    return (SessionProfile.current() if not code else None), code


def run_bare(overview: Callable[[], None], *, terminal: str = "", prompt: Callable[[str], str] = input,
             out: Callable[[str], None] = print) -> int:
    """Show the plan; on Enter host if needed, ask the station for each slot, open the dashboard."""
    from . import cli, runtime_settings
    from .config import SessionProfile, resolve_name
    from .server.session import HubConfig

    team = runtime_settings.get("team")
    profiles = runtime_settings.get("launch_profiles")
    expected = runtime_settings.get("team_remote")
    profile = SessionProfile.current()
    joining = ""
    adopted = ""                 # the session a person's own earlier `collab` hosted, taken back
    if profile is None:
        # A session for this repository may already be running here with this
        # terminal not in it. LOOK, do not enter: coming back as the person
        # who started it changes nothing and is done now, so the plan can show
        # the team; JOINING enrols a participant and starts a listener, so it
        # waits for Enter like everything else.
        kind, found = look_existing(out, as_launcher=True)
        if kind == "many":
            return 1
        if kind == "adopt":
            os.environ["COLLAB_HOME"] = found["home"]
            profile = SessionProfile.current()
            adopted = found["session_id"]
        elif kind == "join":
            joining = found
    cfg = HubConfig.load(profile.session_id, profile.home) if profile is not None and profile.is_host else None
    live = bool(joining) or bool(profile is not None and (
        cfg.hub_stamp().alive() if cfg is not None else cli._is_listening(profile, cli.read_status(profile))))
    if not team and profile is None and not joining:
        # Nothing configured and nothing running: the launcher would be an
        # empty box with a prompt under it. The overview is the useful answer,
        # with the one line that says how to get from here to a team.
        overview()
        out("  no team configured – `collab config team` sets the CLIs a bare `collab` starts\n")
        return 0
    try:
        line, automation, context = terminal_line(terminal or runtime_settings.get("terminal_backend"))
    except TerminalUnclear as unclear:
        out(f"collab: {unclear}\n  nothing was started – `collab --terminal none` keeps everything in this terminal")
        return 1
    # AS IT WAS KEPT, and [t] changes it, both ways: a session on record as local could not be made public here at all.
    # OF THE SESSION THAT `collab host` WOULD BRING BACK, and that is not always this terminal's own: a guest whose
    # listener has ended has no record to be asked, and the host of one session may have had another up since. The plan
    # named the one, and Enter published the other, which was kept local.
    kept = None
    if not live:
        # THE FOLDER FIRST, by `collab host`'s own choice of it, which then stands: it names the folder in COLLAB_HOME, and
        # is not asked again. Made after Enter, where another agent has this checkout's folder, it went to one of its own,
        # and started a new session, public perhaps, where the plan had shown a saved one that was kept local. It creates nothing.
        if (code := cli._own_state_dir(cli.build_parser().parse_args(["host"]), resolve_name(None))) is not None:
            return code
        from .config import collab_home
        from .server.session import hosted_sessions, says_whether_local
        kept = next(iter(hosted_sessions(collab_home())), None)
    saved = kept.session_id if kept else ""
    no_tunnel = bool(kept and kept.no_tunnel)
    # Said by [t] alone. What this machine does by itself is no word of the person's, and is passed on as none.
    chosen = False
    silent = bool(kept) and os.environ.get("COLLAB_NO_TUNNEL") != "1" and not says_whether_local(kept)
    while True:
        public = public_line(no_tunnel=no_tunnel, saved_no_tunnel=False)
        unsaid = ("tunnel" if public else "keep it local") if silent and not chosen else ""
        plan = build_plan(
            directory=Path.cwd(), team=team, profiles=profiles, expected=expected, terminal=line,
            automation=automation, session=joining or (profile.session_id if live and profile else saved), live=live,
            # A RUNNING session's exposure is a fact, not a choice this command
            # is about to make: it is reported as it is and the tunnel key is
            # not offered, because pressing it would change nothing.
            public=(("its public address" if cfg is not None and cfg.public_url else "") if live
                    else "" if unsaid else public),
            unsaid=unsaid,
            bind=str((cfg.bind if live and cfg is not None else kept.bind if kept is not None else "") or ""),
            # WHO IS RUNNING is the station's to say, and it is asked by session
            # id — which a terminal about to join already has. Asked only of a
            # profile, a person arriving at a session drew a plan with nobody
            # in it: «start 2 agents» for two agents that were already there.
            running=_running_slots(profile if profile is not None else _Session(joining)) if live else {},
            joining=bool(joining))
        out(render_preview(plan))
        choice = read_choice(prompt)
        if choice == "quit":
            out("nothing was started")
            return 0
        if choice == "tunnel":
            # THE OTHER OF WHAT IS ON THE SCREEN. Without an ngrok a session that would be public is drawn as local, and
            # the key called «tunnel» wrote down «keep it local» for good.
            no_tunnel, chosen = unsaid == "keep it local" if unsaid else bool(public), True
            continue
        break
    _say_what_begins(plan, out)
    if adopted:
        # THE ADOPT PATH IS ASKED AGAIN TOO. Its profile was set before the
        # plan and `live` measured then, so the re-check below – which the join
        # path gets – was skipped: a session that ended while the plan was on
        # screen had its slots started against a dead hub (review L1). Asked
        # under the lock, and only «still the same running session» proceeds.
        try:
            with repository_lock():
                kind, found = look_existing(out, as_launcher=True)
        except LaunchBusy as busy:
            out(f"collab: {busy}")
            return 1
        if kind != "adopt" or found.get("session_id") != adopted:
            out("collab: that session ended while you were deciding; nothing was started. "
                "Run `collab` again to start one.")
            return 1
    elif profile is None or not live:
        try:
            with repository_lock():
                # ASKED AGAIN, UNDER THE LOCK, AND ONLY NOW ACTED ON. Between
                # the plan being drawn and Enter another terminal may have
                # started this repository's session; hosting now would make a
                # second one. This is also where a terminal that is not yet in
                # a running session joins it — after Enter, never before.
                entered = None
                if profile is None:
                    entered, code = enter_existing(out, as_launcher=True)
                    if code:
                        return code
                    profile = entered
                if joining and entered is None:
                    # The plan said «join», and joining is what was accepted.
                    # The session ended while it was on screen; hosting a new
                    # one now — perhaps a public one — is not what Enter meant.
                    out("collab: that session ended while you were deciding; nothing was started. "
                        "Run `collab` again to start one.")
                    return 1
                # ENTERED MEANS NEVER HOST. Whether this terminal's own listener
                # is up yet says nothing about whether the SESSION is — it was
                # found running a moment ago, under this lock. Asked «is my
                # listener up» straight after joining, the answer could be «not
                # yet», and the command went on to host a second session beside
                # the one it had just joined.
                if entered is None and (profile is None
                                        or not cli._is_listening(profile, cli.read_status(profile))):
                    # A FLAG ONLY WHERE [t] WAS PRESSED, and then for the session that was on the screen. `collab host`
                    # keeps a session as it was, and asks where the record does not say; `--tunnel` for whatever the
                    # screen showed took both from it. Pressed with no ngrok here it is no flag either: there is no
                    # public address, and that is no word of the person's to keep it local for good.
                    said = ["--no-tunnel"] if no_tunnel else ["--tunnel"] if plan.public else []
                    # THE ONE ON THE SCREEN, always by its id. `collab host` chooses again otherwise, after it has put right what a
                    # restart of the machine left, which makes another the most recent: Enter brought back that one, with the name
                    # and the address of the one shown, and a session kept to this machine was open to the network. The rest of
                    # where it was `collab host` reads from its record.
                    host = ["host", *(["--resume", saved] if saved else []), *(said if chosen else [])]
                    if kept is not None and kept.host_name:
                        host += ["--name", kept.host_name]
                    hosting = cli.build_parser().parse_args(host)
                    hosting.at_the_plan = True
                    code = cli.cmd_host(hosting)
                    profile = SessionProfile.current()
                    if code or profile is None:
                        out("the session did not come up; `collab status` says why")
                        return code or 1
                    _mark_launcher(profile)
        except LaunchBusy as busy:
            out(f"collab: {busy}")
            return 1
    failed = start_slots(profile, [slot.slot for slot in plan.starting], context, out=out, person=True)
    if failed:
        out(f"{failed} agent(s) did not start; the others are unaffected. `collab bring --slot NAME` retries one.")
    return open_dashboard(profile)


def open_dashboard(profile: Any) -> int:
    """The dashboard, in this terminal; the plain two-pane viewer where it cannot be drawn.

    The fallback is `collab watch` itself, which already knows how to degrade
    to plain text on a terminal curses cannot drive. Falling back is said by
    what appears, never silently swallowed into a blank screen: the reason is
    printed first.
    """
    from . import cli

    try:
        import curses

        from .client import tui
    except ImportError as error:
        print(f"the dashboard needs curses ({error}); opening the plain viewer")
        return cli.cmd_watch(cli.build_parser().parse_args(["watch"]))
    try:
        return tui.run(profile, view="dashboard")
    except curses.error as error:
        print(f"this terminal cannot draw the dashboard ({error}); opening the plain viewer")
        return cli.cmd_watch(cli.build_parser().parse_args(["watch"]))


def _mark_launcher(profile: Any) -> None:
    """Record that a person's bare `collab` hosted this session from this state home."""
    import json

    try:
        private_text(Path(profile.home) / LAUNCHER_MARK, json.dumps({"session": profile.session_id}))
    except OSError:
        # Without the mark a second terminal joins as a new participant instead
        # of taking this identity back: an extra roster row, not a second session.
        pass


@dataclass(frozen=True)
class _Session:
    """Just enough of a profile to ask a station about a session this terminal is not in yet."""

    session_id: str


def _station_slots(profile: Any) -> list[dict[str, Any]]:
    """The station's own account of its slots. [] when there is no station or it cannot answer."""
    try:
        from .client.station_ipc import StationClient
        return list(StationClient.connect(profile.session_id).status().get("slots", ()))
    except Exception:   # noqa: BLE001 - no station, or one that cannot answer, fills no slots
        return []


def _running_slots(profile: Any, slots: list[dict[str, Any]] | None = None) -> dict[str, str]:
    """slot → participant name for slots the station already fills."""
    slots = _station_slots(profile) if slots is None else slots
    return {slot["slot"]: slot.get("name") or slot["slot"] for slot in slots if slot.get("state") in FILLED}


def start_slots(profile: Any, slots: list[str], context: Any, *, brief: str = "",
                wait: float = 30.0, out: Callable[[str], None] = print, person: bool = False) -> int:
    """Ask for each slot through a recorded operation, and say what became of each. Returns failures.

    ONE OPERATION PER SLOT, COMMITTED BEFORE IT IS EXECUTED. The hub records
    the request first, so the roster's history shows who asked for what; then
    the station is handed that same operation. The id is what makes a retry
    safe: the station answers a repeated id from its journal and starts
    nothing. The local hand-over is only the fast path — the participant
    daemon forwards the same event from the feed, and the journal's single
    claim means whichever arrives second is told what the first one did.
    """
    if not slots:
        return 0
    from . import orchestration_schema as schema
    from .client.station_ipc import StationClient

    station = StationClient.ensure(profile.session_id, terminal=_as_data(context))
    asked: list[tuple[str, str, str]] = []
    for slot in slots:
        op = _with_policy(profile, {"op_id": schema.new_op_id(), "kind": "launch.request",
                                    "session": profile.session_id,
                                    "body": {"slot": slot, **({"brief": brief} if brief else {})}})
        state, said = request(profile, op, station=station)
        # WHAT IS UNDER WAY is said as it goes, once, by `follow`. «Requested» is not among that: it is what stands where
        # the station did not confirm it, and `follow` has nothing to say of such a one.
        if not person or state not in ("reserved", "started", "joined"):
            out(f"  {slot}: {said}")
        asked.append((slot, op["op_id"], state))
    # ALL REQUESTED FIRST, THEN WATCHED TOGETHER. The station answers a launch
    # at once with `reserved` and does the slow part — enrolling the agent,
    # opening its window — on its own; asking for the slots one after another
    # and waiting on each would make a team of four take four times as long to
    # appear for no reason.
    final = follow(station, {op_id: slot for slot, op_id, state in asked if state in GOING},
                   seconds=wait, out=out, words=FOR_A_PERSON if person else {})
    return sum(1 for slot, op_id, state in asked if final.get(op_id, state) not in GOING)


#: States after which nothing more will happen without somebody acting.
SETTLED = ("joined", "attached", "failed", "uncertain", "unavailable", "needs_local_action", "refused")

#: How long a person at the launcher is shown progress before the dashboard
#: opens anyway. Set against the station's own budget for one launch: a join
#: and a wait for the new agent's daemon to come up (`onboard.wait_until_live`
#: allows 20 s), plus a window. Past this the agents are still starting — the
#: dashboard shows them arrive — so waiting longer here would only delay it.
FOLLOW_SECONDS = 30.0
#: For an agent that ran `collab start`: it must get its terminal back
#: promptly, so it is told what was requested and where to look, not made to
#: watch.
FOLLOW_BRIEFLY = 3.0


#: A launch's states as the person at the plan reads them; any other is said by its own name.
FOR_A_PERSON = {"reserved": "starting", "started": "its window is open"}


def follow(station: Any, wanted: Mapping[str, str], *, seconds: float, out: Callable[[str], None] = print,
           sleep: Callable[[float], None] | None = None, clock: Callable[[], float] | None = None,
           words: Mapping[str, str] | None = None) -> dict[str, str]:
    """Print each launch's transitions until all have settled or `seconds` pass. Returns op_id → state.

    Reads the station's own account (`status()`), which is where a launch's
    progress lives; the hub's record follows it and is not asked here. A
    station that stops answering ends the watch quietly: what it was asked is
    recorded, and the dashboard shows the outcome.
    """
    import time

    sleep, clock = sleep or time.sleep, clock or time.monotonic
    seen: dict[str, str] = {}
    if not wanted:
        return seen
    deadline = clock() + seconds
    while True:
        try:
            slots = station.status().get("slots", ())
        except Exception:   # noqa: BLE001 - a station that cannot answer ends the watch, not the command
            break
        for entry in slots:
            op_id, state = entry.get("op_id"), str(entry.get("state", ""))
            if op_id in wanted and state and seen.get(op_id) != state:
                seen[op_id] = state
                detail = "".join(f" – {entry[key]}" for key in ("class", "detail") if entry.get(key))
                out(f"  {wanted[op_id]}: {(words or {}).get(state, state)}{detail}")
        if all(seen.get(op_id) in SETTLED for op_id in wanted) or clock() >= deadline:
            break
        sleep(0.5)
    waiting = [slot for op_id, slot in wanted.items() if seen.get(op_id) not in SETTLED]
    if waiting:
        out(f"  still starting: {', '.join(waiting)} – `collab who` shows each one when it joins")
    return seen


#: Accepted and not yet decided: the answer to wait a moment for.
IN_FLIGHT = ("requested", "reserved", "started", "submitted")


def _settle(profile: Any, op_id: str, label: str, out: Callable[[str], None], *,
            seconds: float | None = None, sleep: Callable[[float], None] | None = None,
            clock: Callable[[], float] | None = None) -> str:
    """Watch ONE request briefly; its last known state, or "" when the station cannot be asked.

    Asked of the request itself (`status(op_id=…)`), not read off the slots: a
    refusal always reaches the request's own record, but it is written on a
    slot only when no running agent holds that slot — so the wake of an agent
    that IS running, refused because its listener is down, shows nowhere else.
    """
    import time

    sleep, clock = sleep or time.sleep, clock or time.monotonic
    try:
        from .client.station_ipc import StationClient
        station = StationClient.connect(profile.session_id)
    except Exception:   # noqa: BLE001 - no station to ask: the first answer stands
        return ""
    deadline, last = clock() + (FOLLOW_BRIEFLY if seconds is None else seconds), ""
    while True:
        try:
            answer = station.status(op_id=op_id)
        except Exception:   # noqa: BLE001 - a station that stops answering ends the watch, not the command
            break
        state = str(answer.get("state", ""))
        if state and state != last:
            last = state
            detail = "".join(f" – {answer[key]}" for key in ("class", "detail") if answer.get(key))
            out(f"  {label}: {state}{detail}")
        if last in SETTLED or clock() >= deadline:
            break
        sleep(0.25)
    return last


#: A slot in one of these has an agent in it or on its way, so it is never
#: proposed for launch again. `reserved` belongs here as much as `joined`: a
#: launch in flight that a second `collab` offered to start again is the
#: duplicate this whole design exists to rule out. `orphaned` is a running
#: agent the station could not close; it still fills its slot.
FILLED = ("reserved", "started", "joined", "attached", "orphaned")

#: The states that mean «this is under way or done», as against a refusal or a
#: failure. `uncertain` is deliberately NOT here: it is neither, and a caller
#: that counted it as success would tell the user an agent started that may
#: not have.
GOING = ("requested", "reserved", "started", "joined", "attached", "acknowledged", "submitted")


def _as_data(context: Any) -> dict[str, Any] | None:
    """The foreground terminal verdict as the plain data the station is sent — or None.

    ONLY A TERMINAL THAT CAN BE DRIVEN IS HANDED OVER. A `collab bring` typed
    in a plain shell, outside tmux, knows only that IT has no window to offer;
    sent to the station, that verdict replaced the tmux pane the team's
    launcher had handed over, and the next launch answered «no terminal the
    station can drive» in a session whose agents were sitting in tmux windows.
    «I cannot help» is not news to a station that already has a terminal, so
    it is not sent: None leaves whatever the station holds untouched.
    """
    if context is None:
        return None
    data = context.to_dict() if hasattr(context, "to_dict") else dict(context)
    return data if data.get("automation") and not data.get("stop") else None


def _hub(profile: Any) -> Any:
    from .client.hub_client import HubClient
    from .routes import options

    return HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""),
                     state_dir=getattr(profile, "dir", None), **options(profile))


def _session_policy(profile: Any) -> dict[str, Any] | None:
    """The hub's current policy record as the station is handed it; None for a session with none."""
    from .client import station_forward

    return station_forward.session_policy(profile)


def _with_policy(profile: Any, op: dict[str, Any]) -> dict[str, Any]:
    """Stamp the session policy revision this request was decided under (S2.9, F6).

    `policy.check` compares revisions only for an operation that names one,
    so a request without it could never be told «stale_policy». The revision
    is the one the daemon's snapshot holds; a legacy session (no envelope) and
    a snapshot that cannot be read leave it out — the hub's and the station's
    own checks still apply. A retry with `--request` after the policy moved
    is a different operation under the same id, and the hub refuses it as
    such rather than running it under the newer policy.
    """
    try:
        from .client.daemon_files import DaemonPaths
        snapshot = json.loads((DaemonPaths(profile.dir).root / "snapshot.json").read_text())
    except (OSError, ValueError, AttributeError, TypeError):
        return op
    revision = snapshot.get("policy_revision") if isinstance(snapshot, dict) else None
    if (isinstance(snapshot, dict) and snapshot.get("mode") not in (None, "legacy")
            and isinstance(revision, int) and not isinstance(revision, bool) and revision >= 0):
        return {**op, "policy_revision": revision}
    return op


def _not_negotiated(profile: Any, op: dict[str, Any]) -> str:
    """Why the hub would refuse `op` for its contract version or kind, or "".

    Only what this profile was TOLD at join (S2.10); a profile that was told
    nothing is not checked, and the hub's answer is final either way.
    """
    negotiated = getattr(profile, "orchestration", None)
    if type(negotiated) is not int:
        return ""
    version = op.get("v", 1)
    if type(version) is int and version > negotiated:
        return (f"not sent: this request is operations contract {version}, and the hub agreed "
                f"{negotiated} with this client at join (version_not_negotiated) – rejoin with a "
                "collab both sides read")
    kinds = getattr(profile, "orchestration_kinds", None)
    if isinstance(kinds, list) and kinds and op.get("kind") not in kinds:
        return (f"not sent: this hub does not run {op.get('kind')} requests (it runs "
                f"{', '.join(sorted(kinds))[:200]})")
    return ""


def _send_from_outbox(profile: Any, box: Any, op_id: str) -> dict[str, Any]:
    """This command's one attempt at an op in the outbox.

    If the daemon holds it — mid-send — wait for that attempt's answer, up to
    the lease, rather than sending beside it; past that it is unanswered.
    """
    import time
    from .client import operations
    from .client.hub_client import HubError
    try:
        with _hub(profile) as client:
            outcome = operations.send(box, op_id, client)
    except HubError as error:            # the client itself could not be made: nothing was sent
        box.unanswered(op_id, may_be_recorded=False)
        return {"state": "queued", "reason": "no_answer", "error": type(error).__name__}
    deadline = time.monotonic() + operations.LEASE
    while outcome["state"] == "held" and time.monotonic() < deadline:
        time.sleep(0.2)
        row = box.get(op_id) or {"state": "unknown", "answer": {}}
        if row["state"] in operations.FINISHED:
            outcome = {"state": row["state"], **row["answer"]}
    if outcome["state"] in ("held", "unknown"):
        return {"state": "queued", "reason": "no_answer", "error": "held"}
    return outcome


def request(profile: Any, op: dict[str, Any], *, station: Any = None, terminal: Any = None,
            heard: dict[str, Any] | None = None) -> tuple[str, str]:
    """Record one operation, hand it to the station, and return (state, one line for a person).

    RECORDED FIRST. The hub's refusal is the definitive one — wrong session,
    another machine, over budget — and an operation the hub refused is never
    shown to the station at all. An operation the hub could not ANSWER is not
    refused: it is reported as unanswered with its id, and running the same
    command with `--request <id>` sends the same operation again.

    The line always ends with the operation's id, because that id is the only
    thing that makes a retry a retry. `heard`, if given, gets the hub's own
    answer: a caller that acts on the refusal's code reads it there, not out
    of the sentence.
    """
    from .client import operations
    from .client.station_ipc import StationClient, StationError, StationRefused

    tag = f"[{op['op_id']}]"
    # G7.2: the first records of this operation's thread, in this process.
    from .client.op_trace import begin_cli, hub_seq_of, submitted
    hub_seq = None
    began = begin_cli(profile, op)
    # ON DISK BEFORE IT IS SENT (S2.10). The outbox keeps the op until the hub
    # gives a definitive answer: this command makes one attempt, and this
    # participant's daemon sends it again — the same op_id — if it got none.
    # A full outbox is said, with what waits and for how long, and nothing is
    # dropped; the command exits non-zero.
    refusal = _not_negotiated(profile, op)
    if refusal:
        # Refused HERE, before it is queued: the hub would answer 409
        # `version_not_negotiated` or refuse a kind it does not run, and an op
        # in the outbox the hub will never take only waits to be refused.
        submitted(op, began, "failed", error_class="denied")
        return "refused", f"{refusal}   {tag}"
    box = operations.Outbox(profile.dir)
    try:
        row = box.enqueue(op)
    except operations.Backpressure as full:
        submitted(op, began, "failed", error_class="rate_limit")
        return "full", f"{full}   {tag}"
    except operations.OpIdReused as reused:
        # SAME ID, OTHER CONTENT, STILL QUEUED (review C18): nothing is sent
        # and nothing goes to the station — the hub would record the old op
        # while the station ran the new one.
        submitted(op, began, "failed", error_class="denied")
        return "refused", f"not run: {reused}   {tag}"
    if row["state"] == operations.FORMER_HOST and operations._same_request(row["op"], op) and box.again(op["op_id"]):
        row = {**row, "state": "queued"}        # taken by a host that had lost the session: sent, and not only asked about
    if row["state"] in operations.FINISHED:
        # `--request <id>` after the hub already answered: asked again with
        # the op as built now, so content that moved under the id is the
        # hub's to call `op_id_reused`, as it was before the outbox.
        from .client.hub_client import HubError
        try:
            with _hub(profile) as client:
                outcome = operations.ask_again(client, op)
        except HubError as error:
            outcome = {"state": "queued", "reason": "no_answer", "error": type(error).__name__}
    else:
        outcome = _send_from_outbox(profile, box, op["op_id"])
    if heard is not None:
        heard.update(outcome)
    if outcome["state"] == "recorded":
        hub_seq = hub_seq_of(outcome)
        submitted(op, began, "ok", hub_seq=hub_seq)
    elif outcome.get("code") == "expired_unanswered":
        submitted(op, began, "uncertain", error_class="network")
        # SENT, NEVER ANSWERED, NOW PAST ITS LIFETIME (F4): not «refused by
        # the hub» – the hub said nothing – and not «not run», since it may
        # have been recorded and run. Unknown, said as such; it is not sent
        # again, because a hub that never saw it would run it late.
        return "uncertain", (f"unknown – {str(outcome.get('detail') or '')[:200]}; it is not sent "
                             f"again on its own. `--request {op['op_id']}` asks the hub, and has it "
                             f"recorded now if it never arrived   {tag}")
    elif outcome["state"] == "expired" and operations.had_it(op.get("kind"), outcome):
        submitted(op, began, "uncertain", error_class="network")
        return "uncertain", f"{operations.HAD_IT}   {tag}"
    elif outcome["state"] in ("refused", "expired"):
        submitted(op, began, "failed", error_class="denied")
        code = str(outcome.get("code") or outcome["state"])
        if code == "op_id_reused" and op.get("policy_revision") is not None:
            # THE ID WAS RIGHT AND THE CONTENT MOVED UNDER IT. A request is
            # stamped with the policy revision it was decided under, so the
            # same `--request <id>` typed after the session's policy changed
            # is, to the hub, that id with other content — refused, correctly,
            # and without saying why. The likeliest reason is the one a person
            # cannot see from here, so it is said.
            return "refused", (f"not run: that id is already recorded with different content – the "
                               f"session's policy may have changed since (this request was built under "
                               f"revision {op['policy_revision']}). Make a new request, without "
                               f"--request   {tag}")
        from .server.policy import REFUSAL_CHARS
        return "refused", f"refused by the hub ({code}: {str(outcome.get('detail') or '')[:REFUSAL_CHARS]})   {tag}"
    elif outcome.get("reason") == "deferred":
        submitted(op, began, "uncertain", error_class="rate_limit")
        # NOT RECORDED, AND NOT LOST: the hub said «not now». It stays queued
        # here and this machine's listener sends it — the same op_id — when
        # the hub's wait is over.
        return "deferred", (f"not recorded yet: the hub asked to wait {outcome.get('retry_after')} s; it "
                            f"stays queued on this machine and is sent again then – `--request "
                            f"{op['op_id']}` asks how it ended")
    else:
        submitted(op, began, "uncertain", error_class="network")
        # NOT «nothing was started», AND NOT «do it again yourself». No answer
        # is not a refusal: the hub may have recorded the request and lost only
        # the reply. And since the outbox, the request is on this machine's
        # disk and the listener sends it again, under the same id, until the
        # hub gives a definite answer — so telling the person to repeat it was
        # asking them to do by hand what is already being done. What they can
        # usefully do is ASK how it ended; the same id is how.
        why = outcome.get("detail") if outcome.get("error") == "WrongSession" else ""
        return "unanswered", ((f"{why} – it stays queued " if why else
                               f"no answer from the hub ({outcome.get('error') or 'held'}) – it stays queued ") +
                              f"on this machine and the listener sends it again, under the same id, until "
                              f"the hub answers; `--request {op['op_id']}` asks how it ended (the same id "
                              f"never starts anything twice)")
    from .client.station_forward import for_this_machine
    if not for_this_machine(op):
        # RECORDED, AND NOT OURS TO START (S2.6): the hub gives it to the
        # station it is for. Handed to this machine's, as everything recorded
        # was, it is refused there (`other_machine`) – so nothing started
        # twice, but a station was begun here for nothing, and a request that
        # was under way elsewhere was called «refused».
        return "requested", f"requested   {tag}"
    try:
        # WITH THE TERMINAL THIS COMMAND IS IN. If the station is not running —
        # it crashed, or this is the first request of the session — `ensure`
        # starts it, and a station started with no terminal can neither open a
        # window nor settle a launch left uncertain against the panes that are
        # there. Only a foreground command knows its terminal, so each one
        # hands it over.
        station = station or StationClient.ensure(profile.session_id, terminal=_as_data(terminal))
        # THE SESSION'S POLICY GOES WITH IT. The station checks a request
        # again at the moment it acts — session policy, the participant's
        # consent, this machine's own limits, narrowest wins. Handed no policy
        # it takes the session for one that publishes none, so a foreground
        # request was re-checked against this machine's limits alone: a limit
        # the session had narrowed since the hub recorded the request was not
        # applied on exactly the path a person uses most.
        from .client import station_forward
        result = station_forward.execute(profile, station, op, issuer_id=profile.participant_id,
                                         session_policy=_session_policy(profile),
                                         **({"hub_seq": hub_seq} if hub_seq is not None else {}))
    except StationRefused as no:
        # AN ANSWER OF NO IS NOT SILENCE. `StationRefused` is a `StationError`,
        # so a station that answered — journal full, digest mismatch, a
        # journal it cannot write, a terminal it would not take — fell into
        # the branch below and was reported as «requested», which counts as
        # going: the command exited 0 while the daemon, handed the same
        # refusal, recorded «failed» at the hub. Two accounts of one request.
        return "refused", (f"refused by this machine's station ({getattr(no, 'kind', 'refused')}: "
                           f"{str(no)[:160]})   {tag}")
    except StationError as error:
        # The request is recorded and the daemon forwards it from the feed as
        # well, so this is «not confirmed here», not «lost».
        return "requested", (f"requested; this machine's station did not confirm it "
                             f"({getattr(error, 'kind', 'error')})   {tag}")
    state = str(result.get("state", "unknown"))
    detail = "".join(f" – {result[key]}" for key in ("class", "detail") if result.get(key))
    who = f" as {result['name']}" if result.get("name") else ""
    if result.get("already_running"):
        # NOT «joined», which reads as a launch that worked. Nobody was
        # started, and the station gives a launch's brief only to an agent
        # that launch caused — so a brief on this request went to nobody, and
        # saying so is what stops a person waiting for an answer to it.
        reach = result.get("name") or op.get("body", {}).get("slot") or "them"
        note = (f"; the brief was not delivered – `collab bring --to {reach} \"…\"` gives it to them"
                if op.get("body", {}).get("brief") else "")
        return state, f"already running{who}{note}   {tag}"
    return state, f"{state}{who}{detail}   {tag}"


# --------------------------------------------------------------------------
# `collab start` and `collab bring`: the explicit forms, for agents and scripts.
# --------------------------------------------------------------------------

def _terminal_or_none(setting: str, out: Callable[[str], None]) -> tuple[str, bool, Any]:
    try:
        return terminal_line(setting)
    except TerminalUnclear as unclear:
        # An agent asking for a session must still get one. The windows are
        # what cannot be opened safely, so they are what is given up — said.
        return f"No windows will be opened ({unclear})", False, None


def cmd_start(args: Any, *, out: Callable[[str], None] = print) -> int:
    """Start (or find) this repository's session from wherever the caller is, and say one line.

    Made for an agent told «start a Collab session»: it never opens a
    dashboard, never reads the caller's input, and returns promptly. The caller
    keeps its own process and conversation and becomes ONE participant —
    matched to a team slot of its kind before anything else is launched, so
    that slot is not then filled a second time by a fresh process. Run again,
    it finds the same session, the same membership and the same listener, and
    says `already running`.
    """
    from . import cli, hosttool, runtime_settings
    from .config import SessionProfile

    profile = SessionProfile.current()
    live = bool(profile is not None and cli._is_listening(profile, cli.read_status(profile)))
    already = live
    if not live:
        try:
            with repository_lock():
                # An agent told «start a session» while one is already running
                # for this repository joins THAT one, as itself. A second
                # session beside it is not what anybody meant.
                typed = cli._a_person_types()
                joined, code = enter_existing(out, as_launcher=False, typed=typed) if profile is None else (None, 0)
                if code:
                    return code
                if joined is not None:
                    profile, already = joined, True
                else:
                    host = ["host", "--no-update-check"] + (
                        ["--no-tunnel"] if getattr(args, "no_tunnel", False) else [])
                    hosting = cli.build_parser().parse_args(host)
                    hosting.at_the_plan = "typed" if typed else False
                    code = cli.cmd_host(hosting)
                    profile = SessionProfile.current()
                    if profile is None or (code and not cli._is_listening(profile, cli.read_status(profile))):
                        out("collab: the session did not start; `collab status` says why. "
                            "Nothing else was started.")
                        return code or 1
        except LaunchBusy as busy:
            out(f"collab: {busy}")
            return 1
    # AN AGENT REPLACED IN ITS OWN PANE IS RE-ARMED HERE, because this is the
    # command the new agent runs. The wake stayed armed on the pid of the agent
    # that had gone, so the replacement could never be typed into at all –
    # every wake was refused by the pid guard – and its thread record moved to
    # a generation that named the dead process (the whole-loop acceptance runs
    # found both). The binding module decides whether to: only when the armed
    # pane's process has exited, the caller is in that pane and inside the new
    # process's tree. It answers a sentence to say – at EVERY start while the
    # wake stays unarmed, so the next agent in that pane is told too – or
    # nothing; a failure there must never stop a start.
    try:
        from .client.thread_binding import rearm_if_replaced
        if said := rearm_if_replaced(profile):
            out(f"collab: {said}")
    except Exception as fault:                               # noqa: BLE001
        # Said, not swallowed (it was, at first): an agent whose wake could
        # not be checked may be one that no message will ever reach, and the
        # person starting it is the only one who can do anything about it.
        out(f"collab: could not check whether this agent replaced another in its pane "
            f"({type(fault).__name__}); if messages do not reach it, `collab wake set` re-arms it")
    try:
        from .client.thread_binding import what_waits
        if said := what_waits(profile):
            out(f"collab: {said}")
    except Exception:                                        # noqa: BLE001 – a start goes on without this line
        pass
    kind = hosttool.detect()
    team = runtime_settings.get("team")
    line, automation, context = _terminal_or_none(
        getattr(args, "terminal", "") or runtime_settings.get("terminal_backend"), out)
    slots = _station_slots(profile)
    running = _running_slots(profile, slots)
    # THE SLOT THIS AGENT ALREADY HOLDS COMES FIRST. A second `collab start`
    # found its own slot among the filled ones, skipped it as taken, and was
    # matched to the NEXT free slot of its kind — so one agent held two slots
    # and the second was never launched for anybody. A slot whose participant
    # is the caller is the caller's; nothing is matched and nothing adopted.
    held = next((slot["slot"] for slot in slots
                 if slot.get("participant_id") == profile.participant_id and slot.get("state") in FILLED), "")
    notes = []
    if held:
        mine = {"slot": held}
    else:
        mine = team_settings.match_slot(team, kind, frozenset(running)) if kind and kind != "nested" else None
        if mine is not None:
            notes.append(_adopt(profile, mine["slot"], context))
    plan = build_plan(directory=Path.cwd(), team=team, profiles=runtime_settings.get("launch_profiles"),
                      expected=[], terminal=line, automation=automation, session=getattr(profile, "session_id", ""),
                      live=True, running=running, caller_slot=mine["slot"] if mine else "")
    failed = start_slots(profile, [slot.slot for slot in plan.starting], context,
                         wait=FOLLOW_BRIEFLY, out=out)
    brought = ""
    if getattr(args, "bring", None):
        state, said = bring_new(profile, args.bring, request_id=getattr(args, "request", "") or "",
                                slot=getattr(args, "slot", "") or "", agent=getattr(args, "agent", "") or "",
                                team=team, running=running, caller_slot=mine["slot"] if mine else "",
                                terminal=context)
        brought = f" · teammate {said}"
        failed += state not in GOING
    listening = hosttool.route(kind) or "collab listen"
    out(f"session {profile.session_id} · {'already running · ' if already else ''}you are {profile.name}"
        f"{' in slot ' + mine['slot'] if mine else ''} · listening via {listening}{brought}")
    # WHAT ITS USER CALLS IT, so that it answers to the name. Said only where
    # this machine's own files make it the user's orchestrator (`who_speaks`).
    try:
        from .client import orchestrator_name
        from .protocol import scrub
        if own := scrub(orchestrator_name.called(profile).get(profile.participant_id, "")):
            notes = [*notes, f"your user calls you {own}"]
    except Exception:                                         # noqa: BLE001 – a name never stops a start
        pass
    for note in notes + ([f"{line}"] if plan.starting or brought else []):
        if note:
            out(f"  {note}")
    if failed:
        out(f"  {failed} request(s) did not go through; the session and your membership are unaffected.")
    return 1 if failed else 0


def _adopt(profile: Any, slot: str, context: Any) -> str:
    """Tell the station the caller fills this slot. Returns a note for the person, or ""."""
    from . import owner
    from .client.station_ipc import StationClient, StationError

    stamp = owner.current()
    try:
        StationClient.ensure(profile.session_id, terminal=_as_data(context)).adopt(
            slot, profile.participant_id, stamp.encode() if stamp is not None else "",
            name=str(getattr(profile, "name", "") or ""))      # so a later plan shows who holds it
    except StationError as error:
        # Said, not swallowed: an unrecorded adoption means a later `collab`
        # could plan to launch this slot again beside the agent that fills it.
        return (f"slot {slot} could not be marked as yours ({getattr(error, 'kind', 'error')}); "
                "do not start the team from another terminal until `collab start` says it is")
    return ""


def bring_new(profile: Any, brief: str, *, request_id: str = "", slot: str = "", agent: str = "",
              team: list[dict[str, Any]], running: Mapping[str, str], caller_slot: str = "",
              terminal: Any = None) -> tuple[str, str]:
    """«Bring in another agent»: a NEW, distinct participant, with the brief as a temporary goal.

    Which program that is must be decidable WITHOUT GUESSING: a named `--slot`,
    else an `--agent` kind, else the single free slot waiting `on_demand`. Two
    candidates and no choice is a refusal that names them — the launcher asks
    the caller, it does not pick. The brief describes work, not a role: a slot
    used for a review is free for anything afterwards.
    """
    from . import orchestration_schema as schema

    body: dict[str, Any] = {"brief": brief} if brief else {}
    if slot:
        if slot == caller_slot or slot in running:
            return "refused", f"slot {slot} is already filled; `collab bring --wake` reaches an agent that is here"
        if all(entry["slot"] != slot for entry in team):
            return "refused", f"no slot called {slot} in `collab config team`"
        body["slot"] = slot
    elif agent:
        body["agent_kind"] = agent
    else:
        free = [entry["slot"] for entry in team
                if team_settings.launch_of(entry) == "on_demand" and entry["slot"] not in running and entry["slot"] != caller_slot]
        if len(free) != 1:
            return "refused", ("say which: " + (", ".join(f"--slot {name}" for name in free) if free
                               else "--agent KIND (no slot is waiting on demand)"))
        body["slot"] = free[0]
    op = _with_policy(profile, {"op_id": request_id or schema.new_op_id(), "kind": "launch.request",
                                "session": profile.session_id, "body": body})
    try:
        schema.validate(op)
    except schema.Invalid as invalid:
        return "refused", f"not a request collab can send ({invalid})"
    return request(profile, op, terminal=terminal)


def cmd_bring(args: Any, *, out: Callable[[str], None] = print) -> int:
    """Four different asks that sound alike, kept apart by how they are spelled.

    `collab bring --wake NAME`  an agent that is ALREADY here; no new participant.
    `collab bring --to NAME …`  a brief for a teammate already here; no launch.
    `collab bring …`            a NEW participant, with the text as its brief.
    `collab bring --on NAME …`  the same, on the machine NAME is on (`bring_on`).
    """
    from . import cli, orchestration_schema as schema, runtime_settings

    wake, to, on = getattr(args, "wake", "") or "", getattr(args, "to", "") or "", getattr(args, "on", None)
    if back := getattr(args, "take_back", "") or "":
        if on is not None or wake or to or any(getattr(args, k, None) for k in ("text", "slot", "agent", "request")):
            out("collab: --take-back goes alone, with the id of a request you made with --on")
            return 2
        from . import bring_on
        return bring_on.take_back(cli._require_own_profile(args), back, out=out)
    if on is not None and (wake or to or not on.strip()):
        # AN EMPTY NAME IS NOT «HERE»: `--on "$WHO"` with nothing in it would
        # have started the agent on this machine and these accounts.
        out("collab: --on needs a member's name" if not on.strip() else
            "collab: --on asks for a NEW agent on another member's machine; --wake and --to already reach a member "
            "wherever they are. Give one of the three")
        return 2
    profile = cli._require_own_profile(args)
    brief = " ".join(getattr(args, "text", None) or []).strip()
    request_id = getattr(args, "request", "") or ""
    if on is not None:
        from . import bring_on
        there = bring_on.run(profile, on.strip(), brief=brief, slot=getattr(args, "slot", "") or "",
                             agent=getattr(args, "agent", "") or "", request_id=request_id,
                             out=None if out is print else out)
        if there is not None:
            return there
    _line, _automation, context = _terminal_or_none(runtime_settings.get("terminal_backend"), out)
    if wake or to:
        name = wake or to
        if to and not brief:
            out("collab: --to needs the brief as text")
            return 1
        # THE ID FIRST, because the brief is keyed by it. `--to` is two steps —
        # the brief as a direct message, then a wake so somebody reads it —
        # and a person told «repeat the SAME request with --request <id>» runs
        # both again. Keyed by the request, the hub records the brief once
        # however often it is sent (the delivery key it already honours for
        # worker replies); unkeyed, every retry was the same brief again.
        op_id = request_id or schema.new_op_id()
        from .client.hub_client import HubError
        from .client.intake import whom
        try:
            with _hub(profile) as client:
                try:
                    target = client.resolve_recipient(name)
                except HubError as error:
                    out(f"collab: {whom(name, error)[:500]}")
                    return 1
                if to:
                    from .protocol import Envelope
                    client.send(Envelope(kind="chat", text=brief, to=name, to_id=target,
                                         body={"collab_expected_recipient_id": target,
                                               "collab_worker_delivery": f"brief:{op_id}"}))
        except Exception as error:   # noqa: BLE001 - whatever stopped it, the person needs the reason
            # WHOLE, as far as our own reasons go: at 200 characters the end was lost, and that is where «nothing was sent» stands.
            out(f"collab: {name}: {str(error)[:600]}")
            return 1
        op = _with_policy(profile, {"op_id": op_id, "kind": "wake.request",
                                    "session": profile.session_id, "target": {"participant": target},
                                    "body": {"reason": "direct" if to else "human",
                                             **({"brief": brief} if brief and wake else {})}})
        state, said = request(profile, op, terminal=context)
        if to:
            # Two outcomes, said separately: the brief IS with them whatever
            # became of the wake, and calling the whole thing failed would
            # invite sending it again.
            out(f"{name}: brief delivered; wake {said}")
        else:
            out(f"{name}: {said}")
        if state in IN_FLIGHT:
            # «reserved» IS NOT AN ANSWER TO «DID IT WAKE». The daemon forwards
            # the same request from the feed, and when it reaches the station
            # first this command is told only that the request is in hand —
            # and printed that, exit 0, for a wake the station refused a moment
            # later («its profile does not allow an unattended start»). So a
            # request still in flight is watched, briefly, to where it settles.
            state = _settle(profile, op_id, name, out) or state
        return 0 if state in GOING else 1
    state, said = bring_new(profile, brief, request_id=request_id, slot=getattr(args, "slot", "") or "",
                            agent=getattr(args, "agent", "") or "", team=runtime_settings.get("team"),
                            running=_running_slots(profile), terminal=context)
    out(f"teammate: {said}")
    return 0 if state in GOING else 1
