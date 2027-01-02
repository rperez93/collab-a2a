"""The status line segment.

Correctness rule for this module: it reads one local file and nothing else.
Claude Code cancels an in-flight status line script when the next update
triggers, so a segment that touched the network could stall the whole line.
"""

from __future__ import annotations

import contextlib
import json
import os
import select
import sys
import time
from pathlib import Path
from typing import Any

# NO `__version__` RE-EXPORT. One sat here saying it was «how the status
# line's own tests stamp the version», and no test ever did: every one of them
# imports it from `collab` directly. A re-export kept for a reader that does
# not exist is a claim about the code that is simply untrue.
from .. import batch as batch_progress
from ..columns import width as _columns
from ..config import HomeSelectionError, SessionProfile, claimed_home, process_owned_home, statusline_settings
from ..protocol import scrub
# FROM daemon_files, NOT FROM daemon. The five names below read a pid file and
# `status.json`; `client.daemon` also holds the async Daemon, and importing it
# for these cost 89 of this module's 115 ms cold start in httpx, websockets,
# ssl and asyncio — the network stack the rule at the top of this file forbids
# touching, paid on every prompt the host rendered. See daemon_files.
from ..client.daemon_files import effective_state, is_running, read_status
from ..client.statusbar import (_counted, daemon_note, hub_note,
                                state_dir_label, who as _who)
from ..private_dirs import private_text

RESET = "\033[0m"
COLORS = {
    "live": "\033[32m",         # green
    "reconnecting": "\033[33m", # yellow
    "offline": "\033[31m",      # red
    "dim": "\033[2m",
    "label": "\033[36m",        # cyan
}

GLYPHS = {"live": "●", "reconnecting": "◐", "offline": "○"}

#: Why the line is empty, when it is. Four ways to draw nothing, told apart by
#: name — `--json` reports whichever it was, and «my status line vanished» is
#: otherwise a question with four answers and no way to choose between them.
NO_PROFILE = "no-profile"       # no session in this checkout at all
NO_DAEMON = "no-daemon"         # a session, and nothing running behind it
NO_STATUS = "no-status"         # a daemon, and a status file saying nothing
ERROR = "error"                 # something raised; `main` swallows everything
KEPT = "kept-last-line"         # none of the above was drawable, so the last

#: Where the last line that WAS drawable is kept, beside the daemon's own files.
LAST_LINE_FILE = "statusline-last.json"

#: How long that line may stand in for one that could not be built.
#:
#: This is a flicker guard and nothing more. The status line is re-rendered on
#: every prompt, and the three blanking causes above are momentary far more
#: often than they are permanent: `status.json` is replaced by an atomic
#: rename, `is_running` asks a lock that a restarting daemon holds for a
#: fraction of a second, and a sandboxed process can fail to read either.
#: Every one of those blanked the whole segment for a redraw, and a segment
#: that disappears and comes back reads as broken.
#:
#: Sixty seconds because a genuinely dead session must still disappear, and
#: quickly enough that nobody acts on it. Nothing is appended to a kept line —
#: no «(stale)», no age — because it is the last thing that was true and
#: annotating it would make it a different claim.
KEEP_LAST_FOR = 60.0


def _use_color() -> bool:
    return not os.environ.get("NO_COLOR")


def _paint(text: str, color: str) -> str:
    if not _use_color():
        return text
    return f"{COLORS.get(color, '')}{text}{RESET}"


#: The judgement now lives beside the file it distrusts, in client.daemon_files, so
#: that everything reading `status.json` reaches the same verdict. It was here
#: alone, and `collab status` printed the raw field instead: the status line
#: dropped a dead session correctly while the command called it live.
_effective_state = effective_state


def stash_agent_stats(raw: str, cwd: Path | None) -> None:
    """Save the usage figures the host agent handed us, for the daemon to share.

    The status line must never touch the network, and the daemon must never
    guess at the agent's internals — so the two meet through a file.

    Only Claude Code and Antigravity hand a status line this payload today.
    Any other agent reports with `collab stats --report`, which lands in the
    same place through the same normaliser.

    A WHOLE PICTURE EACH TIME. The payload is everything the tool knows about
    itself right now, so a payload with no rate-limit block means the tool
    has stopped seeing its quota — and the file says so, as `quotas: {}`,
    which the hub reads as a clearing. Left out, the old windows would stay
    on everybody's roster until the session ended. See `stats.whole_picture`.
    """
    if not raw.strip():
        return
    from ..stats import normalise, whole_picture, write_stats

    asked: list[Any] = []

    def mine() -> Any:
        """Whose this is, asked once: a home that does not answer costs its time at each asking."""
        if not asked:
            asked.append(_own_profile(cwd, raw))
        return asked[0]

    # WHERE THIS SESSION IS RECORDED, for the daemon on this machine alone
    # (`native_goal`), and whether or not there are figures beside it: a fresh
    # session has none. Never at the figures' expense, nor at the line's.
    with contextlib.suppress(Exception):
        if '"transcript_path"' in raw and (own := mine()) is not None:
            from ..client.native_goal import remember
            remember(own, raw)

    figures = normalise(raw)
    if not figures:
        return

    try:
        profile = mine()
        if profile is None:
            # NO PROOF, NO WRITE — WHATEVER THE COUNT OF CLAIMS. «One claim in
            # the repo, so it must be ours» was tried here and is wrong: an
            # agent's own lock is taken only AFTER its join returns, so while
            # B is joining the repository holds exactly one claim, A's, and
            # B's status line — unable to prove its directory in that window
            # from a sandbox, after a restart, or from another terminal —
            # wrote B's usage into A's file. Stamped with A's own owner, A's
            # `read_stats` accepted it, and A's daemon published B's spend as
            # A's on the next heartbeat: the leak `_own_profile` exists to
            # stop, and one `resolve_home` records having reverted before.
            # A wrong attribution is silent; an unattributed one is reported,
            # which is what the marker and `collab check` are for.
            from ..stats import leave_unattributed
            leave_unattributed(cwd, figures, [str(h) for h in _claims(cwd)])
            return
        write_stats(profile, whole_picture(figures))
    except (OSError, ValueError, HomeSelectionError):
        # WHOSE THEY ARE COULD NOT BE TOLD JUST NOW, since a process above did not say in time what it is: nobody's then, and the
        # next prompt brings them again. A command stops there and says so; under a prompt it was a traceback in the line's place.
        pass


def _antigravity_payload(raw: str) -> tuple[bool, str]:
    """(is_antigravity, conversation_id) from a statusLine JSON payload."""
    if not raw:
        return False, ""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return False, ""
    if not isinstance(data, dict) or data.get("product") != "antigravity":
        return False, ""
    return True, str(data.get("conversation_id") or data.get("session_id") or "").strip()


def _conversation_owned_home(conv_id: str, cwd: Path | None) -> Path | None:
    """Resolve an Antigravity conversation's namespace when the hook runs
    without ANTIGRAVITY_CONVERSATION_ID in its env — accepted ONLY when our
    own process tree proves strict ownership of its lock (never merely a
    shared distant ancestor like tmux/zsh) and the match is unique."""
    import hashlib
    from .. import lockfile, owner
    from ..client.exclusive import decode
    from ..config import COLLAB_DIRNAME, workspace_home
    key = hashlib.sha256(f"ANTIGRAVITY_CONVERSATION_ID:{conv_id}".encode()).hexdigest()
    ns = workspace_home(cwd) / "agents" / key
    chain = lockfile.ancestry()
    who = owner.current()
    matches: list[Path] = []
    for home in (ns / COLLAB_DIRNAME, *sorted(p for p in ns.glob(f"{COLLAB_DIRNAME}-*") if p.is_dir())):
        lock = lockfile.read(home)
        if lock is None or not lock.held:
            continue
        if lock.owned_by(chain) or decode(lock.owner).same_as(who):
            matches.append(home)
    return matches[0] if len(matches) == 1 else None


def _own_profile(cwd: Path | None, raw: str = "") -> SessionProfile | None:
    """The session THIS agent owns, or nothing at all.

    `SessionProfile.current` answers with the repo's default directory when it
    cannot tell the agents apart, which is the right answer for a command —
    something has to be shown — and the wrong one here. Two agents in a repo,
    one of them a Claude Code with a status line: every prompt, the status line
    wrote its cost and quota into whichever directory that fallback landed on,
    and the daemon living there published them as its own. The other agent's
    roster line then showed this agent's spend, its model and its remaining
    quota — figures a collaborator uses to decide who takes the next task.

    A directory nobody can prove is ours gets nothing written to it.
    """
    if override := os.environ.get("COLLAB_HOME"):
        return _profile_in(Path(override))
    is_agy, conv_id = _antigravity_payload(raw)
    if is_agy:
        env_conv = (os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
        if env_conv:
            # If the payload names a DIFFERENT conversation than the inherited
            # environment variable, refuse rather than writing into the wrong one.
            if conv_id and conv_id != env_conv:
                return None
            home = claimed_home(cwd)
        elif conv_id:
            # An Antigravity payload names its exact conversation: never fall
            # back to `process_owned_home`, which could attribute a non-collab
            # conversation's metrics to a sibling conversation in the same `agy`
            # process.
            home = _conversation_owned_home(conv_id, cwd)
        else:
            # Antigravity payload with no conversation id cannot disambiguate
            # siblings hosted by the same `agy` process.
            home = None
    else:
        home = claimed_home(cwd) or process_owned_home(cwd)
    if home is None:
        return None
    return _profile_in(Path(home))


def _claims(cwd: Path | None) -> list[Path]:
    """Every directory in this repo with a session claim in it.

    A claim on record, whether or not its processes can be seen: liveness is
    judged by signalling pids, and from inside a sandbox every other process
    reads as dead. The record is what survives that.
    """
    from .. import lockfile
    from ..config import candidate_homes

    return [home for home in candidate_homes(cwd) if lockfile.read(home) is not None]


def _profile_in(home: Path) -> SessionProfile | None:
    pointer = Path(home) / "current"
    try:
        session_id = pointer.read_text().strip()
    except OSError:
        return None
    if not session_id:
        return None
    return SessionProfile.load_from(Path(home) / "sessions" / session_id)


def cwd_from_session_json(raw: str) -> Path | None:
    """Pull the working directory out of Claude Code's status line payload.

    State is indexed by repository and agent identity; the hook's cwd is not
    guaranteed to be the session's, so take the workspace from its JSON.
    """
    if not raw or not raw.strip():
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    workspace = data.get("workspace") or {}
    for candidate in (workspace.get("current_dir"), data.get("cwd"),
                      workspace.get("project_dir")):
        if candidate:
            path = Path(str(candidate))
            if path.is_dir():
                return path
    return None


def render(status: dict[str, Any] | None = None, *, width: int | None = None,
           cwd: Path | None = None) -> str:
    """Build the segment.  Returns '' when there is nothing worth showing."""
    return reasoned(status, width=width, cwd=cwd)[0]


#: Columns of a tmux client from which on its bar may have the whole line: that is some 89 of them, tmux's own clock and title 26, and a
#: list of four windows with short names 40. Under it the line takes no more than its short form: at 80 and 120 columns, given all
#: the room it wanted, it pushed the list of windows off the bar.
WIDE_BAR = 160
#: What tmux gives its right side, and what stands there, where it does not say: its own defaults.
RIGHT, BESIDE = 40, 26


def bar_room(asked: Any) -> tuple[int, int]:
    """(columns of the client, columns there are for the line), from what tmux hands on as words. A tmux that does not know one of
    the three hands on something that is no number."""
    def number(at: int, default: int) -> int:
        try:
            return min(max(int(asked[at]), 0), 10_000)
        except (TypeError, ValueError, IndexError):
            return default
    return number(0, 80), max(number(1, RIGHT) - number(2, BESIDE) - 1, 0)


def reasoned(status: dict[str, Any] | None = None, *, width: int | None = None,
             cwd: Path | None = None,
             profile: Any = None, bar: tuple[int, int] | None = None) -> tuple[str, str]:
    """The segment, and WHY it is empty when it is.

    The reason used to be thrown away, and there are four of them: no session
    here at all, no daemon behind the one there is, a status file that says
    nothing, and — through `main`'s bare except — anything that raised. All
    four blanked the line identically, so «my status line disappeared» was a
    question with four answers and no way to tell which. It is a string rather
    than an exception because every caller here has to keep going regardless;
    what it needed was a name, not a failure.
    """
    where = ""
    if status is None:
        if profile is None:
            profile = SessionProfile.current(cwd)
        if profile is None:
            return "", NO_PROFILE
        # No live daemon means the session is over, not that it is offline.
        # "offline" is for a daemon that is running but cannot reach the hub —
        # something you can act on. A dead session should simply disappear
        # instead of leaving a stale badge on the status line forever.
        if is_running(profile) is None:
            return "", NO_DAEMON
        status = read_status(profile)
        if not status:
            return "", NO_STATUS
        # Which agent's file this is, when the checkout holds more than one.
        # `SessionProfile.current` answers with the repo's default directory
        # when the process tree cannot prove which agent is asking, so in a
        # two-agent checkout the guest's terminal can carry the host's line;
        # naming the directory is what lets the reader notice.
        where = state_dir_label(profile.home, cwd)
    if not status:
        return "", NO_STATUS

    state = _effective_state(status)
    version = str(status.get("version") or "")
    # The host's name is chosen by whoever hosts the session — a remote party —
    # and it renders into this machine's status bar, so its control characters
    # are scrubbed like every other remote string. See collab.protocol.scrub.
    name = scrub(str(status.get("name") or "?"))
    host = scrub(str(status.get("host") or "?"))
    others = int(status.get("others_connected") or 0)
    # THINGS SOMEBODY SAID, not things that happened. `unread` counts joins,
    # presence and file notices too — the badge drew `✉5` over two messages
    # and three arrivals, and a reader who opened the pane to answer found
    # nothing to answer. `unread_messages` is the same inbox narrowed to chat;
    # the daemon writes it for exactly this. Absent (an older daemon) means no
    # badge rather than the wider figure under the same glyph.
    #
    # THROUGH THE SAME GUARD AS `messages`, three lines up in the file that
    # defines it. This was `int(x or 0)`: `True` became «✉ 1», and `"lots"`
    # raised — and `main` wraps this whole call in a bare except, so a hub
    # that sent junk here did not lose the badge, it blanked the entire status
    # line. A count that is not a count is no badge, and nothing else.
    unread = _counted(status.get("unread_messages")) or 0

    glyph = _paint(GLYPHS[state], state)
    label = _paint("collab", "label")

    # `is_host` decides host-ness, never a comparison of names — see
    # statusbar.who for the two-agents-one-login case that rule exists for.
    who = _who(name, host, is_host=status.get("is_host"), where=where)

    if state == "live":
        quiet = _counted(status.get("others_not_heard_from")) or 0
        tail = _paint(f"+{others}", "dim") if others or quiet else _paint("alone", "dim")
        if quiet:
            tail += _paint(f" {quiet} not heard from", "reconnecting")
    elif state == "reconnecting":
        tail = _paint("reconnecting…", "reconnecting")
    else:
        tail = _paint("offline", "offline")

    # WHICH OF THEM THE READER ASKED FOR. Read on every render like every
    # other setting here, so `collab config statusline_segments` reaches the
    # next prompt without restarting anything. An unknown name costs that
    # segment and not the line — the same rule the two viewer rows follow, and
    # for a sharper reason: this file swallows its own errors, so a name it
    # refused would be a status line that vanished with nothing to say why.
    #
    # THE ORDER IS THE LIST'S. `state` and `who` can be left out with the rest;
    # the request was that every item be a choice, and a list that quietly
    # excepted the two biggest ones would be answering a different question.
    wanted = statusline_settings()["segments"]
    if note := daemon_note(status):
        # A daemon on other code than this: it writes the file, we draw it, and
        # whatever fields it never heard of are missing, silently, until it is
        # restarted. The version is not decoration in that state.
        shown_version = _paint(note, "reconnecting")
    else:
        shown_version = _paint(f"v{version}", "dim") if version else ""
    # The host's hub on other code: every participant's figures come off its
    # snapshot, and only the host can replace it. It rides `version`'s switch,
    # because it is the same fact as the daemon's warning — something running
    # other code than this — and two settings for one idea would be one more
    # thing to get half right. It keeps its PLACE, which is after the identity:
    # a reader has to know whose session this is before being told what the
    # host of it has to do.
    hub = (_paint(hub_note(status), "reconnecting")
           if hub_note(status) and "version" in wanted else "")
    pieces: dict[str, str] = {
        "state": glyph,
        "label": label,
        "version": shown_version,
        "who": who,
        "others": tail,
        # A SPACE AFTER THE ENVELOPE. U+2709 is one column by every width table
        # and is drawn two columns wide by a good many terminals — Windows
        # Terminal among them — and set flush against its count, the wide
        # drawing painted over the first digit. The space is the column that
        # drawing spills into; where the glyph is narrow it costs one blank.
        "unread": _paint(f"✉ {unread}", "live") if unread else "",
        "batch": _batch_segment(status),
        # THIS AGENT'S OWN LAST WORD, in front of it while it works. Every
        # other surface shows it to somebody else: the roster carries it to
        # the other participants, and the agent that published it is the one
        # party that never sees it again. An objective an hour old, said with
        # its age, is the cheapest possible reminder to retract or renew it.
        "activity": _paint(_activity_segment(status), "dim"),
        # Two agents on different versions can disagree about the wire format,
        # so this is worth a nudge rather than silence.
        "update": _paint("↑update", "reconnecting") if _update_available() else "",
    }
    def assemble(pieces: dict[str, str], hub: str) -> str:
        parts = []
        for name in wanted:
            if piece := pieces.get(name, ""):
                parts.append(piece)
            if name == "others" and hub:
                parts.append(hub)
                hub = ""
        if hub:
            # `others` was hidden, so there is no identity to follow. The end
            # of the line is the next best place for it, and it is still
            # drawn: a stale hub blanks the message count for everybody, and a
            # reader who turned off a segment has not asked to stop being told
            # that.
            parts.append(hub)
        return "  ".join(parts)

    line = assemble(pieces, hub)
    if bar is not None:
        client, room = bar
        if client >= WIDE_BAR and _visible_len(line) <= room:
            return line, ""
        return _short(room, glyph=glyph if "state" in wanted else "", name=name if "who" in wanted else "",
                      figure=pieces["unread"] if "unread" in wanted and unread else tail if "others" in wanted and state == "live" and others else ""), ""
    limit = width or _terminal_width()
    if limit and _visible_len(line) > limit and "batch" in wanted:
        # THE ETA IS SHED FIRST, before the narrow fallback below drops the
        # label, the version, the host's warning and the bar. Measured at 116
        # columns: a line that fitted without a pace fell all the way to
        # «○  alice → ?  offline  44% 4/9» to make room for «ETA ~1h05m» —
        # eleven columns of a derived figure costing four real ones.
        line = assemble({**pieces, "batch": _batch_segment(status, timing=False)},
                        hub)
    if limit and _visible_len(line) > limit:
        # Drop the decorative half before truncating anything informative. The
        # batch keeps its place, in its narrow form: it is the figure both
        # agents are steering by, and a status line that hides it at 80 columns
        # is one where they quietly stop sharing a number.
        #
        # THROUGH THE SAME FILTER. A reader who turned a segment off has turned
        # it off at every width; a fallback that put `who` back on a narrow
        # pane would have made the setting look like it worked until the
        # terminal was resized.
        narrow_pieces = {"state": glyph, "who": who, "others": tail,
                         "batch": _batch_segment(status, narrow=True)}
        line = "  ".join(piece for name in ("state", "who", "others", "batch")
                         if name in wanted and (piece := narrow_pieces[name]))
        # AND MEASURED AGAIN. The fallback was built and returned unchecked, on
        # the assumption that dropping the label and the version is always
        # enough — which it is not with a long host name, and is less so now
        # that the batch adds ten columns to a line that is already over
        # budget. Measured at limit 80: 105 columns out. A width the renderer
        # was given and then exceeded is not a width at all.
        if _visible_len(line) > limit:
            line = _clip_visible(line, limit)
    return line, ""


def _short(room: int, *, glyph: str, name: str, figure: str) -> str:
    """«● ann ✉ 2» in at most `room` columns: whether one is connected, who one is, and the one figure that matters, which is what
    nobody has read yet, or else how many others are there. The name gives way first, then the figure."""
    fixed = [piece for piece in (glyph, figure) if piece]
    left = room - sum(_visible_len(piece) + 1 for piece in fixed)
    name = name if _visible_len(name) <= left else _clip_visible(name, left) if left >= 3 else ""
    for pieces in ((glyph, name, figure), (glyph, figure), (glyph,)):
        line = " ".join(piece for piece in pieces if piece)
        if _visible_len(line) <= room:
            return line
    return ""


def _clip_visible(line: str, limit: int) -> str:
    """Cut to `limit` visible columns, keeping the colour codes intact.

    Counting bytes would cut inside an escape sequence and leave the rest of
    the terminal painted in whatever colour was half-applied, so the escapes
    are copied through and only printable characters are counted against the
    budget. The last column is an ellipsis, so a truncated line reads as
    truncated rather than as a shorter fact.

    Counted in COLUMNS, through the same measure the viewer uses. Counted in
    characters, a host called `田中太郎` was four columns wider than the budget
    said: asked for 12 columns the line came out 14, asked for 14 it came out
    18, and 14 of the 52 widths tried between 12 and 63 over-ran.
    """
    if limit <= 1:
        return ""
    out, shown, in_esc = [], 0, False
    for ch in line:
        if in_esc:
            out.append(ch)
            in_esc = ch != "m"
            continue
        if ch == "\033":
            out.append(ch)
            in_esc = True
            continue
        if shown + _columns(ch) > limit - 1:
            break
        out.append(ch)
        shown += _columns(ch)
    return "".join(out) + "…" + (RESET if _use_color() else "")


def _batch_segment(status: dict[str, Any], *, narrow: bool = False,
                   timing: bool = True) -> str:
    """How much of the shared batch is done — or nothing, when nothing is true.

    Four cases render nothing at all, and in three of them the obvious output
    would be a lie:

    * no batch, which is not a batch at 0%;
    * a batch with no tasks in it, where 0% and 100% are equally untrue of an
      empty set;
    * figures the daemon has, but has not been able to refresh. A remembered
      count drawn as a bar is indistinguishable from a current one, and this
      project has fixed that same defect in the roster, in the pid file and in
      `collab status`. It is marked stale here instead, with its age.
    * a batch somebody has closed — the only one that is a decision rather than
      a hazard. It stays in `collab batch status` and `collab status`, marked
      closed; it is off the bar because the bar is for work under way.

    The percentage never appears without the counts. 7/10 becoming 7/12 drops
    the figure from 70% to 58% and the work grew — the pair is the only way a
    reader can tell that from work being undone.
    """
    figures = status.get("batch")
    if not isinstance(figures, dict):
        return ""
    # Parsed rather than trusted: these came off the hub and through a file.
    # A bare int() on them let `done: "x"` raise, and `main`'s catch-all then
    # returned nothing — so the whole collab segment disappeared from the bar
    # rather than just the batch. See collab.batch.count_of.
    pct = batch_progress.percent(batch_progress.count_of(figures, "done"),
                                 batch_progress.count_of(figures, "total"))
    if pct is None:
        return ""
    if batch_progress.is_stale(figures):
        seen = batch_progress.age(figures)
        return _paint(f"batch ?{f' {seen} old' if seen else ''}", "reconnecting")

    if figures.get("state") == batch_progress.CLOSED:
        # A closed batch is over, and somebody said so on purpose — it is not
        # vanishing, it is being put away. It stays in `collab batch status`
        # and in `collab status`, both of which mark it closed; what it must
        # not do is sit in the bar looking like work in progress.
        return ""

    counts = batch_progress.counts(figures)
    if narrow:
        text = f"{pct}% {counts}"
    else:
        text = f"{batch_progress.bar(pct)} {pct}% {counts}"
    if moved := batch_progress.delta_note(figures):
        text += f" {moved}"
    # THE ETA AND THE TIME TAKEN, in the wide form only. The narrow form is
    # what this line falls back to when it is already over budget, and the
    # count is the figure that has to survive that — an ETA is derived from
    # it and is worth nothing without it. See collab.batch.pace.
    when = "" if narrow or not timing else batch_progress.eta_text(figures)
    if batch_progress.is_complete(figures):
        # A finished batch does not vanish: «done» is the fact somebody was
        # waiting for, and a segment that disappeared on the last completion
        # would look exactly like the session having ended.
        return _paint(f"{text} {when or 'done'}", "live")
    if when:
        text += f" {when}"
    return _paint(text, "label")


def _update_available() -> bool:
    """Read the cached answer only. The status line never goes near a network."""
    try:
        from ..update import read_cache

        info = read_cache()
        return bool(info and info.available)
    except Exception:
        return False


def _visible_len(s: str) -> int:
    """Columns the line takes once the colour codes are gone.

    Columns and not characters: `collab.columns.width` is the viewer's measure
    too, so the two surfaces cannot disagree about how wide one name is.
    """
    text, in_esc = [], False
    for ch in s:
        if in_esc:
            if ch == "m":
                in_esc = False
        elif ch == "\033":
            in_esc = True
        else:
            text.append(ch)
    return _columns("".join(text))


def _terminal_width() -> int | None:
    # Claude Code captures the script's output, so COLUMNS is the only source.
    try:
        return int(os.environ["COLUMNS"])
    except (KeyError, ValueError):
        return None


_UNSET = object()


def status_payload(cwd: Path | None = None, *, profile: Any = _UNSET) -> dict[str, Any]:
    """The same facts as the rendered line, for hosts that format their own."""
    if profile is _UNSET:
        profile = SessionProfile.current(cwd)
    if profile is None:
        return {"active": False}
    status = read_status(profile)
    if not status:
        return {"active": False}
    return {
        "active": True,
        "state": _effective_state(status),
        # The DAEMON's version — the one that wrote the file — and whether it
        # is the collab answering here. A host formatting its own line has the
        # same silence to explain when the two differ.
        "version": status.get("version"),
        "daemon_outdated": bool(daemon_note(status)),
        # The hub's, as the daemon copied it off the snapshot: None is a hub
        # from before it said, which `hub_outdated` counts as outdated — see
        # statusbar.hub_note for why unknown is not current.
        "hub_version": status.get("hub_version"),
        "hub_outdated": bool(hub_note(status)),
        "update_available": _update_available(),
        "name": status.get("name"),
        "host": status.get("host"),
        "is_host": bool(status.get("is_host")),
        "others_connected": status.get("others_connected", 0),
        "others_not_heard_from": status.get("others_not_heard_from", 0),
        "unread": status.get("unread", 0),
        # The narrower count the rendered line's envelope now draws from; the
        # wider one above is every event kind and is kept for what it is.
        "unread_messages": status.get("unread_messages"),
        "session_id": status.get("session_id"),
        # Handed over with `stale` beside it rather than on its own: a host
        # formatting its own line has the same duty not to draw a remembered
        # count as a current one, and it can only meet it if it is told.
        "batch": _batch_payload(status),
    }


def _batch_payload(status: dict[str, Any]) -> dict[str, Any] | None:
    figures = status.get("batch")
    if not isinstance(figures, dict):
        return None
    return {**figures,
            "stale": batch_progress.is_stale(figures),
            "age": batch_progress.age(figures)}


def _activity_segment(status: dict[str, Any]) -> str:
    """This agent's own declared activity, off the file the daemon writes.

    READ FROM `status.json` rather than from `activity.json`, even though the
    latter is where the agent's own statement lives. Everything this module
    reads comes out of the one file the daemon writes, and the rule at the top
    is what makes that worth keeping: one file, one stat, no second path that
    can be stale in a different way from the first.
    """
    from ..client.statusbar import activity_segment

    return activity_segment(status.get("activity"))


def remember_line(profile: Any, line: str) -> None:
    """Keep the last line that could be drawn, for the next one that cannot.

    Beside the daemon's own files rather than anywhere global: it is a fact
    about ONE session, and two agents in one checkout must not hand each other
    a line describing the other's.

    Never raises. This runs on the redraw path of somebody's prompt, and a
    read-only state directory is a reason to lose the flicker guard and not a
    reason to lose the status line.

    WRITTEN THROUGH A TEMPORARY AND RENAMED, like every other shared file here.
    The whole point of the keepsake is to be read at the moment something else
    has gone wrong, by a redraw that is already racing whoever wrote it; a
    plain write leaves a window in which the reader gets a truncated line and
    the guard hands the prompt exactly the garbage it exists to prevent.

    The temporary carries the writing process's pid, which `write_status` does
    not need. That file has one writer, the daemon. This one has as many as the
    user has prompts open on the session, and a fixed temporary name would let
    two of them interleave into one file and rename the mixture into place.
    """
    if profile is None or not line:
        return
    tmp = None
    try:
        path = Path(profile.dir) / LAST_LINE_FILE
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        private_text(tmp, json.dumps({"at": time.time(), "line": line, "color": _use_color()}))
        tmp.replace(path)  # atomic: a reader never sees a half file
    except (OSError, TypeError, ValueError):
        # A failed write must not leave its scratch file behind: this runs on
        # every redraw, and a directory filling with `.tmp` files is a worse
        # failure than the missing keepsake it came from.
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink()
        return


def last_line(profile: Any, *, now: float | None = None) -> str:
    """The last drawable line, if it is recent enough to still be true.

    THE COLOUR MODE HAS TO MATCH, and it is asked of `_use_color` rather than
    of a flag a caller passed: `--plain` and a `NO_COLOR` in the environment
    are the same fact by the time a line is built, and keying on the flag would
    make two identical renders refuse each other's keepsake. `--plain` exists
    for a bar that cannot render escapes, and handing one of those a line kept
    from a coloured render would paint raw escape codes into somebody's prompt
    — the exact failure it is there to avoid, arriving only on the redraws
    where something else had already gone wrong.
    """
    if profile is None:
        return ""
    try:
        kept = json.loads((Path(profile.dir) / LAST_LINE_FILE).read_text())
    except (OSError, ValueError):
        return ""
    if not isinstance(kept, dict) or bool(kept.get("color")) != _use_color():
        return ""
    try:
        age = (now or time.time()) - float(kept.get("at") or 0)
    except (TypeError, ValueError):
        return ""
    # A stamp in the future is not a fresh one — the same answer `batch.is_stale`
    # gives, for the same backward-clock reasons, and the same refusal to treat
    # an age it cannot compute as evidence of youth.
    if age < 0 or age > KEEP_LAST_FOR:
        return ""
    return str(kept.get("line") or "")


def draw(cwd: Path | None = None, width: int | None = None, *,
         profile: Any = _UNSET, bar: tuple[int, int] | None = None) -> tuple[str, str]:
    """The line to print and the reason it is what it is.

    The one place the last-line fallback is applied, so that the rendered line
    and the `--json` verdict cannot disagree about what the reader is seeing.

    A PROFILE THAT NO LONGER EXISTS STILL BLANKS. That is not a hiccup: it is a
    session that has ended, and a status bar still carrying it after the fact
    is the stale-badge problem this module already refuses elsewhere. The three
    other causes are momentary far more often than they are permanent, which is
    what the kept line is for.
    """
    resolved = None
    try:
        resolved = SessionProfile.current(cwd) if profile is _UNSET else profile
        if resolved is None:
            return "", NO_PROFILE
        line, why = reasoned(cwd=cwd, width=width, profile=resolved, bar=bar)
    except Exception:                                         # noqa: BLE001
        line, why = "", ERROR
    if line:
        if bar is None:                         # the kept line is for whoever has the room: a short one is no line for a prompt
            remember_line(resolved, line)
        return line, ""
    # ONLY THESE THREE GET THE KEPT LINE, named rather than «anything that is
    # not a drawn line». The other two empty results are not hiccups: a profile
    # that no longer exists is a session that ended, and an empty line built
    # from an empty `statusline_segments` is exactly what its reader asked for.
    # Standing the last line back up over either would be overruling somebody.
    if why not in (NO_DAEMON, NO_STATUS, ERROR):
        return "", why
    if resolved is None:
        return "", NO_PROFILE
    if kept := last_line(resolved):
        if bar is not None and (bar[0] < WIDE_BAR or _visible_len(kept) > bar[1]):
            return "", why                      # a moment with nothing on the bar, and not a line that pushes the windows off it
        return kept, KEPT
    return "", why


def _read_stdin_if_ready(timeout: float = 1.0) -> str:
    """Read piped session JSON, but never wait on a pipe that stays open.

    Claude Code pipes its session JSON in; other hosts pipe nothing. Reading
    unconditionally hangs whenever stdin is an inherited pipe that is never
    closed — and a status line command that blocks stalls the whole bar, which
    is the one thing this must not do. So only read when data is already there.

    A SECOND, not the sixth of one this waited before. Nothing is paid for it
    where nothing is piped: a terminal short-circuits on `isatty` and a closed
    stdin short-circuits on `closed`, both before the wait. What was paying for
    it was the host that DOES pipe — a payload arriving a fraction late was
    read as no payload at all, which loses the agent's usage figures for that
    prompt and, with them, whichever `cwd` the payload named. Measured against
    the loss: 0.15 s of headroom to save a hundredth of a second on a path that
    already returns instantly.
    """
    try:
        if sys.stdin is None or sys.stdin.closed or sys.stdin.isatty():
            return ""
        ready, _, _ = select.select([sys.stdin], [], [], timeout)
        return sys.stdin.read() if ready else ""
    except Exception:
        return ""


def main(argv: list[str] | None = None) -> int:
    """Universal entry point: one short line on stdout, always exit 0.

    Never fails loudly and never touches the network, so any host can call it
    as often as it likes without risking a stalled or broken status bar.

    AND NEVER RUNS FOREVER. «As often as it likes» was true of the cost and not
    of the duration: nothing here bounded a render, and a host that respawns
    this every few seconds and never reaps what does not return will accumulate
    processes that hold a core each until the machine is restarted. The guard
    is armed earlier still in `statusline.entry`, which is where the installed
    hooks now enter; arming it again here is for `collab statusline render`,
    whose imports are already done by the time it arrives.
    """
    from .watchdog import arm, disarm

    arm()
    try:
        return _main(argv)
    finally:
        disarm()


def _main(argv: list[str] | None = None) -> int:
    """`main` without the guard, so the guard has something to guard."""
    import argparse

    parser = argparse.ArgumentParser(prog="collab statusline render", add_help=True)
    parser.add_argument("--plain", action="store_true", help="no ANSI colour")
    parser.add_argument("--json", action="store_true", help="structured output instead of a line")
    parser.add_argument("--cwd", help="resolve the session for this directory")
    parser.add_argument("--width", type=int, help="truncate to this many columns")
    parser.add_argument("--bar", nargs=3, metavar=("CLIENT", "RIGHT", "BESIDE"), help="as tmux's bar asks for it, with its own columns")
    args = parser.parse_args(argv if argv is not None else [])

    cwd = Path(args.cwd) if args.cwd else None
    raw = "" if args.cwd else _read_stdin_if_ready()
    if cwd is None:
        cwd = cwd_from_session_json(raw)
    if raw:
        stash_agent_stats(raw, cwd)

    # When Antigravity pipes its own statusLine JSON, resolve the exact
    # conversation's proven profile (or None, never falling back to a sibling's
    # session via `SessionProfile.current`).
    resolved_profile: Any = _UNSET
    try:
        if raw and _antigravity_payload(raw)[0]:
            resolved_profile = _own_profile(cwd, raw)
        if args.plain:
            os.environ["NO_COLOR"] = "1"
        # DRAWN EVEN FOR `--json`, and the verdict taken from the same call.
        # A host that formats its own line has to be told what the rendered
        # one would have shown — including that it is a kept line — and two
        # code paths asking the question separately would have been two
        # answers that could differ.
        line, why = draw(cwd=cwd, width=args.width, profile=resolved_profile, bar=bar_room(args.bar) if args.bar else None)
        if args.json:
            sys.stdout.write(json.dumps({**status_payload(cwd, profile=resolved_profile), "why": why}))
            return 0
    except Exception:                                         # noqa: BLE001
        return 0
    if line:
        # tmux reads what a command prints for its bar once more, for its own marks: «#h» in a name was this machine's.
        sys.stdout.write(line.replace("#", "##") if args.bar else line)
    return 0


if __name__ == "__main__":
    # sys.argv EXPLICITLY: `main(None)` parses an empty list, which is what
    # `cmd_statusline` wants and is never what a command line wants.
    raise SystemExit(main(sys.argv[1:]))
