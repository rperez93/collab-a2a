"""The dashboard view of the viewer: panels laid out by the layout tree.

Plan section 3 («Dashboard at 120×40», «at 80×24», «Keys»), row D4.2. Opened
with ``tui.run(profile, view="dashboard")`` – what a bare ``collab`` opens –
while ``collab watch`` keeps its two-pane preset unchanged.

Frame, top to bottom: the title bar; the goal line; the NEEDS YOU strip,
pinned at every size and never part of the tree; the panels, placed by
``layout.arrange`` from the stored ``dashboard_layout`` or ``DEFAULT``; and
the key line. The composer (``m``) draws over the foot as in the two-pane
view. Everything here runs inside the viewer's existing 4 Hz loop.

Keys (outside text entry): Tab / Shift-Tab cycle the focused panel; ``1``
team, ``2`` conversation, ``3`` tasks, ``5`` health, each over the others where
it is not on the screen, and ``4`` the timeline over them always (Esc back); ``z``
zooms the focused panel and back; ``b`` shows only blocked tasks; ↑/↓ pick a
participant in the team panel; ``c`` goes to that agent's window through
the station; ``p`` names the pause command; ``m`` writes; ``?`` asks the
session's record (client/ask_record.py), whose rows then take the body until
Esc; ``a`` answers the question somebody asks about one's own request
(client/answering.py); ``r`` runs the focused panel again if it is a script of one's own
(client/script_panels.py); ``q`` quits.
"""
from __future__ import annotations

import curses
import threading
import time
from typing import Any

from . import layout, panels
from .panels import health, needs_you, since, tasks as tasks_panel, goal as goal_panel, told

#: Used when no ``dashboard_layout`` is stored. The watch settings describe a
#: two-pane viewer and would leave the dashboard without tasks or a recap,
#: so a bare `collab` would not answer «who owns what» or «what happened
#: since» – the dashboard's acceptance. Shaped after the plan's 120×40
#: wireframe: team over the recap and health on the left, tasks over the
#: conversation on the right.
DEFAULT = layout.LayoutRecord.from_dict({
    "default": {"split": "columns", "sizes": [34, 66], "children": [
        {"split": "rows", "sizes": [50, 25, 25], "children": [
            {"panel": "team"}, {"panel": "since_you_left"}, {"panel": "health"}]},
        {"split": "rows", "sizes": [45, 55], "children": [
            {"panel": "tasks"}, {"panel": "conversation"}]}]},
    "hidden": ["scene", "timeline", "goal"],
    "pinned": ["needs_you"]})

#: Header rows above the panels (title, goal, needs-you) and the key line.
#: NEEDS YOU takes more rows while it has something to say: see `needs_rows`.
HEAD_ROWS = 3
FOOT_ROWS = 1
FOCUS_KEYS = {ord("1"): "team", ord("2"): "conversation", ord("3"): "tasks",
              ord("4"): "timeline", ord("5"): "health"}
KEYS = "Tab · 1-5 open · 4 every step · m msg · ? ask · : layout · ! feedback · b blocked · p pause · c agent · q quit"
#: The foot while a panel is open over the others.
OVER = {"timeline": "every step with its id · ↑/↓ scroll · Esc back · older: collab watch · q quit",
        "scene": "made-up events · `collab scene use NAME` draws one · Esc back"}
KEYS_SHORT = "m msg · ? ask · 4 steps · : layout · b blocked · z zoom · Tab panel · q quit"


def needs_rows(height: int) -> int:
    """How many rows NEEDS YOU may take: three of 24, five of 40, one of a screen too low to give any away. One row
    at every size cut off, at 120 columns, the command that answers a question."""
    return max(height // 8, 1) if height >= 20 else 1


TONES = {"accent": "C_ACCENT", "dim": "C_DIM", "good": "C_GOOD", "bad": "C_BAD",
         "warn": "C_WARN", "text": "C_TEXT"}


class State:
    """Per-viewer dashboard state, kept on the Tui as ``tui.dash``."""

    def __init__(self) -> None:
        self.focus = "team"
        self.zoom = False
        self.blocked_only = False
        self.notice = ""
        self.selected = ""
        self.recap: Any = None
        self.started = time.monotonic()
        self.scene_cache: dict[str, Any] = {}
        self.placed: list[str] = []
        self.local_machine: str | None = None
        #: The last frame's cells and what they were built from; see frame().
        self.frame_key: tuple = ()
        self.cells: list = []
        #: Of those, the scene's: what it was drawn from, where it stands, and which of the cells are its own.
        self.scene_part: tuple | None = None
        self.conversation_key: tuple = ()
        self.conversation_rows: list = []
        #: The `:` line while it is open (text), else None; and the layout
        #: commands behind it, made on first use (client/layout_commands.py).
        self.prompt: str | None = None
        #: A panel opened over the others by its number, `{"name", "up", "above"}` as `asked`; None for none.
        self.over: dict[str, Any] | None = None
        #: What the last frame of the panels had on the screen, of `placed`; not of one that lies over them.
        self.on_screen: list[str] = []
        #: Which line is open: ":" for layout commands, "!" for feedback, "?" for a question.
        self.prompt_kind = ":"
        #: The question that `a` answers, as it was when its line opened (`answering.waiting`); None while none is open.
        self.answer: dict[str, str] | None = None
        #: The answer was shown once more, in the words it has now, and waits for its yes; what closes again what the last key
        #: opened; and that the rest of a line is being dropped (`answering.opened_by_a_line`).
        self.answer_asked = False
        self.undo_open: Any = None
        self.dropping = False
        #: The last key came by itself (`taken`).
        self.alone = True
        #: Answers on their way: (request, question) → (to whom, the words, the operation).
        self.queued_answers: dict[tuple[str, str], tuple[str, str, str]] = {}
        #: The notice at the foot and since when it stands (`_lapse`).
        self.noticed: tuple[str, float] = ("", 0.0)
        #: Up to which event it was looked for one of a request, and that there was one since the last poll (`poll_intakes`).
        self.intake_looked = 0
        self.intake_new = False
        #: Bytes of a letter that has not come whole.
        self.decoder: Any = None
        #: What the open `p` line asks for (`pausing`): why to `pause`, whether one is `sure` of it, or whether to `resume`.
        self.pausing = "pause"
        #: When the hub last answered this key, and whether work was paused by it (`pausing.paused`).
        self.pause_told: tuple[float, bool, dict[str, Any]] = (float("-inf"), False, {})
        #: The pause that the open question is about, or the one that waits to be sent; and that it is not the one first asked of.
        self.pause_asked: dict[str, Any] = {}
        self.pause_anew = False
        #: When `u` last came (`handle`).
        self.undo_at = float("-inf")
        self.key_at = float("-inf")
        self.size = (24, 80)
        #: The event `!` marks: the newest visible one when the line opened.
        self.feedback_seq: int | None = None
        self.commands: Any = None
        #: The stored layout, as `repr`, that the frame now being laid out was asked with, and the one of the last frame PAINTED.
        #: By the second a change made elsewhere is known to have been seen (`layout_commands.Commands.execute`).
        self.layout_read: str | None = None
        self.layout_drawn: str | None = None
        #: The question to the record that is open, with its rows; None when none is. Replaced
        #: whole, so its identity stands for it in the frame key; `asked_up` scrolls it.
        self.asked: dict[str, Any] | None = None
        self.asked_up = 0
        self.asking = False
        #: A layout applied but not (yet) saved: a session-only change, or
        #: the moment between redraw and write. Drawn in place of the stored one.
        self.override: layout.LayoutRecord | None = None
        #: Panels that are scripts of the person's own, once one was placed (`script_panels.Runner`).
        self.scripts: Any = None
        #: A `c` lookup is running on its own thread.
        self.going = False
        #: The station's own status, read OFF the UI thread every
        #: STATION_EVERY seconds (a connect can take two); see `poll_station`.
        self.station: dict[str, Any] = {}
        self.station_at = float("-inf")
        self.station_busy = False
        #: Private intake, read OFF the UI thread every INTAKE_EVERY seconds;
        #: see `poll_intakes`. `intakes_gone` once the hub has no intake routes.
        self.intakes: dict[str, Any] = {}
        self.intakes_at = float("-inf")
        self.intakes_busy = False
        self.intakes_gone = False
        #: Goals held on this machine (`goal_delivery.figures`), read OFF the UI
        #: thread every GOALS_EVERY seconds; see `poll_goals`.
        self.held_goals: dict[str, Any] = {}
        #: What this person calls their own agents here; read by the same poll.
        self.own_names: dict[str, str] = {}
        #: Its agent's own sub-agents; by the same poll.
        self.own_agents: dict[str, Any] = {}
        #: Remote requests waiting for this person's approval, by id and kind;
        #: read by the same poll as the goals held here (`waiting_offers`).
        self.offers: dict[str, Any] = {}
        #: Protected requests sent FROM here, for the composer (`sent_offers`).
        self.offered: list[dict[str, Any]] = []
        #: Who reviews whom, the open issues and the open disputes, as the hub
        #: lists them to this participant; read by the poll that asks it for
        #: private intake.
        self.reviews: dict[str, Any] = {}
        self.disputes: dict[str, Any] = {}
        #: Where the session stands (`poll_standing`), and when that was last heard, on the clock on the wall.
        self.standing: dict[str, Any] = {}
        self.standing_heard = 0.0
        self.standing_at = float("-inf")
        self.standing_busy = False
        self.goals_at = float("-inf")
        self.goals_busy = False
        self.goals_every = GOALS_EVERY
        #: Panes of agents on this machine that the composer may type into (`pane_typing.known`), read off the UI
        #: thread as it opens.
        self.panes: list[Any] = []
        self.panes_busy = False

    def has_open(self) -> bool:
        """Is there something that Esc closes?"""
        return self.prompt is not None or self.asked is not None or self.over is not None


_RECORD: dict[str, Any] = {}

#: How often the station's status is asked for. Its two figures here – a
#: listener left running, a journal it cannot read – change on a restart or a
#: disk fault, not by the second; ten seconds is soon enough to be seen.
STATION_EVERY = 10.0


#: How often private intake is asked for. A clarification waits for a person,
#: who answers in minutes; ten seconds is prompt enough and costs one small
#: GET per intake of theirs.
INTAKE_EVERY = 10.0

#: And after an event of one, which says that the last answer is old.
INTAKE_AT_ONCE = 1.0

#: How long a notice stands at the foot. It stood until the next key, over a warning that has no other place on a small
#: screen: «answered claude-1: “once”» an hour later (review, M4). Ten seconds is time to read the longest.
NOTICE_S = 10.0

#: Issues kept of those the hub lists, newest first; the panel draws two.
ISSUES_KEEP = 4

#: Disputes kept of those the hub lists, the reader's own to decide first (the
#: hub's order); the count of all of them is said.
DISPUTES_KEEP = 8

#: At most this many of one's own intakes are read per poll – the newest ids
#: named by intake events addressed to this participant.
INTAKE_READS = 8


#: How often the hub is asked who keeps a copy of the session and how old it is. That copy is renewed once a minute at most
#: (`standby.LEAST_GAP`), so more often says nothing new.
STANDING_EVERY = 60.0


def poll_standing(tui) -> None:
    """The hub's answer to every member about the standby, and the term it proved to this machine, on a thread.

    KEPT: who, the state, how far behind and when it was copied. NOT KEPT: the address that members would look for the session at,
    which is no news of a panel. A hub that has no such route is not asked again; one that does not answer leaves what was
    last heard, which HEALTH then says the age of."""
    dash, profile, now = tui.dash, tui.model.profile, time.monotonic()
    if dash.standing_busy or now - dash.standing_at < STANDING_EVERY:
        return
    if not getattr(profile, "url", "") or not getattr(profile, "token", ""):
        return
    dash.standing_at, dash.standing_busy = now, True

    def ask() -> None:
        from .light_http import LightError, get_json
        try:
            said = get_json(profile, "/ext/collab/v1/replica", maximum=64 * 1024)
            from . import host_term
            here = time.time()
            served, found = said.get("served_at"), said.get("standby")
            ahead = round(here - served) if type(served) in (int, float) else 0
            if abs(ahead - dash.standing.get("ahead", 0)) <= 2:
                ahead = dash.standing.get("ahead", 0)       # the same clocks, asked a moment slower: no new frame for it
            dash.standing_heard = here
            dash.standing = _drawn(dash.standing, {
                "asked": True, "term": int(host_term.known(getattr(profile, "dir", None))), "ahead": ahead,
                "standby": {k: found.get(k) for k in ("participant", "state", "behind", "copied_at")} if isinstance(found, dict) else None})
        except LightError as exc:
            if exc.status == 404:
                dash.standing, dash.standing_at = {}, float("inf")
        except Exception:  # noqa: BLE001 – an answer this build cannot read draws nothing new
            pass
        finally:
            dash.standing_busy = False

    threading.Thread(target=ask, daemon=True, name="collab-dashboard-standing").start()


def intake_ids(events: list[Any], me_id: str) -> list[str]:
    """Intake ids from operation events addressed to `me_id`, newest first.

    The event names its intake in the operation's body (`intake.id`, or `id`
    on a create this participant issued) and, from hub f8ff371f on, in its
    outcome (`intake_id`) – which is the only place a create whose id the hub
    minted names it. Either is taken.
    Only events this participant is a party to: an id is never fetched on the
    strength of somebody else's event.
    """
    out: list[str] = []
    for env in reversed(events):
        if getattr(env, "kind", "") != "op" or not me_id:
            continue
        if me_id not in (getattr(env, "to_id", ""), getattr(env, "sender_id", "")):
            continue
        body = getattr(env, "body", None) or {}
        op = body.get("op") if isinstance(body, dict) else None
        if not isinstance(op, dict) or not str(op.get("kind") or "").startswith("intake."):
            continue
        inner = op.get("body") if isinstance(op.get("body"), dict) else {}
        ref = inner.get("intake") if isinstance(inner.get("intake"), dict) else {}
        outcome = body.get("outcome") if isinstance(body.get("outcome"), dict) else {}
        found = (ref.get("id") or (inner.get("id") if op.get("kind") == "intake.create" else "")
                 or outcome.get("intake_id"))
        if isinstance(found, str) and 0 < len(found) <= 64 and found not in out:
            out.append(found)
        if len(out) >= INTAKE_READS:
            break
    return out


def _drawn(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """`new` without its empty values – or `old` itself when that says the same.

    The frame key takes the identity of what a poll stored, so a poll that
    stored an equal but new dict had an unchanged frame laid out again: once
    in every viewer's first moments, when the goals read turned `{}` into the
    same nothing spelled with zeros (124 of 200 idle viewers, 2026-12-21), and
    every ten seconds for as long as a station or a hub answered. «Nothing» has
    one spelling here, `{}`, and an answer that did not change keeps its object.
    """
    kept = {k: v for k, v in new.items() if v}
    return old if kept == old else kept


def _listed_reviews(profile: Any) -> dict[str, Any]:
    """Who reviews whom now, and the open issues (GET /review), as far as this
    participant may see them.

    FROM THE HUB'S LIST, not from the events in this machine's inbox, which it
    was until the list existed: those begin where this participant's record
    does, cannot say whom an assignment naming a goal came down to, and never
    say that a reviewer has stopped reviewing (`counts`)."""
    from .light_http import get_json
    answer = get_json(profile, "/ext/collab/v1/review", maximum=512 * 1024, checked=True)
    answer = answer if isinstance(answer, dict) else {}

    def rows(name: str) -> list[dict[str, Any]]:
        found = answer.get(name)
        return [r for r in found if isinstance(r, dict) and isinstance(r.get("subject"), str)] \
            if isinstance(found, list) else []
    assigned = {r["subject"]: {"reviewer": r.get("reviewer"), "coverage": r.get("coverage"),
                               "counts": r.get("counts") is True} for r in rows("assignments")}
    from .followup import HELP
    # THE OFFER ABOUT A STALL IS NO SECOND ONE: it has a key of its own at the hub, and one goal that stood still was two issues.
    issues = [r for r in rows("issues") if str(r.get("condition") or "").partition(".")[0] != HELP]
    more = answer.get("more") if isinstance(answer.get("more"), dict) else {}
    return {"assigned": assigned, "open": len(issues),
            "issues": [{k: r.get(k) for k in ("issue", "subject_kind", "subject", "condition", "state")}
                       for r in issues[:ISSUES_KEEP]],
            # SAID, not left blank: no reviewer and no issue drawn reads as «all is
            # well» where nobody is looking.
            "none": not assigned and not issues,
            "more_assigned": more.get("assignments") is True, "more_open": more.get("issues") is True}


def _readable_disputes(profile: Any) -> dict[str, Any]:
    """The open disputes this participant may read (GET /disputes): ids, who and
    about what. The goal's objective and the kept-aside text the hub sends with
    them are left out here, before anything is kept."""
    from .light_http import get_json
    answer = get_json(profile, "/ext/collab/v1/disputes", maximum=1024 * 1024, checked=True)
    rows = answer.get("disputes") if isinstance(answer, dict) else None
    kept = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            goal = row.get("goal") if isinstance(row.get("goal"), dict) else {}
            kept.append({"id": row["id"], "yours": row.get("yours") is True, "about": row.get("about"),
                         "goal": goal.get("id"), "tie_breaker": row.get("tie_breaker"),
                         "parties": [p for p in row.get("parties") or [] if isinstance(p, str)][:2]})
    return {"rows": kept[:DISPUTES_KEEP], "open": len(kept)}


def _look_for_intakes(dash: State, events: list[Any]) -> None:
    """Has an event of a request come since the last look? EACH IS LOOKED AT ONCE: this is asked at every paint, four times a
    second, and a session without a request has none to stop at."""
    last = getattr(events[-1], "seq", None) if events else None
    if type(last) is not int or last <= dash.intake_looked:
        return
    for env in reversed(events):
        if type(getattr(env, "seq", None)) is not int or env.seq <= dash.intake_looked:
            break
        op = env.body.get("op") if getattr(env, "kind", "") == "op" and isinstance(env.body, dict) else None
        if isinstance(op, dict) and str(op.get("kind") or "").startswith("intake."):
            dash.intake_new = True
            break
    dash.intake_looked = last


def poll_intakes(tui) -> None:
    """Read private intake on a thread, at most every INTAKE_EVERY seconds.

    `GET /intakes` (unclaimed team requests – ids and requesters, never
    words) and `GET /intakes/{id}` for this participant's own, named by the
    intake events addressed to it. An older hub answers the list with a 404:
    nothing is drawn and it is not asked again in this viewer.
    """
    dash, model = tui.dash, tui.model
    now = time.monotonic()
    if dash.intakes_gone or dash.intakes_busy:
        return
    # AT ONCE WHERE AN EVENT SAYS THAT THERE IS SOMETHING NEW, at most once a second: CONVERSATION had the question and TEAM
    # «waits for the answer» while NEEDS YOU said «nothing waiting», for up to ten seconds (review, S1).
    _look_for_intakes(dash, model.events)
    if now - dash.intakes_at < (INTAKE_AT_ONCE if dash.intake_new else INTAKE_EVERY):
        return
    profile = model.profile
    if not getattr(profile, "url", "") or not getattr(profile, "token", ""):
        return
    dash.intakes_at, dash.intakes_busy, dash.intake_new = now, True, False
    me = getattr(profile, "participant_id", "") or ""
    ids = intake_ids(list(model.events), me)

    def ask() -> None:
        try:
            # NOT HubClient: httpx alone cost the idle viewer ~15 MB (light_http).
            from urllib.parse import quote
            from .light_http import LightError, get_json
            found: dict[str, Any] = {"open": [], "mine": []}
            try:
                listed = get_json(profile, "/ext/collab/v1/intakes", maximum=64 * 1024)
            except LightError as exc:
                if exc.status == 404:
                    dash.intakes_gone = True
                    dash.intakes = _drawn(dash.intakes, {})
                return
            rows = listed.get("intakes") if isinstance(listed, dict) else None
            found["open"] = [r for r in rows or [] if isinstance(r, dict)][:20]
            for intake_id in ids:
                try:
                    one = get_json(profile, f"/ext/collab/v1/intakes/{quote(intake_id, safe='')}",
                                   maximum=64 * 1024, checked=True)
                except LightError:
                    continue
                if isinstance(one, dict) and isinstance(one.get("intake"), dict):
                    found["mine"].append(one["intake"])
            dash.intakes = _drawn(dash.intakes, found)
            for name, read in (("reviews", _listed_reviews), ("disputes", _readable_disputes)):
                try:
                    found = read(profile)
                except LightError as exc:
                    if exc.status != 404:
                        continue                        # no answer: what was last listed stays
                    found = {}                          # a hub from before it had the list
                setattr(dash, name, _drawn(getattr(dash, name), found))
        except Exception:  # noqa: BLE001 – a hub that cannot be asked draws nothing new
            pass
        finally:
            dash.intakes_busy = False

    threading.Thread(target=ask, daemon=True, name="collab-dashboard-intakes").start()


#: How often the goals held here are read: a local, read-only SQLite file, but
#: never more often than the dashboard's other polls (the polls CPU test bounds
#: them together).
GOALS_EVERY = 10.0

#: A read slower than this doubles the interval, up to GOALS_MAX_EVERY. Set
#: when the delivery store was never pruned and `figures` read every row: 0.12 s
#: of CPU at 200,000 rows, which every 10 s is 1.2 % of a core. Since 6i it
#: costs 9 ms there and 0.8 ms at the 10,000 finished rows kept
#: (`goal_delivery.KEEP_ROWS`), so what this still guards against is a read slow
#: for another reason: a busy lock, a slow disk, a store an older daemon grew.
GOALS_SLOW_READ = 0.25
GOALS_MAX_EVERY = 160.0

#: What is kept of each kind: the panel draws four.
GOALS_KEEP = 4

#: Remote requests kept of those waiting, the soonest to expire first; how many
#: more there are is said.
OFFERS_KEEP = 4

#: The kinds NEEDS YOU draws (`needs_you.held`), and `waiting`, the holder's queue in HEALTH
#: (`health._queue`): a kind left out here is on no real dashboard, whatever its panel can draw. The counts beside them in
#: `figures` (pending, delivered, refused) are on no panel, so they are not
#: kept: a delivery that only moved a count would repaint the same frame.
GOALS_DRAWN = ("uncertain", "unsupported", "held", "waiting", "in_the_way", "still", "unwoken", "to_start")

#: What HEALTH draws of the station's status (`health._station`); the rest –
#: slots, terminal, refused connections – is left out for the same reason.
STATION_DRAWN = ("journal_error", "listener_left")


def waiting_offers(profile: Any, *, keep: int = OFFERS_KEEP) -> dict[str, Any]:
    """Remote requests waiting HERE for the person: `{"waiting": [...], "more": n}`.

    Ids, kinds and times – `remote_requests.Inbox.waiting`, which leaves the
    sender's words out. Only `collab remote` showed one: with no wake armed, a
    person learnt nothing of an offer until it had expired (S2.7).

    ONLY WHERE THERE IS A STORE. Opening the inbox makes its directory and its
    file, takes its write lock and lets what is overdue expire, as `collab
    remote` does; a viewer must not make one for a session never sent anything."""
    from ..remote_requests import Inbox
    box = Inbox(profile.dir)
    waiting = getattr(box, "waiting", None)
    if waiting is None or not box.path.exists():
        return {}
    rows = [{k: row.get(k) for k in ("id", "sender_id", "kind", "expires_at")}
            for row in waiting() if isinstance(row, dict)]
    # THE SOONEST TO END FIRST, as the inbox gives them: where the hub's time is not known there is no end to show, and the order stands.
    return {"waiting": rows[:keep], "more": max(len(rows) - keep, 0)}


#: Outcome events read for them, the newest first. A request has at most five, so four have twenty;
#: the rest is for older requests' late words. Each may carry a whole answer: with 2,000 kept,
#: reading them all took 30 ms of CPU every ten seconds.
OUTCOMES_READ = 200


def sent_offers(profile: Any, *, keep: int = OFFERS_KEEP) -> list[dict[str, Any]]:
    """The newest protected requests sent from here, the last one last: id, to whom, what is known.

    `remote_requests.outcomes`, as `collab remote sent` prints it, without the answer: that is
    the other agent's text, and is read by `collab remote result`. As in `waiting_offers`, only
    where there is a store; and the inbox is searched for outcomes only where something was sent."""
    from ..remote_requests import Inbox, outcomes
    box = Inbox(profile.dir)
    if not box.path.exists():
        return []
    sent = box.sent_offers()
    if not sent:
        return []
    heard = []
    if (profile.dir / "inbox.db").exists():
        from .inbox import Inbox as Events
        events = Events(profile.dir, readonly=True)
        try:
            heard = events.remote_outcome_events(OUTCOMES_READ)
        finally:
            events.close()
    known = {row["request_id"]: row["state"] for row in outcomes(profile, heard)}
    return [{"id": i, "to": row["recipient_id"], "expires": row.get("expires"), "state": known.get(i, "")}
            for i, row in list(sent.items())[-keep:]]


def poll_goals(tui) -> None:
    """Read `goal_delivery.figures(profile)` on a thread, at most every GOALS_EVERY.

    Local and read-only (it opens the file `mode=ro` and creates nothing), but
    still never on the UI thread: a busy writer can make a reader wait for its
    two-second timeout. Only the kinds a panel draws are kept, and a new dict
    only when they changed (`_drawn`), so the frame key moves only then."""
    dash, profile = tui.dash, tui.model.profile
    now = time.monotonic()
    if dash.goals_busy or now - dash.goals_at < dash.goals_every or not getattr(profile, "dir", None):
        return
    dash.goals_at, dash.goals_busy = now, True

    def read() -> None:
        try:
            from . import orchestrator_name, own_agents
            from .goal_delivery import figures
            names = orchestrator_name.called(profile)
            if names != dash.own_names:
                dash.own_names = names
            dash.own_agents = _drawn(dash.own_agents, own_agents.said(profile))
            from .answering import settle_queued
            settle_queued(dash, profile)
            began = time.monotonic()
            found = figures(profile)
            took = time.monotonic() - began
            dash.goals_every = (min(dash.goals_every * 2, GOALS_MAX_EVERY) if took > GOALS_SLOW_READ
                                else GOALS_EVERY)
            if isinstance(found, dict):
                # AND WHAT THIS MACHINE TOOK AS A HOST THAT WAS NOT ONE ANY MORE: a file beside the session's.
                from ..server import held_here
                line = held_here.said(profile.dir)
                dash.held_goals = _drawn(dash.held_goals, {
                    **{k: found[k][:GOALS_KEEP] for k in GOALS_DRAWN if isinstance(found.get(k), list)},
                    **({"held_here": [line]} if line else {})})
        except Exception:  # noqa: BLE001 – a store that cannot be read draws nothing new
            pass
        try:
            dash.offers = _drawn(dash.offers, waiting_offers(profile))
            dash.offered = sent_offers(profile)
        except Exception:  # noqa: BLE001 – the same: busy or damaged, what was last read stays
            pass
        finally:
            dash.goals_busy = False

    threading.Thread(target=read, daemon=True, name="collab-dashboard-goals").start()


def look_for_panes(tui) -> None:
    """Which agents here have a pane, as `m` opens the composer. OFF THE UI THREAD: it asks the station. Where the words
    go is asked again as they are typed; this is what there is to choose from."""
    dash = tui.dash
    if dash.panes_busy:
        return
    dash.panes_busy = True

    def look() -> None:
        try:
            from .pane_typing import known
            dash.panes = known(tui.model.profile)
        except Exception:  # noqa: BLE001 – none to choose, and everything else in the composer stands
            dash.panes = []
        finally:
            dash.panes_busy = False
    threading.Thread(target=look, name="collab-dashboard-panes", daemon=True).start()


def poll_station(tui) -> None:
    """Ask the station for its status on a thread, at most every STATION_EVERY.

    Never on the UI thread: a connect to a hung station takes its two-second
    timeout, which froze the whole viewer when `c` did it inline (hostile
    pass, 2026-12-17). No station directory, no connect at all.
    """
    dash = tui.dash
    now = time.monotonic()
    if dash.station_busy or now - dash.station_at < STATION_EVERY:
        return
    dash.station_at = now
    session = getattr(tui.model.profile, "session_id", "")
    try:
        from .station_ipc import station_dir
        if not session or not station_dir(session, create=False).is_dir():
            if dash.station:
                dash.station = {}
            return
    except Exception:  # noqa: BLE001
        return
    dash.station_busy = True

    def ask() -> None:
        try:
            from .station_ipc import StationClient
            answer = StationClient.connect(session).status()
            answer = answer if isinstance(answer, dict) else {}
            dash.station = _drawn(dash.station, {k: answer.get(k) for k in STATION_DRAWN})
        except Exception:  # noqa: BLE001 – no station, or it did not answer
            if dash.station:
                dash.station = {}
        finally:
            dash.station_busy = False

    threading.Thread(target=ask, daemon=True, name="collab-dashboard-station").start()


def record(config: Any = None) -> layout.LayoutRecord:
    """The stored dashboard_layout when valid, else DEFAULT. Parsed once per change. `config`: the settings, where the caller
    has read them: each reading copies them whole, a stored layout with them, and a frame asks four times a second."""
    from ..config import load_config
    stored = (load_config() if config is None else config).get("dashboard_layout")
    key = repr(stored)
    if _RECORD.get("key") != key:
        chosen = DEFAULT
        if stored is not None:
            try:
                chosen = layout.LayoutRecord.from_dict(stored)
            except layout.LayoutError:
                pass    # tui.layout_problem() puts the reason on screen
        _RECORD.update(key=key, record=chosen)
    return _RECORD["record"]


def tree(dash: "State | None" = None, config: Any = None) -> layout.Node:
    from .tui import layout_backend
    rec = dash.override if dash is not None and dash.override is not None else record(config)
    per_terminal = rec.tmux is not None or rec.ghostty is not None
    return rec.tree_for(layout_backend() if per_terminal else "")


def context(tui, *, now: float | None = None) -> panels.Context:
    from .scenes import frame_tick
    model, dash = tui.model, tui.dash
    profile = model.profile
    snapshot = model.snapshot if isinstance(model.snapshot, dict) else {}
    me_id = getattr(profile, "participant_id", "") or str(snapshot.get("you_id") or "")

    def conversation(width: int, height: int):
        # Built from the PRIVACY-FILTERED events, not the two-pane view's
        # cache of everything loaded: the panel rule applies here too.
        from ..columns import width as columns
        from .tui import conversation_rows
        events = panels.visible(probe)
        key = (width, height, events[-1].seq if events else None, len(events),
               tuple(p.get("name") for p in snapshot.get("participants") or [] if isinstance(p, dict)))
        if dash.conversation_key != key:
            shown, words = told.shown(probe)
            # NO MORE THAN CAN BE SEEN: each has a row at least. All that is loaded was laid out for each new event,
            # 114 ms of processor for 200 long messages where the last forty show.
            shown = shown[-max(height, 1):]
            # AS WIDE AS THE NAMES THAT ARE THERE: fourteen columns for each at 80, where the words had half of the panel.
            wide = max((columns(str(env.sender or "?")) + (6 if env.sender == profile.name else 0) for env in shown), default=0)
            wanted = {env.seq for env in shown if told.loud(words.get(id(env)))}
            dash.conversation_rows = [(row.text, "warn" if row.seq in wanted else "text") for row in conversation_rows(
                shown, width, profile.name, say=lambda env: words.get(id(env)), name_width=wide)]
            dash.conversation_key = key
        return dash.conversation_rows[-height:]

    try:
        from ..runtime_settings import get
        reduced = bool(get("watch_reduced_motion"))
    except Exception:  # noqa: BLE001 – a broken setting must not take the frame
        reduced = True
    try:
        expected = [row for row in get("team_remote") or [] if isinstance(row, dict)]
    except Exception:  # noqa: BLE001 – as above
        expected = []
    try:
        from .. import diagnostics
        diag = diagnostics.status()
    except Exception:  # noqa: BLE001
        diag = {}
    if dash.local_machine is None:
        try:
            from ..peers import machine_id
            dash.local_machine = machine_id()
        except (OSError, ValueError):
            dash.local_machine = ""
    local = dash.local_machine
    probe = panels.Context(snapshot=snapshot, events=list(model.events), me_id=me_id,
                           me_name=profile.name, now=0.0)
    return panels.Context(
        snapshot=snapshot, events=list(model.events), me_id=me_id, me_name=profile.name,
        now=time.time() if now is None else now, local_machine=local,
        own_stats=dict(getattr(model, "own_stats", {}) or {}),
        daemon_state=model.state() if hasattr(model, "state") else "unknown",
        status=dict(getattr(model, "status", {}) or {}), blocked_only=dash.blocked_only,
        recap=dash.recap, conversation=conversation,
        tick=frame_tick(time.monotonic(), 2, dash.started), reduced_motion=reduced,
        selected=dash.selected, scene_cache=dash.scene_cache, diagnostics=diag,
        station=dict(dash.station), intakes=dash.intakes, held_goals=dash.held_goals, own_names=dash.own_names,
        own_agents=dash.own_agents,
        offers=dash.offers, reviews=dash.reviews, disputes=dash.disputes,
        asked=dash.asked, asked_up=dash.asked_up, over=dash.over,
        queued_answers={key: row[:2] for key, row in dash.queued_answers.items()},
        standing=dash.standing, standing_at=dash.standing_heard, expected=expected)


def _own_panels(tui, placements: Any) -> Any:
    """The runner of the person's own panels, told which are on screen now; None where none ever was."""
    from .script_panels import MAX_INPUT, PREFIX, Runner, end_with_this_process
    dash = tui.dash
    shown = {p.panel: (p.width - 2, p.height - 1) for p in placements if p.panel.startswith(PREFIX) and p.width > 2 and p.height > 1}
    if dash.scripts is None and shown:
        from .dashboard_json import of_viewer
        end_with_this_process()
        dash.scripts = Runner(tui.model.profile, lambda: of_viewer(tui, limit=MAX_INPUT))
    if dash.scripts is not None:
        dash.scripts.show(shown)
    return dash.scripts


def frame(tui, width: int, height: int, *, now: float | None = None) -> list[tuple[int, int, str, str]]:
    """The whole dashboard as (y, x, text, tone) cells. Pure apart from the context.

    Separate from painting so the acceptance tests can read a 120×40 or
    80×24 frame without a terminal.
    """
    from ..columns import clip
    dash = tui.dash
    dash.size = (height, width)
    if not dash.selected:
        snapshot = tui.model.snapshot if isinstance(tui.model.snapshot, dict) else {}
        dash.selected = next((p.get("id") for p in snapshot.get("participants") or []
                              if isinstance(p, dict) and p.get("id")), "") or ""
    poll_station(tui)
    poll_intakes(tui)
    poll_goals(tui)
    _lapse(dash)
    poll_standing(tui)
    key = _frame_key(tui, width, height, now)
    if key == dash.frame_key:
        # NOTHING ON SCREEN COULD HAVE CHANGED, so nothing is laid out again.
        # The loop draws four times a second; rebuilding every panel each
        # time measured 7 ms a frame under the profiler, most of it column
        # arithmetic on text that had not moved.
        return dash.cells
    if dash.cells and key[:-1] == dash.frame_key[:-1]:
        return _step(dash, key)
    ctx = context(tui, now=now)
    dash.scene_part = None
    cells: list[tuple[int, int, str, str]] = []
    model = tui.model
    # EVERY STRING ON THESE ROWS IS SANITISED HERE. The panels go through
    # panels.fit; the title, goal, needs-you strip and foot are drawn by this
    # function, and the title and the batch name are a peer's words – a title
    # holding ESC[2J cleared the screen before this (hostile pass, 2026-12-17).
    from ..terminal_text import display_line
    title = display_line(f" {_title(model, ctx)} · you are {ctx.me_name} · {ctx.daemon_state} ")
    clock = time.strftime("%H:%M", time.localtime(ctx.now))
    bar = clip(title, max(width - len(clock) - 3, 0))
    cells.append((0, 0, bar + "─" * max(width - len(bar) - len(clock) - 2, 0) + " " + clock, "accent"))
    text, tone = goal_panel.line(ctx)
    cells.append((1, 0, clip(display_line(" " + text), width - 1), tone))
    if dash.prompt is not None and dash.prompt_kind == "a" and dash.answer is not None:
        from .answering import form
        strip = form(dash.answer, dash.prompt, width - 2)
    else:
        strip = needs_you.strip(ctx, width - 2, needs_rows(height))
    cells += [(2 + row, 0, clip(display_line(" " + text), width - 1), tone) for row, (text, tone) in enumerate(strip)]
    body_top = HEAD_ROWS - 1 + len(strip)
    body_h = max(height - body_top - FOOT_ROWS, 0)
    current, wrong = tree(dash), health.warnings(ctx)
    wanted = layout.panels_in(current)
    if "health" in wanted and not wrong and (width < 100 or height < 30) and dash.override is None and record() is DEFAULT:
        # AS THE PLAN DREW 80×24: four rows of nothing wrong, each cut at 24 columns, take them from the panels that say
        # something. Key `5` opens it. Only in the layout nobody chose, and never while a line of it is a warning.
        current = layout.without(current, "health") or current
    dash.placed = layout.panels_in(current)
    if dash.focus not in dash.placed and dash.placed:
        dash.focus = dash.placed[0]
    if dash.asked is not None:
        # THE WHOLE BODY, whatever the layout: TIMELINE is not in the default one, and an
        # answer in a panel that is not there would be no answer.
        placements = (layout.Placement("timeline", 0, 0, width, body_h),)
    elif dash.over is not None:
        placements = (layout.Placement(dash.over["name"], 0, 0, width, body_h),)
    elif dash.zoom and dash.focus in dash.placed:
        placements = (layout.Placement(dash.focus, 0, 0, width, body_h),)
    else:
        placements = layout.arrange(current, width, body_h).placements
    if dash.over is None and dash.asked is None and not dash.zoom:
        dash.on_screen = [place.panel for place in placements if place.height > 0 and place.width > 1]
    # OR WHERE EVEN SMALLER A SCREEN HAS DROPPED IT: then the first warning has the foot, which every size has.
    unseen = [text for text, _ in wrong] if "health" in wanted and all(p.panel != "health" for p in placements) else []
    own = _own_panels(tui, placements) if dash.scripts is not None or any(":" in p.panel for p in placements) else None
    for place in placements:
        if place.height <= 0 or place.width <= 1:
            continue
        name = place.panel
        mine = own is not None and ":" in name
        heading = (own.heading(name) if mine else
                   f"SCENE · preview of {dash.over['preview']}" if dash.over is not None and dash.over.get("preview") else
                   tasks_panel.title(ctx) if name == "tasks" else panels.TITLES.get(name, name.upper()))
        marker = "▶ " if name == dash.focus or dash.asked is not None or dash.over is not None else "─ "
        rule = clip(marker + heading + " ", place.width - 1)
        rule += "─" * max(place.width - 1 - len(rule), 0)
        cells.append((body_top + place.y, place.x, rule, "accent" if name == dash.focus else "dim"))
        if mine:
            from ..columns import width as columns
            for row, segments in enumerate(own.lines(name, place.width - 2, place.height - 1)):
                at = place.x + 1
                for text, tone in segments:
                    cells.append((body_top + place.y + 1 + row, at, text, tone))
                    at += columns(text)
            continue
        drawn = _drawn_in(name, ctx, place, body_top)
        if name == "scene":
            dash.scene_part = (ctx, place, body_top, len(cells), len(cells) + len(drawn))
        cells += drawn
    wide = width >= len(KEYS) + 3                           # and one more, for `p resume`
    keys = KEYS if wide else KEYS_SHORT
    from .pausing import paused
    if paused(tui):
        keys = keys.replace("p pause", "p resume")
    if needs_you.questions(ctx):
        keys = "a answer" + keys.removeprefix("Tab").replace(" · c agent", "") if wide else "a answer · " + keys.replace(" · Tab panel", "")
    if dash.prompt is not None and dash.prompt_kind == "a":
        from .answering import foot as of_the_answer
        foot = of_the_answer(dash, width)
    elif dash.prompt is not None and dash.prompt_kind == "p":
        from . import pausing
        foot = pausing.foot(tui, width)
    elif dash.prompt is not None and dash.prompt_kind == "!":
        foot = (f"!{dash.prompt}▏   feedback on seq {dash.feedback_seq}: "
                "helpful|slow|incorrect|redundant|missed [note] · Esc cancels")
    elif dash.prompt is not None and dash.prompt_kind == "?":
        foot = f"?{dash.prompt}▏   a question to the session's record, no model · Esc cancels"
    elif dash.prompt is not None:
        foot = f":{dash.prompt}▏"
    elif dash.asked is not None:
        foot = dash.notice or "↑/↓ scroll · ? ask another · Esc back to the panels · q quit"
    elif dash.over is not None:
        foot = dash.notice or OVER.get(dash.over["name"], "Esc back to the panels · q quit")
    elif unseen and not dash.notice:
        # HOW MANY FIRST: at the end it was cut off on just the screens that this is for.
        foot = f"5 HEALTH{f', {len(unseen)} wrong' if len(unseen) > 1 else ''}: {unseen[0]} · q quit"
    else:
        foot = dash.notice or keys
    cells.append((height - 1, 0, clip(display_line(" " + foot), width - 1), "warn" if dash.notice or foot.startswith("5 HEALTH") else "dim"))
    dash.frame_key, dash.cells = key, cells
    return cells


def _lapse(dash: State) -> None:
    """A notice goes by itself after `NOTICE_S`; while a line is being written, what is said of it stays."""
    if dash.notice != dash.noticed[0]:
        dash.noticed = (dash.notice, time.monotonic())
    elif dash.notice and dash.prompt is None and not dash.going and time.monotonic() - dash.noticed[1] >= NOTICE_S:
        dash.notice, dash.noticed = "", ("", 0.0)


def _title(model: Any, ctx: Any) -> str:
    """The session's title; where it has none but its id, the project first, as this viewer's own row names it."""
    title = str(model.title())
    if title != str(ctx.snapshot.get("session_id") or getattr(model.profile, "session_id", "")):
        return title
    repo = next((p.get("repo") for p in ctx.snapshot.get("participants") or [] if isinstance(p, dict) and p.get("id") == ctx.me_id), "")
    return f"{repo} · {title}" if isinstance(repo, str) and repo else title


def _drawn_in(name: str, ctx: Any, place: Any, top: int) -> list[tuple[int, int, str, str]]:
    return [(top + place.y + 1 + row, place.x + 1, text, tone)
            for row, (text, tone) in enumerate(panels.render(name, ctx, place.width - 2, place.height - 1))]


def _step(dash: State, key: tuple) -> list[tuple[int, int, str, str]]:
    """The same frame with the scene one step on, AND NOTHING ELSE LAID OUT AGAIN. Twice a second every panel was, for the one that
    moves: 1.43% of a core where the plan allows 1.0 (2026-12-24, eight participants, 120×40)."""
    from dataclasses import replace
    dash.frame_key = key
    if dash.scene_part is not None:                         # placed, and yet not on screen while one panel is zoomed
        ctx, place, top, at, until = dash.scene_part
        drawn = _drawn_in("scene", replace(ctx, tick=key[-1]), place, top)
        dash.cells = [*dash.cells[:at], *drawn, *dash.cells[until:]]
        dash.scene_part = (ctx, place, top, at, at + len(drawn))
    return dash.cells


def _status_key(status: Any) -> str:
    if not isinstance(status, dict):
        return ""
    # OF THE REVIEWS, WHAT HEALTH DRAWS (`health._looked`) and not the whole: `due_at` is worked
    # out again at each write and differs by a millisecond, which is a frame every three seconds.
    review = status.get("review") if isinstance(status.get("review"), dict) else {}
    # AND OF THE TUNNEL WHAT IS SAID OF IT: its `age` is another at every write of the file, and no panel draws it.
    tunnel = status.get("tunnel")
    tunnel = [tunnel.get(k) for k in ("state", "kind", "error")] if isinstance(tunnel, dict) else tunnel
    return repr([*(status.get(k) for k in ("operations", "providers", "diagnostics", "tunnel_state")), tunnel,
                 *(review.get(k) for k in ("every", "began_at", "complete"))])


def _moving_key(status: Any, now: float) -> tuple:
    """What a panel draws that moves while every file and every poll stands still.

    The hub's «next try in 12s» (`needs_you.outbox`) counts by the second, and
    HEALTH falls back to THIS process's diagnostics when the daemon reports
    none (`health._record`). Neither was in the key; both were drawn fresh only
    because the one-second refresh used to repaint everything for nothing.
    """
    status = status if isinstance(status, dict) else {}
    box = status.get("operations")
    until = box.get("deferred_until") if isinstance(box, dict) and box.get("queued") else None
    # Bounded above: int() of an infinity raises, and nothing guards the key.
    left = int(until - now) if type(until) in (int, float) and now < until < 1e12 else None
    if isinstance(status.get("diagnostics"), dict):
        return (left,)
    try:
        from .. import diagnostics
        own = diagnostics.status()
    except Exception:  # noqa: BLE001 – as in context(): no figures, no line
        own = {}
    return (left, *(own.get(k) for k in ("recording", "lost", "queue_dropped", "cap_dropped", "last_error")))


class _Same:
    """An object in the frame key, equal only to itself – and kept alive by it.

    NOT ITS `id()`. An address is free again once its object is collected, and
    while another view is open the snapshot is replaced over and over with no
    dashboard drawn to notice: of 99 replacements in a row, 49 had the address
    of the one last drawn (review R7C-15), and coming back to the dashboard
    showed the old frame until something else moved, up to 30 s. An object the
    key still holds cannot give its address away."""

    __slots__ = ("held",)

    def __init__(self, held: Any) -> None:
        self.held = held

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Same) and self.held is other.held

    __hash__ = None                         # type: ignore[assignment]


def _frame_key(tui, width: int, height: int, now: float | None) -> tuple:
    """Everything a frame is built from, cheaply. Equal keys, equal frames.

    The snapshot, the participant's own figures and what the polls read are
    replaced only when their content changed (`Model.refresh_side`, `_drawn`),
    so their identity stands for their content; ages on screen move with a
    30-second bucket, a countdown by the second (`_moving_key`); the scene,
    when it is placed, moves with its frame number, WHICH IS THE LAST OF THE KEY:
    where only that differs, only the scene is drawn again (`_step`). So what else a
    scene is drawn from stands before it: which scene, and whether it moves at all.
    """
    from ..config import load_config
    from . import pausing
    from .scenes import frame_tick, reduced_motion
    model, dash = tui.model, tui.dash
    events = model.events
    now = time.time() if now is None else now
    config = load_config()
    scene = "scene" in layout.panels_in(tree(dash, config))
    still = scene and reduced_motion()
    dash.layout_read = repr(config.get("dashboard_layout"))
    return (width, height, dash.focus, dash.zoom, dash.blocked_only, dash.selected, dash.notice,
            _Same(model.snapshot), _Same(getattr(model, "own_stats", None)), _Same(dash.recap),
            # The daemon's status.json figures the panels draw, BY CONTENT: the
            # viewer re-reads that file every refresh into a new dict, so its
            # identity would rebuild every frame. Four small values; the
            # station's dict is replaced only when it changed, so its identity serves.
            _status_key(getattr(model, "status", None)), _Same(dash.station), _Same(dash.intakes),
            _Same(dash.held_goals), _Same(dash.own_names), _Same(dash.own_agents), _Same(dash.offers), _Same(dash.reviews),
            _Same(dash.disputes), _Same(dash.standing), repr(config.get("team_remote")), _moving_key(getattr(model, "status", None), now),
            events[-1].seq if events else None, len(events),
            dash.layout_read, _Same(dash.override), dash.prompt, dash.prompt_kind, _Same(dash.answer), dash.answer_asked, _Same(dash.queued_answers),
            # WHICH OF ITS TWO QUESTIONS `p` ASKS: without it the foot went on asking the one while Enter meant the other.
            dash.pausing, pausing.paused(tui), _Same(dash.pause_asked), dash.pause_anew,
            _Same(dash.asked), dash.asked_up, _Same(dash.over), dash.over and dash.over["up"], dash.scripts.revision if dash.scripts is not None else 0,
            model.state() if hasattr(model, "state") else "", int(now // 30),
            still, str(config.get("dashboard_scene")) if scene else "",
            frame_tick(time.monotonic(), 2, dash.started) if scene and not still else 0)


def draw(tui, win, height: int, width: int) -> None:
    from . import tui as T
    for y, x, text, tone in frame(tui, width, height):
        if y >= height or x >= width:
            continue
        pair = getattr(T, TONES.get(tone, "C_TEXT"))
        attr = curses.color_pair(pair) | (curses.A_BOLD if tone in ("accent", "bold") else 0)
        try:
            win.addnstr(y, x, text, max(width - x - (1 if y == height - 1 else 0), 0), attr)
        except curses.error:
            pass
    tui.dash.layout_drawn = tui.dash.layout_read


def commands(dash: State):
    if dash.commands is None:
        from .layout_commands import Commands

        def applied(record):
            dash.override = record
        dash.commands = Commands(default=DEFAULT, on_apply=applied, drawn=lambda: dash.layout_drawn)
    return dash.commands


def handle_prompt(tui, key: int) -> None:
    """The `:` line: typed layout commands. Every key is text here; Esc closes it."""
    dash = tui.dash
    if key == 27:
        dash.prompt = None
    elif key in (10, 13, curses.KEY_ENTER):
        text, dash.prompt = dash.prompt or "", None
        if text.strip() and dash.prompt_kind == "!":
            dash.notice = feedback(tui, text)
        elif text.strip() and dash.prompt_kind == "?":
            from . import ask_record
            dash.notice = ask_record.ask(tui, text)
        elif text.strip():
            dash.notice = _of_a_scene(dash, text.split()) or commands(dash).run(text)
    elif key in (8, 127, curses.KEY_BACKSPACE):
        dash.prompt = (dash.prompt or "")[:-1]
    elif 32 <= key < 127 and len(dash.prompt or "") < 200:
        dash.prompt = (dash.prompt or "") + chr(key)


def _of_a_scene(dash: State, words: list[str]) -> str:
    """`:preview NAME` and `:reset scene`, by the code of `collab scene preview` and `use`; "" for any other line."""
    from .. import scene_cli
    from .scenes import DEFAULT as BUILT_IN, SceneError
    try:
        if words == ["reset", "scene"]:
            return scene_cli.use(BUILT_IN)
        if words[:1] == ["preview"]:
            if len(words) != 2:
                return "preview NAME: a built-in, or a file in `scenes/`; `collab scene list` names them"
            scene_cli.previewed(words[1], 60)               # said here, and not over the panels, where it is no scene
            dash.over, dash.asked = {"name": "scene", "preview": words[1], "up": 0, "above": 0}, None
            return f"made-up events · `collab scene use {words[1]}` draws it · Esc back"
    except SceneError as exc:
        return f"{words[-1]}: {exc}"
    return ""


def feedback(tui, text: str) -> str:
    """`!slow felt stuck`: the kind is the first word; the rest is the person's own note."""
    from .. import feedback_cli
    kind, _, note = text.strip().partition(" ")
    if kind not in feedback_cli.KINDS:
        return f"feedback is one of {', '.join(feedback_cli.KINDS)} – nothing recorded"
    try:
        event = next((e for e in tui.model.events if getattr(e, "seq", None) == tui.dash.feedback_seq), None)
        entry = feedback_cli.record(tui.model.profile.dir, kind, seq=tui.dash.feedback_seq, note=note,
                                    op=feedback_cli.op_of(event))
    except (ValueError, OSError) as exc:
        return f"feedback not recorded: {exc}"
    return f"recorded {kind} on seq {tui.dash.feedback_seq} ({entry['id']}) – `collab feedback draft` shows it"


#: THE KEYS THAT OPEN SOMETHING OR ACT, which none of the letters of a line that came all at once may be. A line of a
#: program's, or a paste into the wrong window, acted by its letters: its «m» opened the composer, the rest of it was a message
#: there, and an Enter a moment later sent it to the room.
#:
#: | opens or acts: never by a line    | only shows or moves: always            |
#: |-----------------------------------|----------------------------------------|
#: | `m` composer · `a` answer         | arrows, `j` `k`, page keys             |
#: | `:` layout · `!` feedback · `?` ask | Tab, `1`–`5`, `z`, `b`               |
#: | `s` starts an agent · `c` goes to its window | Esc, the wheel              |
#: | `r` runs a script · `p` pause · `u` undo |                                 |
#: | `q` ends the viewer               |                                        |
#:
#: EACH WAITS `answering.APART_S`, 20 ms, for another behind it before it does what it does (`doubtful`, `tui.more_behind`): «q»
#: and, 5 ms later, «uit what you do» ended the viewer, and a program that types a key every 12 ms started an agent by the «s» of
#: «stop it». None of that can be taken back, and what `m` or `:` opens stood open behind a slow frame.
#: A HELD ARROW repeats every 30 ms, and when the screen is slow several wait at once: so what only moves is never asked.
#: `u` that comes sooner after the last `u` is the same press.
UNDO_APART_S = 0.7
ACTS = frozenset(map(ord, "ma:!?scrpuqQ"))


def writing(tui) -> bool:
    """Is a composer or a line open? Then what comes is text for it."""
    composer = getattr(tui, "composer", None)
    return tui.dash.prompt is not None or composer is not None and composer.is_open


def doubtful(tui, key: int, waited: bool = False) -> bool:
    """Is it to be looked at what comes behind this key, before it is anybody's? A key that acts, while nothing is open; any key
    right after the one that opened something. AND NEVER ONE THAT GOES INTO WHAT IS OPEN SINCE LONGER: a paste into it is text,
    and one that began with «p» or «s» closed the line that a person had just opened for it (2026-12-27, in a real terminal)."""
    from . import answering, pausing
    if tui.dash.prompt is not None and tui.dash.prompt_kind in ("p", "a") and key == pausing.YES:
        return True                                         # the yes, too, counts only by itself
    return answering.just_opened(tui.dash, waited) if writing(tui) else key in ACTS


def taken(tui, key: int) -> bool:
    """Is this key one of a line that came all at once, and not the person's? Then nothing else has it. Asked of every key,
    before the composer and before anything here (`Tui.handle`). WHERE SOMETHING IS OPEN, a composer or a line, everything
    that comes is text for it, a paste above all."""
    from . import answering
    dash = tui.dash
    dash.alone = alone = answering.alone(tui)
    if answering.opened_by_a_line(tui, alone):
        return True
    if alone or key not in ACTS or writing(tui):
        return False
    answering.drop(dash)
    return True


def handle(tui, key: int, *, asked: bool = False) -> bool:
    """Dashboard keys. True when the key was the dashboard's. `asked`: `taken` was, by whoever calls."""
    dash = tui.dash
    from . import answering
    if not asked and taken(tui, key):
        return True
    alone = dash.alone
    if dash.prompt is not None and dash.prompt_kind == "a":
        answering.handle(tui, key, alone)
        return True
    if dash.prompt is not None and dash.prompt_kind == "p":
        from . import pausing
        pausing.handle(tui, key, alone)
        return True
    if dash.prompt is not None:
        handle_prompt(tui, key)
        return True
    if key not in answering.ENTER:
        dash.notice = ""        # AN ENTER IS A KEY FOR NOTHING HERE, and comes 0.2 s after a line: with it went what was said of that

    def shut() -> None:
        dash.prompt = None
    if key == ord("?"):
        dash.prompt, dash.prompt_kind = "", "?"
        answering.opened(tui, shut)
        return True
    if dash.asked is not None:
        from . import ask_record
        if ask_record.handle(dash, key):
            return True
    if key == ord(":"):
        dash.prompt, dash.prompt_kind = "", ":"
        answering.opened(tui, shut)
        return True
    if key == ord("a"):
        if alone:                                       # and not a letter of a line that something typed in here
            answering.begin(tui)
        return True
    if key == ord("!"):
        # Feedback on the event in front of the person NOW: the newest one
        # this viewer may see, fixed when the line opens so an event arriving
        # while they type does not take the mark.
        from . import panels
        ctx = context(tui)
        # OF THOSE THAT ARE ON THE SCREEN: CONVERSATION leaves out what only carries another along, and a mark on a
        # step nobody was shown says nothing of what the person means.
        steps = "timeline" in dash.on_screen or dash.over is not None and dash.over["name"] == "timeline"
        shown = [e for e in (panels.visible(ctx) if steps else told.shown(ctx)[0]) if getattr(e, "seq", None)]
        if not shown:
            dash.notice = "no event to give feedback on yet – `collab feedback --missing \"…\"` marks a gap"
            return True
        dash.prompt, dash.prompt_kind, dash.feedback_seq = "", "!", shown[-1].seq
        answering.opened(tui, shut)
        return True
    if dash.over is not None:
        step = {curses.KEY_UP: 1, ord("k"): 1, curses.KEY_DOWN: -1, ord("j"): -1, curses.KEY_PPAGE: 10, curses.KEY_NPAGE: -10}.get(key)
        if key == 27 or FOCUS_KEYS.get(key) == dash.over["name"]:
            dash.over = None
            return True
        if step is not None:
            dash.over["up"] = max(0, min(dash.over["up"] + step, dash.over.get("above", 0)))
            return True
        if key in (9, curses.KEY_BTAB, ord("z")) or key in FOCUS_KEYS:
            dash.over = None                            # and then does what it does
            if key == ord("z"):
                return True
    placed = dash.placed or ["team"]
    if key in (9, curses.KEY_BTAB):
        index = placed.index(dash.focus) if dash.focus in placed else 0
        dash.focus = placed[(index + (1 if key == 9 else -1)) % len(placed)]
    elif key in FOCUS_KEYS:
        wanted = FOCUS_KEYS[key]
        if wanted in dash.on_screen and wanted != "timeline":
            dash.focus = wanted
        else:
            # OVER THE OTHERS, whatever the layout and the size: «not in this layout» was no answer to who wanted to see it.
            dash.over = {"name": wanted, "up": 0, "above": 0}
    elif key == ord("z"):
        dash.zoom = not dash.zoom
    elif key == ord("b"):
        dash.blocked_only = not dash.blocked_only
        if dash.blocked_only and "tasks" in placed:
            dash.focus = "tasks"
    elif key == ord("r") and ":" in dash.focus:
        ran = dash.scripts is not None and dash.scripts.again(dash.focus)
        dash.notice = f"{dash.focus} runs again" if ran else f"{dash.focus} is not on screen"
    elif key == ord("p"):
        from . import pausing
        pausing.begin(tui)
    elif key == ord("u"):
        # A HELD KEY IS ONE DECISION. It repeats every 30 ms, and took back all ten saved layouts in 0.4 s, with no way forward again;
        # the first repeat comes up to 0.66 s after the press.
        held, dash.undo_at = time.monotonic() - dash.undo_at < UNDO_APART_S, time.monotonic()
        dash.notice = "one step at a time: let go of u, and press it again for the next" if held else commands(dash).run("undo")
    elif key == ord("s") and any(row.get("goal_id") for row in dash.held_goals.get("to_start") or []):
        # THE ONE THAT IS NAMED FIRST ON THE SCREEN NOW, and off the UI thread, as below.
        if dash.going:
            dash.notice = "still at the last one"
        else:
            dash.going, waits = True, next(row for row in dash.held_goals["to_start"] if row.get("goal_id"))
            dash.notice = f"starting {str(waits.get('name'))[:32]}…"

            def begin() -> None:
                try:
                    dash.notice = start_for_goal(tui.model.profile, waits)
                except Exception as exc:  # noqa: BLE001 – as below
                    dash.notice = f"it could not be started: {type(exc).__name__}"
                finally:
                    dash.going = False
            threading.Thread(target=begin, name="collab-dashboard-start", daemon=True).start()
    elif key == ord("c"):
        # OFF THE UI THREAD. The lookup asks the station (a 2 s connect and a
        # 5 s exchange at worst) and then tmux; on the keypress thread a hung
        # station froze the whole viewer for seven seconds. The answer lands
        # in the notice, which the frame key watches.
        if dash.going:
            dash.notice = "still looking up the last agent's window"
        else:
            dash.going = True
            dash.notice = "looking up the agent's window…"

            def look() -> None:
                try:
                    dash.notice = go_to_agent(tui)
                except Exception as exc:  # noqa: BLE001 – the reason, never a dead thread's silence
                    dash.notice = f"cannot go to that window: {type(exc).__name__}"
                finally:
                    dash.going = False
            threading.Thread(target=look, name="collab-dashboard-focus", daemon=True).start()
    elif key in (curses.KEY_UP, curses.KEY_DOWN, ord("k"), ord("j")) and dash.focus == "team":
        people = [p.get("id") for p in (tui.model.snapshot.get("participants") or [])
                  if isinstance(p, dict) and p.get("id")]
        if people:
            at = people.index(dash.selected) if dash.selected in people else 0
            step = -1 if key in (curses.KEY_UP, ord("k")) else 1
            dash.selected = people[(at + step) % len(people)]
    else:
        return False
    return True


def start_for_goal(profile: Any, waits: dict[str, Any]) -> str:
    """`s`: the agent that a goal of another side waits for (`auto_start.for_a_person`), started because A PERSON ASKED.

    FOR THAT ONE GOAL, in the words it has now, to an agent that runs too. The agent stays one that is ended by itself and that
    is given nothing else of other sides; it is not counted as the one at a time. The reason together with a goal is what the
    station knows the key by (`station._by_key`): no command sends the two."""
    from .. import launch_cli
    from .. import orchestration_schema as schema
    from .auto_start import for_a_person
    if not any(all(row.get(k) == waits.get(k) for k in ("goal_id", "revision", "participant")) for row in for_a_person(profile)):
        return f"goal {waits['goal_id']} was changed or taken back since it was shown: look again"
    op = launch_cli._with_policy(profile, {"op_id": schema.new_op_id(), "kind": "wake.request", "session": profile.session_id,
                                           "target": {"participant": waits["participant"]},
                                           "body": {"reason": "human", "goal_id": waits["goal_id"], "revision": waits["revision"]}})
    state, said = launch_cli.request(profile, op)
    lines = [said]
    if state in launch_cli.IN_FLIGHT:
        launch_cli._settle(profile, op["op_id"], str(waits.get("name") or ""), lines.append)
    return " ".join(lines[-1].split())


def go_to_agent(tui) -> str:
    """`c`: the selected local agent's window, through the station. A reason, never a guess.

    The station knows which window it opened for which participant; the
    viewer does not, and a name match would be a guess. So: the station's
    status, the slot whose participant id is the selection, its recorded
    identity, the terminal the CLI verified, and the backend's own
    identity-checked focus. Any missing link is said in one line.
    """
    from .station_ipc import StationClient, StationError
    from .terminal_backend import BackendError, WindowIdentity, backend_for
    from .terminal_context import TerminalContext
    model = tui.model
    selected = tui.dash.selected
    person = next((p for p in model.snapshot.get("participants") or []
                   if isinstance(p, dict) and p.get("id") == selected), None)
    if person is None:
        return "choose an agent in the team panel first (↑/↓)"
    # A peer's name is clipped here, so a long one cannot push the reason
    # off the end of the one line it is shown on.
    from ..columns import clip
    from ..terminal_text import display_line
    name = clip(display_line(person.get("name") or selected), 32)
    from ..peers import machine_id
    if not person.get("machine_id") or person.get("machine_id") != machine_id():
        return f"{name} is not on this machine; it has no window here"
    session = model.profile.session_id
    try:
        status = StationClient.connect(session).status()
    except (StationError, ValueError, OSError) as exc:
        return f"no station is running for this session, so {name}'s window is unknown ({exc})"
    slot = next((s for s in status.get("slots") or []
                 if isinstance(s, dict) and s.get("participant_id") == selected), None)
    if slot is None or not isinstance(slot.get("identity"), dict):
        return f"the station has no window recorded for {name}"
    try:
        context = TerminalContext.from_dict(status.get("terminal") or {})
        backend = backend_for(context, session=session)
        outcome = backend.focus(WindowIdentity.from_dict(slot["identity"]))
    except (ValueError, BackendError) as exc:
        return f"cannot go to {name}'s window: {exc}"
    return outcome.reason
