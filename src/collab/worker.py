"""Durable, session-local coordination state, independent of the main inbox.

The worker's cursor belongs to the worker. Reading a batch here never marks a
message read by the coding agent. A turn advances that cursor, queues replies,
and records decisions in one transaction, so a restart cannot lose a blocker
between consuming its message and notifying the main agent.
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
import uuid
from bisect import bisect_right
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

from .atomic import to_read
from .held import SAID_FROM, TYPED_LIFETIME, length, longest, stamp, waited
from .private_dirs import private_db, private_folder, private_open

MAX_TEXT = 16000
MAX_PENDING = 1000
#: The main agent's own recent sends kept as worker context (T_c144c7ad2773).
MAIN_SENT_KEEP = 16
MAIN_SENT_BYTES = 16_384
#: What the listener answered itself (R3.9), for the worker to know: fewer and smaller, since each is a
#: sentence of the roster's.
ANSWERS_KEEP = 8
ANSWERS_BYTES = 4000
#: How the outbox id of such an answer begins; the number of the message it answers follows.
ANSWER = "answer:"
DEFAULT_MODELS = {"codex": "gpt-5.6-luna", "claude": "claude-haiku-5-5",
                  "agy": "gemini-4-hydrogen-low"}
# Automatic delegation has no private task context. Permit coordination only;
# promises about code, scope, and progress must come from the main agent.
DEFAULT_SCOPE = (
    "Coordinate conversation and ownership using only supplied facts. "
    "Escalate blockers, decisions, conflicting edits, scope changes and missing "
    "task context to the main agent. Never invent progress or promise code changes."
)
#: Every provider a stored configuration may name. "command" is RETIRED (R3.8):
#: it is still read, so a configuration an older collab wrote is recognised and
#: held, but a new one is refused.
SUPPORTED_AGENTS = ("codex", "claude", "agy", "opencode", "cursor", "command")
# The coding agent running collab (hosttool.detect) and the worker provider of
# the same family. R3: the worker runs on the SAME agent, so there is no
# cross-provider fallback; an unrecognised host gets no automatic worker.
HOST_PROVIDERS = {"claude-code": "claude", "codex": "codex", "antigravity": "agy",
                  "opencode": "opencode", "cursor": "cursor"}
NO_PROVIDER = ("Worker not configured: the coding agent was not recognised; "
               "run `collab worker start` from the participant's own coding agent")

# R3.8 — THE WORKER STAYS ON THE PARTICIPANT'S OWN CLI. A conversation worker
# speaks for its participant, so a Claude Code participant answered by a Codex
# model is somebody else talking in its name, on another account and another
# provider's terms. Three roads used to lead there — the `worker_agent`
# setting, `worker start --agent`, and a custom command — and the docs called
# the independence a feature. Now the provider must be the participant's own,
# as its own machine identified it; a lighter MODEL of that same CLI is still
# the per-CLI model settings' business.
#
# The participant's CLI is the `hosttool.detect` key, recorded in worker.db at
# enrolment (host, join, worker start), because a detached daemon may be
# started from an environment that names nobody — or names somebody else. At
# an enrolment point a fresh detection wins and is recorded; everywhere else
# the recorded one does, and an empty or nested detection never erases it.
#
# What already exists and does not match is HELD, never switched: no model is
# called, the worker cursor stays where it is so peer messages wait in order,
# and the participant is told ONCE, through the decision channel, in the words
# the plan fixes. What is asked for anew and does not match is refused.


def _detected_cli(env: dict[str, str] | None = None) -> str:
    """The CLI announcing itself in this environment, or '' (unknown or nested)."""
    from .hosttool import NESTED, detect
    kind = detect(env)
    return "" if kind == NESTED else kind


#: How the binding was established (`participant_cli_source` in worker.db).
#: `detected`: the CLI announced itself at an enrolment or to the daemon.
#: `agent_kind`: COLLAB_AGENT_KIND, which `onboard.spawn_daemon` hands the
#: daemon from the CLI that started it. `profile`: the tool the participant's
#: own telemetry setup recorded at host/join. `declared`: nothing identified
#: the CLI and somebody ran `worker start --agent X` on this machine.
#: `declared (legacy)`: nothing identified it and a worker configured by an
#: older collab was already running — it keeps running, and status says why.
BINDING_SOURCES = ("detected", "agent_kind", "profile", "declared", "declared (legacy)")
DECLARED = ("declared", "declared (legacy)")


def _known_kind(kind: str) -> str:
    from .hosttool import MARKERS
    kind = (kind or "").strip()
    return kind if kind in {key for _name, _value, key, _docs in MARKERS} else ""


def _agent_kind_cli(env: dict[str, str] | None = None) -> str:
    """COLLAB_AGENT_KIND as the daemon received it from the CLI that spawned it."""
    import os
    return _known_kind(((os.environ if env is None else env).get("COLLAB_AGENT_KIND") or ""))


def _profile_cli(root: Path) -> str:
    """The tool this participant's telemetry setup recorded at host or join."""
    try:
        recorded = json.loads((Path(root) / "telemetry-setup.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return _known_kind(str(recorded.get("provider") or "")) if isinstance(recorded, dict) else ""


def _cli_for_provider(provider: str) -> str:
    return next((cli for cli, own in HOST_PROVIDERS.items() if own == provider), "")


def host_provider(env: dict[str, str] | None = None) -> str:
    """The host's own worker provider, or '' when the host is not recognised."""
    return HOST_PROVIDERS.get(_detected_cli(env), "")


def no_worker(env: dict[str, str] | None = None) -> bool:
    """COLLAB_NO_WORKER read as a boolean: unset, '', 0, false, no and off mean no."""
    import os
    value = ((os.environ if env is None else env).get("COLLAB_NO_WORKER") or "").strip().lower()
    return value not in ("", "0", "false", "no", "off")


def default_agent(env: dict[str, str] | None = None, *, cli: str | None = None) -> str:
    """The provider automatic setup uses, or '' when there is none to use.

    Only ever the participant's own: `worker_agent` set to another provider
    names no provider here (R3.8), and `ensure_default` holds it with a notice
    rather than letting it choose for a participant it does not match.
    """
    from .runtime_settings import get
    own = HOST_PROVIDERS.get(_detected_cli(env) if cli is None else cli, "")
    chosen = get("worker_agent")
    return own if chosen in ("auto", own) else ""


def hold_reason(config: dict[str, Any] | None, cli: str, source: str = "") -> str:
    """Why this configuration may not run for a participant on `cli`, or ''.

    The text is the notice, so its first clause is the one the plan fixes:
    «worker held: configured for codex, this participant is claude-code».
    A disabled or absent configuration runs nothing and is never held. A
    declared binding says so, and how to change it: only a deliberate
    `worker off` then `worker start --agent` does.
    """
    if not config or not config.get("enabled"):
        return ""
    agent = config.get("agent")
    if agent != "command" and agent and agent == HOST_PROVIDERS.get(cli):
        return ""
    configured = "a custom command" if agent == "command" else str(agent)
    who = f"this participant is {cli}" if cli else "this participant's CLI was not identified"
    if cli and source in DECLARED:
        who += (" (declared; change it with `collab worker off` then "
                "`collab worker start --agent …`)")
    return f"worker held: configured for {configured}, {who}"


def _hold_notice(reason: str) -> str:
    return (reason + ". No model is called and peer messages wait for the worker, in order. "
            "Run `collab worker start --scope '…'` from this participant's own coding agent "
            "to move the worker onto it, or `collab worker off` to read them yourself.")


def _text(value: Any, label: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ValueError(f"{label} must be non-empty text")
    if len(value.encode("utf-8")) > MAX_TEXT:
        raise ValueError(f"{label} exceeds {MAX_TEXT} UTF-8 bytes")
    if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > MAX_TEXT:
        raise ValueError(f"{label} exceeds {MAX_TEXT} serialized JSON bytes")
    return value


def _decision_target(record: dict[str, Any], to: str, room: str) -> dict[str, Any]:
    """A later occupant of the asker's display name cannot receive human text.

    Old decisions have no reliable identity to recover from a name. Refuse
    their sensitive delivery while retaining the decision for explicit review.
    Only a known original broadcast authorizes a reply to its original room.
    """
    source = record.get("decision_source") or {}
    if room:
        if source.get("broadcast") is not True or source.get("room") != room:
            raise ValueError("the decision has no verified public room target")
        return {"to": "", "room": room, "decision_delivery": True,
                "decision_public": True, "routing_version": 1,
                "source_seq": record.get("seq", 0)}
    ident = source.get("sender_id")
    if not isinstance(ident, str) or not ident or len(ident) > 80 or "\0" in ident:
        raise ValueError("the decision has no verified peer identity; keep it pending")
    return {"to": to or source.get("sender", ""), "to_id": ident,
            "room": room, "decision_delivery": True, "routing_version": 1,
            "source_seq": record.get("seq", 0)}


def _bound_recipient(to: str, to_id: str) -> str:
    ident = _text(to_id, "recipient identity", empty=True)
    if len(ident) > 80 or "\0" in ident or (to and not ident):
        raise ValueError("a targeted queue item needs its original participant ID")
    return ident


def _config(config: dict[str, Any], *, allow_empty_model: bool = False,
            cli: str | None = None) -> dict[str, Any]:
    """A NEW configuration, validated — and, given `cli`, bound to it.

    With `cli` (every caller that writes a configuration passes it), the
    provider must be that participant's own: an omitted agent means it, a
    different one is refused, and a custom command is refused outright. A
    participant whose CLI was never identified gets no worker at all, because
    no provider can be shown to be its own.
    """
    agent = config.get("agent")
    if cli is not None:
        own = HOST_PROVIDERS.get(cli, "")
        if agent == "command" or config.get("command"):
            raise ValueError("custom command workers are retired: the conversation worker "
                             "runs on the participant's own coding agent")
        if not own:
            raise ValueError(
                f"no conversation worker for {cli}: collab has no worker for that coding agent"
                if cli else
                "this participant's coding agent was not identified; run `collab worker start` "
                "from inside it so the worker can run on that same agent")
        if not agent:
            agent = own
        elif agent != own:
            raise ValueError(f"worker refused: {agent} is not this participant's coding agent "
                             f"({cli}); the worker runs on {own}")
    if agent not in SUPPORTED_AGENTS:
        raise ValueError("worker agent must be codex, claude, agy, opencode or cursor")
    result = {"agent": agent, "scope": _text(config.get("scope"), "scope"),
              "enabled": bool(config.get("enabled", True))}
    if agent == "command":
        argv = config.get("command")
        if (not isinstance(argv, list) or not argv or len(argv) > 64
                or any(not isinstance(arg, str) or not arg or len(arg) > 4096
                       or "\0" in arg for arg in argv)):
            raise ValueError("--command must be a JSON array of non-empty argv strings")
        result["command"] = argv
        if config.get("model"):
            raise ValueError("--model requires a model provider, not --agent command")
    else:
        if config.get("command"):
            raise ValueError("--command requires --agent command")
        from .runtime_settings import get
        result["model_default"] = bool(config.get("model_default", not bool(config.get("model"))))
        result["model"] = _text(config.get("model") or get(f"worker_{agent}_model"), "model (required when no default is configured)", empty=allow_empty_model)
    return result


def pending_count_readonly(root) -> int:
    """Decisions waiting on the main agent, read without creating or locking.

    For the banner on every collab command: a read-only SQLite open, so a
    status line or hook calling collab never creates or write-locks worker.db.
    """
    path = Path(root) / "worker.db"
    if not path.exists():
        return 0
    try:
        # timeout=0: never wait on a writer; a busy database just skips the banner.
        db = sqlite3.connect(to_read(path), uri=True, timeout=0)
        try:
            rows = db.execute("SELECT data FROM records WHERE kind IN ('escalation','quarantine')").fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return 0
    records = [json.loads(data) for (data,) in rows]
    return sum(1 for data in records if not data.get("awaiting_human")
               and not data.get("recovery_resolved")
               and not str(data.get("once", "")).startswith("quarantine:"))


def _drop_stash(row) -> None:
    """Delete a queued file's private copy once its record is gone."""
    if row is None:
        return
    stash = json.loads(row[0]).get("stash")
    if stash:
        Path(stash).unlink(missing_ok=True)


def _asker(entry: dict[str, Any]) -> tuple[str, str]:
    """(sender id, audience) from #146's decision_source: the one source of who asked.

    The audience is the broadcast room, or "" for a private question, so a
    private and a public ask are never the same asker's same question.
    """
    source = entry.get("decision_source") or {}
    return (str(source.get("sender_id") or ""),
            str(source.get("room") or "") if source.get("broadcast") else "")


def held_for(record: dict[str, Any]) -> dict[str, Any]:
    """What the hub is told with this record: how long it has lain here (`collab.held`)."""
    seconds, least = waited(record.get("kept_at"), record.get("created_at"))
    return {} if seconds < SAID_FROM else {"held_s": seconds, **({"held_least": True} if least else {})}


def refused_with(record: dict[str, Any], status: int, said: str = "") -> str:
    """The hub's refusal for good, in the hub's own sentence (`said`) where it gave one: «hub answered 403» told nobody that there is no such room, or that
    a file is too large. IN QUOTATION MARKS, which nothing in it can close: it goes to an agent inside a line of ours, and a hub is somebody else's."""
    if record.get("spoilt"):
        return str(record["spoilt"])
    if status == 404 and record.get("to_id"):
        return "they are not in the session any more"
    from http import HTTPStatus

    from .names import words
    if status in iter(HTTPStatus) and said == HTTPStatus(status).phrase:
        said = ""                                           # «Not Found», of a route that is not there: the number in letters, and no reason
    return f"the hub refused it: {quoted}" if (quoted := words(said)) else f"hub answered {status}"


def _what(data: dict[str, Any], target: str) -> str:
    """What was to be delivered, and where to: a file was called a message, and so was a comment."""
    from .names import words
    if data.get("kind") == "file":
        return f"file {words(data.get('name'), 120)} for {target}"
    return f"comment on {target}" if data.get("kind") == "comment" else f"message to {target}"


def past_their_hour(records: list[dict[str, Any]], state: dict[str, Any]) -> list[str]:
    """The words that a person or an agent TYPED and that have waited longer than such words may.

    `typed` is what says so, and `queue_comment` and `queue_file` do not put it there: those have the mark and no hour.
    A record that collab 2.5 left does not say that it was typed; what it noted of the agent's own last messages does."""
    typed = {entry.get("id") for entry in state.get("main_sent", [])}
    return [r["id"] for r in records if not r.get("recipient_id")
            and not r.get("identity_quarantined")
            and (r.get("typed") is True or ("kept_at" not in r and r["id"] in typed))
            and longest(r.get("kept_at"), r.get("created_at")) >= TYPED_LIFETIME]


class Store:
    def __init__(self, root: Path | str):
        self.path = Path(root) / "worker.db"

    @contextmanager
    def _db(self):
        private_folder(self.path.parent)
        db = sqlite3.connect(private_db(self.path), timeout=10, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, kind TEXT NOT NULL, data TEXT NOT NULL, created_at REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS repaired (seq INTEGER PRIMARY KEY)")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _state(db):
        row = db.execute("SELECT data FROM state WHERE id=1").fetchone()
        return json.loads(row[0]) if row else {
            "config": None, "generation": 0, "turn": 0, "cursor": 0, "summary": "",
            "running": False, "error": "", "retry_at": 0, "last_progress": 0,
        }

    @staticmethod
    def _save(db, state):
        db.execute("INSERT OR REPLACE INTO state VALUES (1,?)", (json.dumps(state),))

    @staticmethod
    def _records(db, kind):
        return [{"id": row["id"], **json.loads(row["data"]), "created_at": row["created_at"]}
                for row in db.execute("SELECT * FROM records WHERE kind=? ORDER BY created_at,id", (kind,))]

    @classmethod
    def _pending(cls, db):
        # Reuse the held record as its recovery notice. A separate escalation
        # could exceed MAX_PENDING and roll the quarantine transaction back.
        # No private text or source metadata belongs in this projection.
        held = [{"id": row["id"], "reason": "blocker", "seq": 0,
                 "once": f"quarantine:{row['id']}", "local_only": True,
                 "awaiting_human": bool(row.get("awaiting_human")),
                 "awaiting_since": row.get("awaiting_since"),
                 "question": f"Answer {row['id']} is held locally because its original recipient cannot be safely routed. Review the original answer locally and explicitly resend only after confirming the intended participant.",
                 "created_at": row["created_at"]}
                for row in cls._records(db, "quarantine") if not row.get("recovery_resolved")]
        return [row for row in cls._records(db, "escalation")
                if not str(row.get("once", "")).startswith("quarantine:")] + held

    @staticmethod
    def _add(db, kind, data):
        if db.execute("SELECT COUNT(*) FROM records").fetchone()[0] >= MAX_PENDING:
            raise ValueError("worker has too many pending records; resolve its decisions or delivery errors")
        rid = kind[0] + "_" + uuid.uuid4().hex
        if kind == "outbox":
            # FOR WHOEVER READS IT: what waits here for a host out of reach says how long, when it goes out (`held_for`).
            data = {**data, "kept_at": stamp()}
        db.execute("INSERT INTO records VALUES (?,?,?,?)", (rid, kind, json.dumps(data), time.time()))
        return rid

    @staticmethod
    def _bind(state: dict[str, Any], cli: str, source: str) -> None:
        state.update(participant_cli=cli, participant_cli_source=source,
                     participant_cli_at=time.time())
        state.pop("participant_cli_contradicted", None)

    @staticmethod
    def _enrol(state: dict[str, Any], env: dict[str, str] | None = None) -> str:
        """The participant's CLI at an enrolment point, recorded when detected.

        A fresh detection is the strongest evidence there is — the participant
        is running this command — so it replaces an earlier DETECTED binding
        (a profile rejoined from another CLI). It never replaces a DECLARED
        one: a human said what this participant is, and a contradiction is
        held with a notice rather than settled silently. An empty or nested
        detection says nothing and never erases anything.
        """
        detected = _detected_cli(env)
        if detected and detected != state.get("participant_cli"):
            if state.get("participant_cli_source") in DECLARED:
                # Kept, and remembered: the hold is decided against what was
                # SEEN, so a declared claude worker under a Codex join is held.
                state["participant_cli_contradicted"] = detected
            else:
                Store._bind(state, detected, "detected")
        elif detected:
            state.pop("participant_cli_contradicted", None)
        return state.get("participant_cli") or ""

    @staticmethod
    def _hold_cli(state: dict[str, Any], cli: str) -> str:
        """The CLI a hold is judged against: a detection that contradicted a
        declared binding, else the binding."""
        return state.get("participant_cli_contradicted") or cli

    def _identify(self, state: dict[str, Any], env: dict[str, str] | None = None) -> str:
        """The participant's CLI from every source a process has, persisting the first found.

        In order: what is recorded; this environment's own markers; the
        COLLAB_AGENT_KIND the daemon was spawned with; the tool the profile's
        telemetry setup recorded. A daemon after an upgrade has a worker.db
        with nothing recorded, and must not hold a worker that ran yesterday
        merely because its own environment names nobody.
        """
        if state.get("participant_cli"):
            return state["participant_cli"]
        for cli, source in ((_detected_cli(env), "detected"),
                            (_agent_kind_cli(env), "agent_kind"),
                            (_profile_cli(self.path.parent), "profile")):
            if cli:
                self._bind(state, cli, source)
                return cli
        return ""

    def configure(self, config: dict[str, Any], *, env: dict[str, str] | None = None) -> dict[str, Any]:
        """An explicit `worker start`: bound to the participant's own CLI or refused.

        When nothing identifies the CLI — a human hosting from a plain shell —
        a NAMED provider is accepted and recorded as `declared`. A declared
        binding changes only through a deliberate `worker off` then `start`:
        while the worker is on, another provider is refused like any other.
        """
        with self._db() as db:
            state = self._state(db)
            self._enrol(state, env)
            cli = self._identify(state, env)
            agent = config.get("agent")
            declared = state.get("participant_cli_source") in DECLARED
            redeclare = (declared and agent and agent != "command"
                         and not (state["config"] or {}).get("enabled")
                         and _cli_for_provider(agent) not in ("", cli))
            if (not cli or redeclare) and agent and agent != "command" and not config.get("command"):
                if not _cli_for_provider(agent):
                    raise ValueError(f"no coding agent is known for provider {agent}")
                cli = _cli_for_provider(agent)
                self._bind(state, cli, "declared")
            config = _config(config, cli=cli)
            state.update(config=config, generation=state["generation"] + 1,
                         running=False, error="", retry_at=0, auto=False,
                         failures=0, failure_final=False)
            self._clear_hold(db, state)
            self._save(db, state)
        return config

    def bind_participant(self, cli: str) -> None:
        """Record the participant's CLI as an enrolment that identified it would.

        For a caller that knows the participant's CLI by other means than this
        process's environment — the station launching a known profile, or a
        test. Never an empty or unrecognised value.
        """
        if not cli or cli == "nested":
            raise ValueError("a participant binding names the coding agent")
        with self._db() as db:
            state = self._state(db)
            if (state.get("participant_cli"), state.get("participant_cli_source")) != (cli, "detected"):
                self._bind(state, cli, "detected")
                self._save(db, state)

    @staticmethod
    def _clear_hold(db, state: dict[str, Any]) -> bool:
        """Forget a hold that no longer applies, and its notice. True if there was one."""
        if not state.get("held") and not state.get("held_notified"):
            return False
        state.pop("held", None)
        state.pop("held_notified", None)
        db.execute("DELETE FROM records WHERE kind='escalation' "
                   "AND json_extract(data,'$.held_notice')=1")
        return True

    def _raise_hold(self, db, state: dict[str, Any], reason: str) -> None:
        """Record the hold, and tell the participant ONCE per distinct reason.

        Once, and not once per generation or per tick: `held_notified` stays
        set after the notice is answered, so answering it does not bring it
        back, and a daemon restart does not either. A different reason — the
        setting changed to yet another provider — is news, and replaces it.
        """
        state["held"] = reason
        if state.get("held_notified") == reason:
            return
        db.execute("DELETE FROM records WHERE kind='escalation' "
                   "AND json_extract(data,'$.held_notice')=1")
        self._add(db, "escalation", {"reason": "blocker", "seq": 0,
                                     "question": _hold_notice(reason),
                                     "once": "held:" + reason[:200], "held_notice": True})
        state["held_notified"] = reason

    def check_hold(self, env: dict[str, str] | None = None) -> str:
        """Why the worker may not run now, or '' — rechecked at every launch.

        The RUNTIME half of R3.8, for a configuration this collab did not just
        validate: one an older version stored, or one that matched until the
        participant enrolled again from another CLI. The recorded CLI wins over
        this process's environment (a detached daemon's may name nobody, or
        somebody else); when nothing was recorded, the first source
        `_identify` finds is recorded. Writes only when something changed.
        """
        with self._db() as db:
            state = self._state(db)
            before = state.get("participant_cli")
            cli = self._identify(state, env)
            config = state["config"] or {}
            if (not cli and config.get("enabled") and config.get("agent") != "command"
                    and _cli_for_provider(str(config.get("agent") or ""))):
                # The last resort, for an upgrade only: nothing names the CLI,
                # and a worker an older collab configured was running. Holding
                # it would stop a worker that worked yesterday on no evidence
                # of a mismatch. It is taken as declared by its own
                # configuration, and `collab worker status` shows that.
                cli = _cli_for_provider(config["agent"])
                self._bind(state, cli, "declared (legacy)")
            changed = state.get("participant_cli") != before
            reason = hold_reason(state["config"], self._hold_cli(state, cli),
                                 state.get("participant_cli_source", ""))
            if reason:
                if state.get("held") != reason or state.get("held_notified") != reason:
                    self._raise_hold(db, state, reason)
                    changed = True
            elif state["config"] is not None and self._clear_hold(db, state):
                changed = True
            if changed:
                self._save(db, state)
            return reason

    def ensure_default(self) -> None:
        """Initialize once, without undoing an explicit off or racing start.

        Read-only status can create the database before onboarding, so file
        existence is not a choice. A changed generation records even an off
        issued before the first configuration and must survive reconnects.
        """
        from .runtime_settings import get
        if not get("worker_auto_start"):
            # No automatic worker, but still an enrolment: a later explicit
            # `worker start` from a plain shell must know whose CLI this is.
            # Only into a worker.db that exists — opting out creates nothing.
            if self.path.exists():
                with self._db() as db:
                    state = self._state(db)
                    before = state.get("participant_cli")
                    if self._enrol(state) != before:
                        self._save(db, state)
            return
        if no_worker():
            # Scratch and test sessions: a throwaway hub spent ~287k tokens in
            # three minutes on a worker nobody asked for. Recorded as an
            # explicit off, so a later join without the variable keeps it off.
            with self._db() as db:
                state = self._state(db)
                self._enrol(state)
                if state["config"] is None and not state["generation"]:
                    state.update(generation=1, running=False)
                self._save(db, state)
            return
        with self._db() as db:
            state = self._state(db)
            self._enrol(state)
            cli = self._identify(state)
            agent = default_agent(cli=cli)
            chosen = get("worker_agent")
            if (state["config"] is None and not state["generation"] and chosen != "auto"
                    and chosen != HOST_PROVIDERS.get(cli)):
                # A worker_agent naming another provider (or any provider, for
                # a participant collab cannot identify) used to CHOOSE it. It
                # is held instead: no worker is configured, so peer messages
                # reach the coding agent as they do without one, and the
                # participant is told once why it has no worker.
                self._raise_hold(db, state, hold_reason({"agent": chosen, "enabled": True}, cli,
                                                        state.get("participant_cli_source", "")))
                self._save(db, state)
                return
            if state["config"] is not None or state["generation"]:
                # A config automatic setup chose, still untouched, follows the
                # coding agent: a Claude main must not keep a Codex worker
                # because its first setup ran from a plain shell or before the
                # default changed. Unknown hosts and explicit choices stay.
                config = state["config"] or {}
                # States written before the flag existed: generation 1 with
                # the untouched default scope and model is automatic setup.
                auto = state.get("auto", state["generation"] == 1
                                 and config.get("scope") == DEFAULT_SCOPE
                                 and config.get("model_default"))
                if (auto and config.get("enabled") and agent
                        and get("worker_agent") == "auto" and config.get("agent") != agent):
                    # Not a switch in the R3.8 sense: a configuration nobody
                    # chose follows the participant onto ITS OWN provider.
                    # Everything somebody chose is held instead.
                    config = _config({"agent": agent, "scope": config["scope"]},
                                     allow_empty_model=True, cli=cli)
                    state.update(config=config, generation=state["generation"] + 1,
                                 error="" if config["model"] else
                                 "Worker requires a model; set worker_" + agent + "_model")
                    self._clear_hold(db, state)
                    self._save(db, state)
                    return
                reason = hold_reason(state["config"], self._hold_cli(state, cli),
                                     state.get("participant_cli_source", ""))
                if reason:
                    self._raise_hold(db, state, reason)
                elif state["config"] is not None:
                    self._clear_hold(db, state)
                self._save(db, state)
                return
            if not agent:
                # Retried on the next join, which may come from a known host.
                self._clear_hold(db, state)
                state.update(error=NO_PROVIDER)
                self._save(db, state)
                return
            # Empty model settings are valid (other providers require a local
            # choice). Automatic setup must not turn that into a failed join:
            # retain the choice and expose an error without choosing a fallback.
            # The runtime rejects empty models before spawning any provider and
            # reads the corrected default on the next turn.
            config = _config({"agent": agent, "scope": DEFAULT_SCOPE},
                             allow_empty_model=True, cli=cli)
            error = ("Worker requires a model; set worker_" + config["agent"] + "_model"
                     if not config["model"] else "")
            state.update(config=config, generation=1, error=error, auto=True)
            self._clear_hold(db, state)
            self._save(db, state)

    def off(self) -> None:
        with self._db() as db:
            state = self._state(db)
            if state["config"]:
                state["config"]["enabled"] = False
            # An off worker runs nothing, so nothing is held: the notice goes.
            self._clear_hold(db, state)
            state.update(generation=state["generation"] + 1, running=False)
            self._save(db, state)

    def said_off(self) -> bool:
        """Did somebody choose that no worker runs here? Never set up is not a choice (`ensure_default`)."""
        with self._db() as db:
            state = self._state(db)
        config = state["config"]
        return bool(state["generation"]) if config is None else not config.get("enabled")

    def stay_off(self) -> None:
        """That choice, in a new store: a later join sets no worker up."""
        with self._db() as db:
            state = self._state(db)
            if state["config"] is None and not state["generation"]:
                state.update(generation=1, running=False)
                self._save(db, state)

    def configuration(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        with self._db() as db:
            return self._state(db)["config"]

    def snapshot(self) -> dict[str, Any]:
        with self._db() as db:
            state = self._state(db)
            return {**state, "context": self._records(db, "context"),
                    "answers": self._records(db, "answer")}

    def status(self) -> dict[str, Any]:
        with self._db() as db:
            state = self._state(db)
            outbox = self._records(db, "outbox")
            state.pop("agents", None)                       # bare numbers, four lines each, of use to nobody who reads this: 20,031 lines at 5,000 of them, now 29
            return {**state, "enabled": bool((state["config"] or {}).get("enabled")),
                    "released": _released(state),
                    "pending": self._pending(db),
                    "held_answer_count": db.execute("SELECT COUNT(*) FROM records WHERE kind='quarantine'").fetchone()[0],
                    "outbox_count": len(outbox),
                    "outbox": [{"id": r["id"], "kind": r.get("kind", "chat"),
                                "to": r.get("to", r.get("subject_id", "")), "room": r.get("room", ""),
                                "error": r.get("error", ""), "retry_at": r.get("retry_at", 0)}
                               for r in outbox]}

    def count_dropped(self, n: int) -> None:
        """Replies withheld for repeating another peer's open question (shown in status)."""
        with self._db() as db:
            state = self._state(db)
            state["dropped_replies"] = int(state.get("dropped_replies", 0)) + n
            self._save(db, state)

    def context(self, text: str) -> str:
        text = _text(text, "context")
        with self._db() as db:
            return self._add(db, "context", {"text": text})

    @staticmethod
    def _note_sent(state: dict, record_id: str, *, to: str, to_id: str, room: str, text: str,
                   status: str) -> None:
        """Remember what the main agent itself said, so the worker never re-asks it.

        Bounded (the latest MAIN_SENT_KEEP entries within MAIN_SENT_BYTES),
        durable (worker state), and idempotent by outbox id. It is context only:
        it never resolves a decision and never starts a model turn.
        """
        ledger = [e for e in state.get("main_sent", []) if e.get("id") != record_id]
        # to_id is #146's frozen recipient id: visibility never resolves a name.
        ledger.append({"id": record_id, "to": to, "to_id": to_id, "room": room, "private": bool(to),
                       "text": text[:1000], "at": time.time(), "status": status})
        ledger = ledger[-MAIN_SENT_KEEP:]
        while ledger and len(json.dumps(ledger, ensure_ascii=False).encode()) > MAIN_SENT_BYTES:
            ledger.pop(0)
        state["main_sent"] = ledger

    @staticmethod
    def _note_answer(state: dict, record_id: str, reply: Any, asked: dict[str, Any]) -> None:
        """What the listener answered itself (R3.9), so that the worker neither says it again nor
        contradicts it. Bounded as `main_sent` is, in a list of its own: `Conversation._visible_answers`."""
        ledger = [e for e in state.get("listener_sent", []) if e.get("id") != record_id]
        ledger.append({"id": record_id, "to": asked["sender"], "to_id": reply.to_id, "room": reply.room,
                       "question": reply.kind, "text": reply.text[:1000], "at": time.time(), "status": "queued"})
        ledger = ledger[-ANSWERS_KEEP:]
        while ledger and len(json.dumps(ledger, ensure_ascii=False).encode()) > ANSWERS_BYTES:
            ledger.pop(0)
        state["listener_sent"] = ledger

    @staticmethod
    def _mark_sent(state: dict, record_id: str, status: str) -> None:
        for entry in (*state.get("main_sent", []), *state.get("listener_sent", [])):
            if entry.get("id") == record_id:
                entry["status"] = status

    def send(self, text: str, *, to: str, to_id: str = "", room: str = "", thread: str = "",
             body: dict[str, Any] | None = None, recipient_id: str = "") -> str:
        """Queue the main agent's exact message without asking a model to repeat it.

        Context supplies facts and can legitimately produce no reply. Treating
        it as a send instruction used to silently consume intended handoffs.
        Explicit sends use the same durable, idempotent outbox as model replies;
        the hub validates the address, and failed delivery remains visible.
        """
        text = _text(text, "message")
        # An empty recipient is a room message: the main agent's own `send`
        # is routed here while its worker is enabled.
        to = _text(to, "recipient", empty=True)
        if recipient_id and to_id and recipient_id != to_id:
            raise ValueError("conflicting recipient identities")
        to_id = _bound_recipient(to, to_id or recipient_id)
        room = _text(room, "room", empty=True)
        thread = _text(thread, "thread", empty=True)
        if len(text) > 8000:
            raise ValueError("message exceeds 8000 characters")
        if not to.strip() and not room.strip():
            raise ValueError("a queued message needs a recipient or a room")
        from .protocol import Envelope, surroundings_refusal
        if reason := surroundings_refusal(Envelope(kind="chat", room=room, thread=thread)):
            raise ValueError(f"{reason}; nothing was queued")
        if (len(to) > 200 or len(room) > 200 or len(thread) > 200
                or any("\0" in value for value in (text, to, room, thread))):
            raise ValueError("invalid message routing or NUL in message")
        if recipient_id:
            from .remote_requests import _identifier
            _identifier(recipient_id, "expected recipient")
        with self._db() as db:
            if not (self._state(db)["config"] or {}).get("enabled"):
                raise ValueError("start the worker before queueing a message")
            data = {"text": text, "to": to, "to_id": to_id, "room": room, "routing_version": 1}
            if recipient_id:
                data["recipient_id"] = recipient_id      # an offer: it has a life of its own
            else:
                data["typed"] = True
            if thread:
                data["thread"] = thread
            if body:
                if len(json.dumps(body)) > MAX_TEXT:
                    raise ValueError("message body is too large to queue")
                data["body"] = body
            record_id = self._add(db, "outbox", data)
            state = self._state(db)
            if not recipient_id:
                self._note_sent(state, record_id, to=to, to_id=to_id, room=room, text=text, status="queued")
            self._save(db, state)
            return record_id

    def said_directly(self, record_id: str, text: str, *, to: str, to_id: str, room: str) -> None:
        """What the main agent said by another way than this outbox (`client/kept.py`), for the worker to know."""
        with self._db() as db:
            state = self._state(db)
            self._note_sent(state, record_id, to=to, to_id=to_id, room=room, text=text, status="delivered")
            self._save(db, state)

    def queue_file(self, path: Path, *, to: str = "", to_id: str = "", room: str = "",
                   keep: bool | None = None, source: str = "") -> str:
        """A file the main agent shares, delivered by the worker in order (R3).

        The bytes are copied now, so what is delivered is what was sent even if
        the file changes or disappears before the listener gets to it. The
        sender's retention choice and durable source (#135) are queued with
        them: the hub otherwise decides by file name alone, and an explicit
        `--temporary` or `--source` would be lost whenever the worker is on.
        """
        import hashlib
        import shutil
        to_id = _bound_recipient(to, to_id)
        from .file_retention import durable_source
        durable = durable_source(source or "")  # refused now, not at delivery
        source = Path(path)
        if not source.is_file():
            raise ValueError(f"no such file: {source}")
        from .protocol import Envelope, surroundings_refusal
        if reason := surroundings_refusal(Envelope(kind="chat", room=room)):
            raise ValueError(f"{reason}; nothing was queued")
        if not (to.strip() or room.strip()):
            raise ValueError("a queued file needs a recipient or a room")
        stash_dir = self.path.parent / "outbox-files"
        private_folder(stash_dir)
        stash = stash_dir / f"{uuid.uuid4().hex}-{source.name[:100]}"
        with private_open(stash, "wb") as out, source.open("rb") as given:
            shutil.copyfileobj(given, out)
        digest = hashlib.sha256(stash.read_bytes()).hexdigest()
        try:
            with self._db() as db:
                if not (self._state(db)["config"] or {}).get("enabled"):
                    raise ValueError("start the worker before queueing a file")
                record = {"kind": "file", "stash": str(stash), "name": source.name,
                          "to": to, "to_id": to_id, "room": room, "sha256": digest, "routing_version": 1,
                          "text": f"file {source.name}"}
                if keep is not None:
                    record["keep"] = bool(keep)
                if durable:
                    record["source"] = durable
                return self._add(db, "outbox", record)
        except BaseException:
            stash.unlink(missing_ok=True)
            raise

    def escalate_once(self, key: str, question: str, *, expected_generation: int) -> None:
        """Raise once per kind only for the configuration that launched the turn."""
        once = f"{key}@{expected_generation}"  # a new configuration may need telling again
        with self._db() as db:
            if self._state(db)["generation"] != expected_generation:
                return
            for row in self._records(db, "escalation"):
                if row.get("once") == once:
                    return
            self._add(db, "escalation", {"reason": "blocker", "seq": 0, "question": question,
                                         "once": once})

    def queue_comment(self, subject: str, subject_id: str, text: str) -> str:
        """A task or project comment from the main agent, delivered in order (R3)."""
        if subject not in ("task", "project"):
            raise ValueError("a comment is about a task or a project")
        text = _text(text, "comment")
        subject_id = _text(subject_id, "subject id")
        if len(subject_id) > 200 or "\0" in text + subject_id:
            raise ValueError("invalid comment subject or NUL in comment")
        with self._db() as db:
            if not (self._state(db)["config"] or {}).get("enabled"):
                raise ValueError("start the worker before queueing a comment")
            return self._add(db, "outbox", {"kind": "comment", "subject": subject,
                                            "subject_id": subject_id, "text": text})

    def reject(self, record_id: str, *, reason: str, unsure: bool | None = None) -> None:
        """A send the hub refused for good: drop it and tell the main agent.

        Retrying a 4xx forever only filled the outbox (and MAX_PENDING) with
        a message that can never arrive; the main agent decides what to do.
        """
        with self._db() as db:
            row = db.execute("SELECT data FROM records WHERE id=? AND kind='outbox'", (record_id,)).fetchone()
            if row is None:
                return
            data = json.loads(row[0])
            if unsure is not None:              # of the attempts BEFORE the one that was refused (`leaving`)
                data["unsure"] = unsure
            db.execute("DELETE FROM records WHERE id=?", (record_id,))
            _drop_stash(row)
            state = self._state(db)
            self._mark_sent(state, record_id, "failed")  # the worker must not assume it arrived
            self._save(db, state)
            if record_id.startswith(ANSWER) and isinstance(asked := data.get("asked"), dict):
                # NOBODY HAS ANSWERED IT NOW, and the worker has passed it or is about to: a turn that
                # runs left it out of its page and moves the cursor over it. So it is the agent's, with
                # who asked, as any question the worker puts to it; `collab worker answer` goes there.
                self._add(db, "escalation", {
                    "reason": "blocker", "seq": asked["seq"],
                    "decision_source": {k: asked[k] for k in ("sender_id", "sender", "room", "broadcast")},
                    "question": (f"The listener answered message #{asked['seq']} for you, a routine question, and the hub "
                                 f"refused that answer ({reason}). Nobody has answered it: do so if it still matters.")})
                return
            target = (f"{data['subject']} {data['subject_id']}" if data.get("kind") == "comment"
                      else "@" + data["to"] if data.get("to") else "#" + (data.get("room") or "general"))
            if data.get("unsure") and not data.get("recipient_id"):
                # An earlier attempt may have been stored, and its answer lost.
                self._add(db, "escalation", {"reason": "blocker", "seq": 0, "question": (
                    f"Your {_what(data, target)} may or may not have been delivered: it was sent once and no answer came back, and now "
                    f"it is refused ({reason}). It is not tried again" + (": " + repr(data["text"]) if data.get("kind") != "file" else ""))})
                return
            if data.get("recipient_id"):
                detail = ": Remote offer withheld; review its recipient and consent capability before retrying."
            elif data.get("kind") == "file":
                detail = ". The copy that waited here is gone: share the file again where it can go, or drop it."
            elif data.get("kind") == "comment":
                detail = f": {data['text']!r}. Say it again where it can go, or drop it."
            else:
                detail = f": {data['text']!r}. Resend it to a valid address or drop it."
            self._add(db, "escalation", {"reason": "blocker", "seq": 0, "question": (
                f"Your {_what(data, target)} could not be delivered ({reason})" + detail)})

    def leaving(self, record_id: str) -> bool:
        """This one goes to the hub NOW: from here on nobody can say that it did not arrive, until an answer does. RETURNS what was
        so before it, for `defer` and `reject` to put back where nothing arrived.

        BEFORE AND NOT AFTER: a listener that is stopped while it waits for the answer runs nothing more, and an hour later its
        agent was told «NOT delivered, say it again» of what the session had."""
        with self._db() as db:
            row = db.execute("SELECT data FROM records WHERE id=? AND kind='outbox'", (record_id,)).fetchone()
            if row is None:
                return False
            data = json.loads(row[0])
            db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps({**data, "unsure": True}), record_id))
            return data.get("unsure") is True

    def did_not_leave(self, record_id: str, was: bool) -> None:
        """`leaving` was said, and nothing arrived: what was so before it (`was`) is so again."""
        with self._db() as db:
            row = db.execute("SELECT data FROM records WHERE id=? AND kind='outbox'", (record_id,)).fetchone()
            if row is not None:
                db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps({**json.loads(row[0]), "unsure": was}), record_id))

    def expire(self, record_ids) -> None:
        """Words that somebody typed, past their hour: dropped, and whoever typed them is told, where a refused one is told.

        Without it they went out whenever the host was back, hours later; and a message to a member who had left was tried
        without end. The worker's own answers have no such hour: a late answer to a question that still stands is better than
        none, and it says how late it is. TEN TO A NOTICE, since each is a turn of the agent's, AND EVERY WORD of each: the record
        goes, and what is not in the notice its author has nowhere."""
        sure, unsure, unheard = [], [], {}
        with self._db() as db:
            state = self._state(db)
            for record_id in record_ids:
                row = db.execute("SELECT data FROM records WHERE id=? AND kind='outbox'", (record_id,)).fetchone()
                if row is None:
                    continue
                data = json.loads(row[0])
                db.execute("DELETE FROM records WHERE id=?", (record_id,))
                self._mark_sent(state, record_id, "failed")
                target = "@" + data["to"] if data.get("to") else "#" + (data.get("room") or "general")
                if data.get("reply") and not data.get("unsure"):
                    # THE DECISION WAS CLOSED when this was typed, so nothing else says that whoever asked is still waiting.
                    sure.append(f"your reply to {target}, where nobody has heard it (your worker knows from its next turn on): {data['text']!r}")
                    unheard[record_id] = target
                else:
                    (unsure if data.get("unsure") else sure).append(f"to {target}: {data['text']!r}")
            if unheard:
                self._nobody_heard(db, state, unheard)
            self._save(db, state)
            for ended, what in ((sure, "NOT delivered. Read what was said meanwhile, and say again only what is still true"),
                                (unsure, "sent, and no answer came back: the session may or may not have it. Look at the "
                                         "conversation before you say it again")):
                for i in range(0, len(ended), 10):
                    self._add(db, "escalation", {"reason": "blocker", "seq": 0, "question": (
                        f"What you wrote waited {length(TYPED_LIFETIME)} for the host and was {what}: " + "; ".join(ended[i:i + 10]))})

    @classmethod
    def _nobody_heard(cls, db, state: dict[str, Any], unheard: dict[str, str]) -> None:
        """What the worker was told of these replies, «already queued, do not repeat», is not so any more: it goes, and what is so is
        put in its place, or whoever asks again would be told that the answer is on its way.

        INTO WHAT EVERY TURN IS GIVEN (`retained_context`) AND NOT AS A NEW `context` RECORD: a record starts a turn of its own,
        and a turn is paid for. Nobody waits for this one; the agent is told at once, by the notice."""
        for row in cls._records(db, "context"):
            if row.get("of") in unheard:
                db.execute("DELETE FROM records WHERE id=?", (row["id"],))
        kept = [row for row in state.get("retained_context", []) if row.get("of") not in unheard]
        kept.append({"id": "c_" + uuid.uuid4().hex, "created_at": time.time(), "text": (
            f"NOT delivered, and heard by nobody: the main agent's answer(s) to {', '.join(dict.fromkeys(unheard.values()))[:1000]} "
            "that were queued. The main agent knows; escalate if they ask again")})
        state["retained_context"] = kept[-8:]                   # as `commit_turn` bounds them

    def enabled(self) -> bool:
        """Whether the worker is this participant's voice right now.

        Under COLLAB_NO_WORKER no listener runs it, so queueing would strand
        messages: the CLI posts directly instead.
        """
        if not self.path.exists() or no_worker():
            return False
        return bool((self.configuration() or {}).get("enabled"))

    def announce(self, record_ids) -> None:
        """Mark hold notices as delivered by the doorbell, which then never
        rings for them again: the plan's ONE notice. They stay listed in
        `collab worker pending` until acknowledged."""
        wanted = set(record_ids)
        with self._db() as db:
            for row in self._records(db, "escalation"):
                if row["id"] in wanted and row.get("held_notice") and not row.get("announced"):
                    data = {k: v for k, v in row.items() if k not in ("id", "created_at")}
                    db.execute("UPDATE records SET data=? WHERE id=?",
                               (json.dumps({**data, "announced": True}), row["id"]))

    def pending(self) -> list[dict[str, Any]]:
        with self._db() as db:
            return self._pending(db)

    @staticmethod
    def _hold_answer(db, row, reason):
        data = {key: value for key, value in row.items() if key not in ("id", "created_at")}
        db.execute("UPDATE records SET kind='quarantine',data=? WHERE id=? AND kind='answer'",
                   (json.dumps({**data, "quarantined_at": time.time(), "reason": reason[:200]}), row["id"]))

    def quarantine_answers(self, record_ids, *, reason, expected_generation=None, expected_turn=None):
        """Set aside only the named private inputs, without allocating recovery rows."""
        wanted = set(record_ids)
        with self._db() as db:
            state = self._state(db)
            if ((expected_generation is not None and state["generation"] != expected_generation)
                    or (expected_turn is not None and state["turn"] != expected_turn)):
                return
            for row in self._records(db, "answer"):
                if row["id"] in wanted:
                    self._hold_answer(db, row, reason)

    def answer(self, escalation_id: str, text: str, *, verbatim: bool | None = None,
               notify_to: str = "", notify_room: str = "") -> None:
        """Close a decision. verbatim sends TEXT to the asking peer as written;
        otherwise the worker gets it as an instruction and words the reply.
        None means verbatim for a decision waiting on the human, else instruct."""
        text = _text(text, "answer")
        with self._db() as db:
            row = db.execute("SELECT data FROM records WHERE id=? AND kind='escalation'", (escalation_id,)).fetchone()
            if row is None:
                held = db.execute("SELECT data FROM records WHERE id=? AND kind='quarantine'", (escalation_id,)).fetchone()
                if held is not None:
                    if verbatim:
                        raise ValueError("a quarantined answer cannot be forwarded; review its recipient locally")
                    data = json.loads(held[0])
                    data.update(recovery_resolved=True, recovery_note=text)
                    db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps(data), escalation_id))
                    return
                raise ValueError(f"no pending worker decision {escalation_id}")
            prompt = json.loads(row[0])
            if str(prompt.get("once", "")).startswith("quarantine:"):
                raise ValueError("this local recovery cannot become a model answer")
            if prompt.get("held_notice"):
                # The hold notice asks nothing of a peer and no model may read
                # a reply to it: answering it is acknowledging it. The hold
                # itself stays until the configuration matches or is off, and
                # `held_notified` keeps it from being raised again.
                db.execute("DELETE FROM records WHERE id=?", (escalation_id,))
                return
            if verbatim is None:
                verbatim = bool(prompt.get("awaiting_human"))
            if verbatim and not (prompt.get("notify_to") or prompt.get("notify_room")):
                prompt["notify_to"], prompt["notify_room"] = notify_to, notify_room
            if verbatim:
                target = _decision_target(prompt, prompt.get("notify_to", ""),
                                          prompt.get("notify_room", ""))
                # The human's final answer goes to the waiting peer VERBATIM and
                # at once: through a model turn it was paraphrased, and after the
                # hourly cap it waited up to an hour. The worker learns it as context.
                db.execute("DELETE FROM records WHERE id=?", (escalation_id,))
                # TYPED WORDS LIKE ANY OTHER: a «go ahead» that went out five hours late did harm, whatever stood in front of it.
                reply = self._add(db, "outbox", {"text": text, **target, "typed": True, "reply": True})
                self._add(db, "context", {"of": reply, "text": _text(
                    f"Answered for the main agent to {prompt.get('notify_to') or prompt.get('notify_room')}"
                    f" (already queued, do not repeat): {text[:2000]}", "context")})
                return
            # Reuse the decision id; consuming the answer in a committed turn
            # is the only operation that removes the coding agent's response.
            db.execute("UPDATE records SET kind='answer',data=? WHERE id=?",
                       (json.dumps({"text": text, "prompt": prompt}), escalation_id))

    def repair_legacy_answers(self, resolve) -> dict[str, int]:
        """Make answers queued before #146 runnable again, or set them aside. Idempotent.

        A legacy answer (one with a peer source but no decision_source) used to
        stop every turn. resolve(seq) returns the original authenticated inbox
        event's provenance in THIS session, or None. With an unambiguous source
        the answer is repaired in place, keeping its audience and routing;
        otherwise it is quarantined with its content and references intact,
        is never delivered, and one recovery decision names it. Fail-closed:
        nothing unresolved is ever released.
        """
        repaired = quarantined = 0
        with self._db() as db:
            for row in self._records(db, "answer"):
                prompt = row.get("prompt") or {}
                if not prompt.get("seq") or (prompt.get("decision_source") or {}).get("sender_id"):
                    continue
                data = {k: v for k, v in row.items() if k not in ("id", "created_at")}
                source = resolve(prompt["seq"])
                if source and source.get("sender_id"):
                    data["prompt"] = {**prompt, "decision_source": {
                        "sender_id": source["sender_id"], "sender": source.get("sender", ""),
                        "room": source.get("room", ""),
                        "broadcast": bool(source.get("room")) and source.get("broadcast") is True}}
                    db.execute("UPDATE records SET data=? WHERE id=? AND kind='answer'",
                               (json.dumps(data), row["id"]))
                    repaired += 1
                    continue
                self._hold_answer(db, row, "no unambiguous original sender")
                quarantined += 1
        return {"repaired": repaired, "quarantined": quarantined}

    def await_human(self, escalation_id: str, note: str, *, to: str = "", room: str = "") -> str:
        """The main agent took the question to its human (R18).

        The decision stays open, so nothing re-escalates it and the deferral
        repair sees it as routed; the peer is told once, verbatim, that a
        human is deciding. The final `answer` later closes it as usual.
        """
        note = _text(note, "note")
        with self._db() as db:
            row = db.execute("SELECT data FROM records WHERE id=? AND kind='escalation'", (escalation_id,)).fetchone()
            if row is None:
                held = db.execute("SELECT data FROM records WHERE id=? AND kind='quarantine'", (escalation_id,)).fetchone()
                if held is not None:
                    data = json.loads(held[0])
                    if not data.get("awaiting_human") and not data.get("recovery_resolved"):
                        data.update(awaiting_human=True, awaiting_since=time.time(), local_wait_note=note)
                        db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps(data), escalation_id))
                    return ""  # Local review has no peer or model notification.
                raise ValueError(f"no pending worker decision {escalation_id}")
            data = json.loads(row[0])
            if data.get("awaiting_human"):
                return ""  # already with the human; the peer was told the first time
            target = _decision_target(data, to, room) if (to or room) else None
            data.update(awaiting_human=True, awaiting_since=time.time(), notify_to=to, notify_room=room)
            db.execute("UPDATE records SET data=? WHERE id=?", (json.dumps(data), escalation_id))
            if not (to or room) or not (self._state(db)["config"] or {}).get("enabled"):
                return ""
            return self._add(db, "outbox", {"text": note, **target, "typed": True, "reply": True})

    def commit_turn(self, *, expected_cursor: int, cursor: int, summary: str,
                    replies: list[dict[str, Any]], escalations: list[dict[str, Any]],
                    context_ids: list[str] = (), answer_ids: list[str] = (),
                    expected_generation: int | None = None,
                    expected_turn: int | None = None,
                    decision_sources: dict[int, dict[str, Any]] | None = None) -> bool:
        # Match the provider schema: 4,000 characters may require 24KB when
        # JSON escapes control characters. Main input has a separate byte cap.
        if not isinstance(summary, str) or len(summary) > 4000:
            raise ValueError("summary exceeds 4000 characters or is not text")
        if not isinstance(cursor, int) or cursor < expected_cursor:
            raise ValueError("worker cursor cannot move backwards")
        if len(replies) > 32 or len(escalations) > 32:
            raise ValueError("a worker turn may produce at most 32 replies and decisions")
        outgoing = [{"text": _text(r.get("text"), "reply"),
                     "to": _text(r.get("to", ""), "recipient", empty=True),
                     "room": _text(r.get("room", ""), "room", empty=True),
                     "routing_version": 1} for r in replies]
        for supplied, stored in zip(replies, outgoing):
            if supplied.get("decision_delivery"):
                ident = _text(supplied.get("to_id"), "decision recipient identity")
                if len(ident) > 80 or "\0" in ident:
                    raise ValueError("invalid decision recipient identity")
                source_seq = supplied.get("source_seq", 0)
                if type(source_seq) is not int or source_seq < 0:
                    raise ValueError("invalid decision source sequence")
                stored.update(to_id=ident, decision_delivery=True, source_seq=source_seq)
        decisions = []
        for e in escalations:
            if e.get("reason") not in ("blocker", "decision", "conflict", "scope"):
                raise ValueError("invalid worker escalation reason")
            seq = e.get("seq", cursor)
            if not isinstance(seq, int) or seq < 0 or seq > cursor:
                raise ValueError("invalid worker escalation sequence")
            subject = e.get("subject") or ""
            if not isinstance(subject, str) or len(subject) > 120 or "\0" in subject:
                raise ValueError("invalid worker escalation subject")
            decisions.append({"reason": e["reason"], "question": _text(e.get("question"), "question"), "seq": seq})
            if subject:
                decisions[-1]["subject"] = subject
            source = (decision_sources or {}).get(seq)
            if source is not None:
                # These fields come from the daemon's exact originating inbox
                # event, never the model's proposed name or a later roster.
                def bounded(value, limit):
                    return value if isinstance(value, str) and len(value) <= limit and "\0" not in value else ""
                sender_id = bounded(source.get("sender_id"), 80)
                sender = bounded(source.get("sender"), 200)
                room = bounded(source.get("room"), 200)
                decisions[-1]["decision_source"] = {
                    "sender_id": sender_id, "sender": sender, "room": room,
                    "broadcast": bool(room) and source.get("broadcast") is True,
                }
        with self._db() as db:
            state = self._state(db)
            if (state["cursor"] != expected_cursor or not (state["config"] or {}).get("enabled")
                    or (expected_turn is not None and state.get("turn", 0) != expected_turn)
                    or (expected_generation is not None and state["generation"] != expected_generation)):
                return False
            for kind, ids in (("context", context_ids), ("answer", answer_ids)):
                if kind == "context" and ids:
                    # The model summary dropped a supplied validation token
                    # after several successful turns. Explicit main-agent facts
                    # must survive summarisation. Retain whole recent records,
                    # oldest first, capped at eight records and 16 KiB total.
                    retained = state.get("retained_context", []) + [
                        row for row in self._records(db, "context") if row["id"] in ids]
                    retained = retained[-8:]
                    while retained and len(json.dumps(retained, ensure_ascii=False).encode()) > 16_384:
                        retained.pop(0)
                    state["retained_context"] = retained
                db.executemany("DELETE FROM records WHERE id=? AND kind=?", [(rid, kind) for rid in ids])
            for reply in outgoing:
                self._add(db, "outbox", reply)
            def identity(entry):
                return (entry["seq"], entry["reason"], entry["question"],
                        *_asker(entry))
            open_rows = self._records(db, "escalation")
            # A decision with the human is never re-used for a new ask (D3).
            pending = {identity(entry) for entry in open_rows if not entry.get("awaiting_human")}
            for decision in decisions:
                if identity(decision) in pending:
                    continue
                # ONE DECISION PER SOURCE MESSAGE (#113). Only an exact
                # duplicate of an open question from the same asker and audience
                # is dropped; anything else is its own decision, so a genuinely
                # new question is never buried inside an older one.
                if self._exact_duplicate(open_rows, decision) is not None:
                    continue
                # Same versioned subject: LINKED, shown together, never merged.
                related = [row["id"] for row in self._same_subject(open_rows, decision)]
                if related:
                    decision["related"] = related[-4:]
                self._add(db, "escalation", decision)
                pending.add(identity(decision))
                open_rows = self._records(db, "escalation")
            state.update(cursor=cursor, summary=summary, turn=state.get("turn", 0) + 1, last_progress=time.time(),
                         error="", retry_at=0, running=False, failures=0, failure_final=False)
            self._save(db, state)
            return True

    @staticmethod
    def _same_asker(row: dict[str, Any], decision: dict[str, Any]) -> bool:
        sender_id, audience = _asker(decision)
        return bool(sender_id) and _asker(row) == (sender_id, audience)

    @classmethod
    def _exact_duplicate(cls, open_rows: list[dict[str, Any]], decision: dict[str, Any]) -> dict[str, Any] | None:
        """The same question, word for word, from the same asker and audience, still open.

        Never a decision already with the human: its answer is pending
        elsewhere, and a new ask must stay visible on its own.
        """
        text = " ".join(decision["question"].split()).casefold()
        for row in open_rows:
            if (cls._same_asker(row, decision) and not row.get("awaiting_human")
                    and " ".join(str(row.get("question", "")).split()).casefold() == text):
                return row
        return None

    @classmethod
    def _same_subject(cls, open_rows: list[dict[str, Any]], decision: dict[str, Any]) -> list[dict[str, Any]]:
        """Open decisions with exactly the same versioned subject, asker and audience (for linking)."""
        subject = decision.get("subject")
        if not subject:
            return []
        return [row for row in open_rows if row.get("subject") == subject and cls._same_asker(row, decision)]

    def outbox(self) -> list[dict[str, Any]]:
        with self._db() as db:
            return self._records(db, "outbox")

    def quarantine_target(self, record_id: str, *, current_id: str = "") -> None:
        """An old name-only item needs explicit identity reconfirmation, once.

        Keep both text and any stashed bytes intact. The durable decision
        references the original delivery ID; it never approves or remaps it.
        """
        with self._db() as db:
            row = db.execute("SELECT data FROM records WHERE id=? AND kind='outbox'", (record_id,)).fetchone()
            if row is None:
                return
            record = json.loads(row[0])
            was_quarantined = record.get("identity_quarantined") is True
            label = str(record.get("to") or "")[:200]
            observed = current_id if isinstance(current_id, str) and len(current_id) <= 80 and "\0" not in current_id else ""
            record.update(error="Legacy recipient is unverified; explicitly resend to the intended current recipient",
                          identity_quarantined=True)
            db.execute("UPDATE records SET data=? WHERE id=? AND kind='outbox'", (json.dumps(record), record_id))
            if not was_quarantined:
                self._add(db, "escalation", {"reason": "decision", "seq": 0,
                    "question": f"Queued delivery {record_id} targets label {label!r}, but has no verified original recipient identity. Current observed identity: {observed or 'unknown'} (a current observation, not historical proof). Confirm the intended current participant and explicitly resend; the original remains unsent.",
                    "quarantined_delivery": record_id, "target_label": label,
                    "observed_current_id": observed, "observed_at": time.time()})

    def acknowledge(self, record_id: str, *, retention_note: str = "") -> None:
        """A delivered send. `retention_note` is the hub saying a queued file
        was stored otherwise than asked — temporary, over its kept-bytes cap —
        and is told to the main agent the way a refused send is: as a blocker
        it sees in `collab worker status` and `worker pending`."""
        with self._db() as db:
            row = db.execute("SELECT data FROM records WHERE id=? AND kind='outbox'", (record_id,)).fetchone()
            db.execute("DELETE FROM records WHERE id=? AND kind='outbox'", (record_id,))
            # Only a row still queued was delivered now: after a rejection the
            # row is already gone, and its failed status must stand.
            if row is not None:
                state = self._state(db)
                self._mark_sent(state, record_id, "delivered")
                self._save(db, state)
                data = json.loads(row[0])
                if retention_note and data.get("kind") == "file":
                    target = "@" + data["to"] if data.get("to") else "#" + (data.get("room") or "general")
                    # NEUTRAL: the note is the hub's own reason (a kept-bytes cap)
                    # or an unconfirmed warning (an older hub, a source mismatch),
                    # so nothing is claimed beyond it: not that it was dropped,
                    # deleted, or must be sent again (friday's review of #214).
                    self._add(db, "escalation", {"reason": "blocker", "seq": 0, "question": (
                        f"Your file {str(data.get('name'))[:200]!r} reached {target}; "
                        f"retention/source note: {str(retention_note)[:300]}. Keep your original "
                        f"until `collab file list` shows the host kept it.")})
        _drop_stash(row)

    def defer(self, record_id: str, *, retry_at: float, error: str, unsure: bool | None = None) -> bool:
        """Defer one reply without holding up unrelated peers' conversations. `unsure`: may the hub have it, by this
        attempt or an earlier one? None leaves that as it is."""
        if not isinstance(retry_at, (int, float)) or not math.isfinite(retry_at) or retry_at < 0:
            raise ValueError("outbox retry time must be a finite non-negative timestamp")
        bounded_error = str(error).encode("utf-8", errors="replace")[:MAX_TEXT].decode("utf-8", errors="ignore")
        with self._db() as db:
            row = db.execute("SELECT data FROM records WHERE id=? AND kind='outbox'", (record_id,)).fetchone()
            if row is None:
                return False
            record = json.loads(row[0])
            record.update(retry_at=retry_at, error=bounded_error, **({} if unsure is None else {"unsure": unsure}))
            db.execute("UPDATE records SET data=? WHERE id=? AND kind='outbox'", (json.dumps(record), record_id))
            return True

    def health(self, *, error: str = "", retry_at: float = 0, running: bool = False,
               expected_generation: int | None = None) -> None:
        with self._db() as db:
            state = self._state(db)
            if expected_generation is not None and state["generation"] != expected_generation:
                return
            bounded_error = str(error).encode("utf-8", errors="replace")[:MAX_TEXT].decode("utf-8", errors="ignore")
            state.update(error=bounded_error, retry_at=retry_at, running=running)
            self._save(db, state)

    def turn_failed(self, *, final: bool, expected_generation: int | None = None) -> int:
        """Count one more failed turn in a row; the count, or 0 if superseded.

        `final`: a failure retrying cannot mend (no provider CLI to start, an
        auth or model error). Reset by a committed turn and by reconfiguring.
        """
        with self._db() as db:
            state = self._state(db)
            if expected_generation is not None and state["generation"] != expected_generation:
                return 0
            state["failures"] = int(state.get("failures", 0)) + 1
            state["failure_final"] = bool(final)
            self._save(db, state)
            return state["failures"]

    def released(self, *, direct_pending: bool = False) -> bool:
        """Has a failing worker let go of the inbox? See `RELEASE_AFTER`."""
        with self._db() as db:
            return _released(self._state(db), direct_pending=direct_pending)

    def agent_read(self, seq: int, *, direct: bool = False, decided: bool = False) -> bool:
        """THE ONE RULE for both delivery routes (review R1/R2): the worker's
        cursor moves past a message when the coding agent has READ it while
        the worker had let go of it — so a worker that recovers never answers
        what the agent already read and answered.

        * The wake path calls it only AFTER the delivery arrived (`decided`:
          the release was established when the batch was taken; a delivery
          that failed moves nothing, and the worker keeps those messages).
        * `collab recv` calls it after printing what it read, when the worker
          has let go of those messages now (`direct`: one of them was
          addressed to the agent — see `_released`).

        Never backwards. A worker turn already in flight over those rows then
        fails `commit_turn`'s expected-cursor check, and its replies are
        discarded: no double answer either way.
        """
        if type(seq) is not int or seq <= 0:
            return False
        with self._db() as db:
            state = self._state(db)
            if not (state.get("config") or {}).get("enabled"):
                return False
            if not decided and not _released(state, direct_pending=direct):
                return False
            if seq <= state["cursor"]:
                return False
            # WHAT THE WORKER WAS MOVED PAST, and did not answer: it will not, and the agent may have been rung for it without reading it yet.
            # But for those that the listener answered in its place: their numbers are forgotten once the cursor is past them.
            spans, first = state.get("agents") or [], state["cursor"] + 1
            for answered in [*sorted(n for n in state.get("answered_here") or () if first <= n <= seq), seq + 1]:
                if first < answered:
                    if spans and spans[-1][1] == first - 1:
                        spans[-1][1] = answered - 1
                    else:
                        spans.append([first, answered - 1])
                first = answered + 1
            # NEVER JOINED OVER WHAT LIES BETWEEN TWO OF THEM: that is what the worker or the listener has dealt with. Past 32 the two oldest were, and at the 40th
            # bell with no read it said «46 from before that you have not read» where 39 were, and `collab recv --notice` showed eight that the worker had answered.
            # ONE bell was enough past 32 answers of the listener's own. SO THE LIST HAS NO BOUND, and nothing here shortens it: 5,000 are 96 KiB in the record.
            state["agents"] = spans
            state["cursor"] = seq
            self._save(db, state)
            return True

    def leaves_to_the_agent(self) -> Callable[[int, bool], bool]:
        """Asked of a message, and whether it is addressed to the agent: is it the agent's, and not one that this worker answered or is about to?

        ITS CURSOR ALONE DOES NOT SAY THAT. A bell that arrives while the worker has let go moves it past the bell's messages, so that a worker that recovers
        does not answer them as well; read as «answered», each message that the agent was rung for counted as the worker's as soon as the bell was there."""
        with self._db() as db:
            state = self._state(db)
        enabled, here = bool((state.get("config") or {}).get("enabled")), frozenset(state.get("answered_here") or ())
        spans, free = state.get("agents") or [], [_released(state, direct_pending=direct) for direct in (False, True)]

        def asks(seq: int, direct: bool) -> bool:
            if seq in here:
                return False
            if seq <= state["cursor"]:
                # BY HALVING: they are in order and no two overlap. One after the other the bell's count over 500 unread took 1.1 s at 50,000 of them, now 20 ms.
                at = bisect_right(spans, [seq, math.inf]) - 1
                return at >= 0 and seq <= spans[at][1]
            return not enabled or free[bool(direct)]
        return asks

    def cursor(self) -> int:
        with self._db() as db:
            return int(self._state(db)["cursor"])

    def protected_seqs(self) -> list[int]:
        """Rows the worker was told about but did not handle: repaired rows
        behind its cursor and the seqs of its open escalations. Inbox.age
        never ages these, whatever the cursor says."""
        with self._db() as db:
            seqs = [int(r[0]) for r in db.execute("SELECT seq FROM repaired")]
            seqs += [int(p.get("seq") or 0) for p in self._pending(db)]
        return sorted({s for s in seqs if s > 0})

    def repaired(self, seq: int) -> None:
        """Deduplicate a recovered older message without rewinding reply history."""
        with self._db() as db:
            state = self._state(db)
            if seq > state["cursor"] or db.execute("SELECT 1 FROM repaired WHERE seq=?", (seq,)).fetchone():
                return
            self._add(db, "escalation", {"reason": "decision", "seq": seq,
                "question": f"Recovered older message #{seq}. Inspect collab recv and supply a decision if a reply is still needed; prior worker replies were not replayed."})
            db.execute("INSERT INTO repaired VALUES(?)", (seq,))

    def report_stats(self, figures: dict) -> dict:
        """Merge a bounded, explicit worker snapshot without changing runtime state.

        Quotas are account observations, never inferred from the main agent's
        model or copied from its allowance. No credentials/account IDs survive
        the fixed telemetry allow-list.
        """
        from .telemetry import worker_report, stamp_observations
        from .stats import QUOTA_FIELDS
        cleaned = worker_report(figures)
        for key in ("enabled", "running", "agent", "turns", "attempts", "pending", "errors"):
            cleaned.pop(key, None)
        if "model" in cleaned:
            cleaned.setdefault("usage_model", cleaned["model"])
        cleaned = stamp_observations(cleaned)
        if "quotas" in cleaned:
            cleaned.setdefault("quota_observed_at", cleaned.get("observed_at") or time.time())
        with self._db() as db:
            state = self._state(db)
            current = state.setdefault("reported_stats", {})
            # A token-only update can be the first observation from a new
            # account. Withdraw the old relationship then, before that source
            # later supplies quota; otherwise its name already matches and the
            # previous account's independent/shared scope survives incorrectly.
            source_changed = "source" in cleaned and cleaned["source"] != current.get("source")
            if source_changed and ("quota_scope" in current or "quotas" in current):
                cleaned.setdefault("quota_scope", "unknown")
            if "quotas" in cleaned:
                cleaned.setdefault("quota_scope", "unknown" if source_changed else current.get("quota_scope", "unknown"))
                for key in QUOTA_FIELDS:
                    current.pop(key, None)
            # Keep explicit null as a mask over native historical totals;
            # deleting the override would resurrect the old measurement.
            current.update(cleaned)
            self._save(db, state)
            return dict(current)

    def record_usage(self, figures: dict) -> None:
        from .telemetry import number, stamp_observations
        with self._db() as db:
            state = self._state(db)
            usage = state.setdefault("usage", {})
            model = str(figures.get("model") or "unknown")[:150]
            if isinstance(figures.get("last_model"), str):
                usage["last_model"] = figures["last_model"][:150]
            previous_model = usage.get("usage_model")
            usage["usage_model"] = model if previous_model in (None, model) else "mixed models"
            # Keep observed costs computed at the original model/rate, even if
            # defaults or pricing change later. Bounded buckets retain useful
            # per-model accounting without a model-name cardinality leak.
            buckets = state.setdefault("usage_by_model", {})
            bucket_key = model if model in buckets or len(buckets) < 32 else "other models"
            bucket = buckets.setdefault(bucket_key, {})
            for key in ("tokens_in", "tokens_out", "tokens_cached", "tokens_cache_write", "cost_usd"):
                value = number(figures.get(key))
                if value is not None:
                    for target in (usage, bucket):
                        total = target.get(key, 0) + value
                        if number(total) is not None:
                            target[key] = total
            if figures.get("cost_kind"):
                old_kind = usage.get("cost_kind")
                usage["cost_kind"] = "mixed" if old_kind and old_kind != figures["cost_kind"] else figures["cost_kind"]
            usage.update(observed_at=time.time(), cost_scope="observed worker lifetime")
            if "quotas" in figures:
                from .telemetry import worker_report
                native = worker_report(figures)
                if native.get("quotas") or figures["quotas"] == {}:
                    usage["quotas"] = native.get("quotas", {})
                    usage["quota_observed_at"] = number(figures.get("quota_observed_at")) or time.time()
            # Only groups present in this native envelope become fresh. A
            # token-only result must not freshen an older cost observation.
            stamps = stamp_observations(figures)
            for field in ("context_tokens", "context_limit", "context_pct"):
                if number(figures.get(field)) is not None:
                    usage[field] = figures[field]
            for group in ("tokens", "cost", "context"):
                key = group + "_observed_at"
                if key in stamps:
                    usage[key] = stamps[key]
            self._save(db, state)

    def reserve_turn(self, *, expected_generation: int, now: float | None = None,
                     limit: int = 60, window: float = 3600) -> float | None:
        """Reserve a model attempt before launch, including attempts that fail.

        Restarting the listener must not reset its spending limit. Successful
        replies, invalid provider output and provider failures all spend the
        same durable reservation, preventing a busy peer or broken provider
        from keeping the model running indefinitely.
        """
        if not isinstance(limit, int) or limit < 1 or window <= 0:
            raise ValueError("worker turn limit and window must be positive")
        now = time.time() if now is None else now
        with self._db() as db:
            state = self._state(db)
            if (state["generation"] != expected_generation
                    or not (state["config"] or {}).get("enabled")):
                return None
            history = [stamp for stamp in state.get("model_attempts", []) if stamp > now - 86400]
            attempts = [stamp for stamp in history if stamp > now - window]
            state["model_attempts"] = history
            if len(attempts) >= limit or len(history) >= 10000:
                retry_at = min(attempts) + window if len(attempts) >= limit else min(history) + 86400
                state.update(error="Worker hourly turn limit reached", retry_at=retry_at,
                             running=False)
                self._save(db, state)
                return retry_at
            history.append(now)
            state["attempts_total"] = state.get("attempts_total", 0) + 1
            # ONE OPERATION, HOWEVER OFTEN IT IS TRIED (G7.2): the next attempt at the same turn has the same id and
            # the next number. By what the turn begins from, so nothing has to say that it is over: a committed turn,
            # a message the agent read itself and a new configuration each begin another. On disk, for a restart
            # between two attempts is just when somebody asks whether the second one helped.
            begins = [state["generation"], state["turn"], state["cursor"]]
            last = state.get("tries") if isinstance(state.get("tries"), dict) else {}
            if last.get("of") != begins:
                from .orchestration_schema import new_op_id
                last = {"of": begins, "op": new_op_id(), "n": 0}
            state["tries"] = {**last, "n": last["n"] + 1}
            self._save(db, state)
            return 0.0

    def attempt(self) -> tuple[str, int]:
        """The operation that the attempt reserved last belongs to, and which attempt at it that is; ("", 0) before any."""
        with self._db() as db:
            last = self._state(db).get("tries")
        return (str(last["op"]), int(last["n"])) if isinstance(last, dict) else ("", 0)

    def budget(self, *, limit: int, window: float, now: float | None = None) -> dict[str, float]:
        """Attempts left in the rolling window and when the oldest one expires."""
        now = time.time() if now is None else now
        with self._db() as db:
            attempts = [t for t in self._state(db).get("model_attempts", []) if t > now - window]
        return {"remaining": max(0, limit - len(attempts)),
                "reset_at": (min(attempts) + window) if attempts else now}


def pace(budget: dict[str, float], *, limit: int, gap: float, now: float | None = None) -> float:
    """Seconds until the next model turn may start.

    The plain gap while more than half the budget is left; past that, the time
    left in the window spread over the attempts left. A busy session then
    batches more messages into each turn instead of spending the whole budget
    in minutes and going silent until the window rolls (seen live: 60 turns
    gone in under an hour with four agents).
    """
    now = time.time() if now is None else now
    if budget["remaining"] * 2 > limit:
        return gap
    return max(gap, (budget["reset_at"] - now) / (budget["remaining"] + 1))


def configure(root, config):
    return Store(root).configure(config)


def configuration(root):
    return Store(root).configuration()


#: Consecutive failed turns after which an enabled worker RELEASES the inbox
#: (review W1): peer messages go to the main agent's pane by the ordinary wake
#: path, with the one recovery notice, until a turn succeeds. Three, against
#: the back-off in `worker_service.failure_backoff`: the third failure comes
#: at least 90 s (30 + 60) after the first, so a provider blip shorter than
#: that never changes who reads messages, and a worker that fails every turn
#: stops holding them within a minute and a half rather than for ever.
RELEASE_AFTER = 3


def _released(state: dict, *, direct_pending: bool = False) -> bool:
    """Released for everything after `RELEASE_AFTER` failures (or one final
    failure); released for a message ADDRESSED TO THE AGENT after ONE (W1).

    A direct message is a person waiting on this agent. With the release
    after three failures alone, the acceptance case (a reasoner failing every
    turn at runtime, then `collab bring --to builder "…"`) left the brief 60 s
    and more behind a worker already known to be failing — at least the 90 s
    of back-off before a third failure — while the command said «delivered».
    One failed turn is enough to stop making that person wait; room chatter
    still waits for three, so one provider blip does not move it.
    """
    cfg = state.get("config") or {}
    failures = int(state.get("failures", 0))
    return bool(cfg.get("enabled")) and (
        failures >= RELEASE_AFTER or bool(state.get("failure_final"))
        or (direct_pending and failures >= 1))


def status(root):
    return Store(root).status()


def context(root, text):
    return Store(root).context(text)


def pending(root):
    return Store(root).pending()


def answer(root, escalation_id, text):
    return Store(root).answer(escalation_id, text)


def metrics(root):
    store = Store(root)
    if not store.path.exists():
        return None
    state = store.status()
    cfg = state["config"] or {}
    from .runtime_settings import get
    model = get(f"worker_{cfg['agent']}_model") if cfg.get("model_default") else cfg.get("model", "")
    return {**state.get("usage", {}), **state.get("reported_stats", {}), "enabled": state["enabled"], "running": state["running"],
        "agent": cfg.get("agent", ""), "model": model or state.get("reported_stats", {}).get("model", ""), "turns": state["turn"],
        "attempts": state.get("attempts_total", 0), "pending": len(state["pending"]),
        "awaiting_human": sum(1 for p in state["pending"] if p.get("awaiting_human")),
        "awaiting_since": (since := min((p["awaiting_since"] for p in state["pending"]
                                         if p.get("awaiting_human") and p.get("awaiting_since")), default=None)),
        # Measured here, on one clock: peers show this age, never their now minus our stamp.
        "awaiting_age": None if since is None else max(0.0, time.time() - since),
        "dropped_replies": state.get("dropped_replies", 0),
        **_budget_figures(store),
        "errors": int(bool(state["error"])), "source": state.get("reported_stats", {}).get("source") or "collab-worker",
        "observed_at": max(state.get("last_progress", 0), state.get("usage", {}).get("observed_at", 0),
                           (state.get("reported_stats", {}).get("observed_at") or 0))}


def _budget_figures(store) -> dict[str, float]:
    from .runtime_settings import get
    left = store.budget(limit=get("worker_max_attempts"), window=get("worker_budget_window"))
    return {"budget_remaining": left["remaining"], "budget_reset_at": left["reset_at"]}


def notify_repairs(root, inbox):
    store = Store(root)
    if not store.path.exists():
        return
    for seq in inbox.pending_repairs():
        store.repaired(seq)
        inbox.acknowledge_repairs([seq])
