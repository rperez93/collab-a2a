"""The reservation ledger: what a reasoning turn may cost, promised before it is asked (R3.7, the hub half).

Plan 4.4, «Token budget». Several daemons may spend one provider account, and
each knows only its own turns. So before a turn a daemon RESERVES what it may
use, here, where all of them ask; the check and the insert are one
transaction, and two machines racing for the last turn get one yes.

* `budget.reserve` – the turn's estimate, against an account. Granted, or
  refused `budget_exhausted`, naming the limit reached and when room returns.
* `budget.settle` – what it used, once. A figure nobody reported is charged
  as reserved: unknown usage is never free.
* `budget.release` – nothing was sent to a provider; nothing is charged, the
  turn included.

THE WINDOW ROLLS, an hour from each reservation. While it is unsettled it
counts in full, and stays counted in full until its window ends if nobody
ever settles it – which is what a daemon that died mid-turn leaves behind.
One that comes back finds its open reservations in `GET /budget` and settles
the ones it cannot account for as unknown.

THREE LIMITS – turns, input tokens, output tokens – and the first one reached
applies. Each is held TWICE: for the account, and for the participant asking,
or a daemon could buy more turns by making up another account's name.

AN ACCOUNT IS A LABEL its owner sets, the same on each machine that shares the
subscription, and never derived from a provider's account id: members could
guess an e-mail address from its hash. Without one a participant is an account
of its own. The two are kept in separate names (`_account`), so a label
spelled like somebody's id is not that somebody.

A LABEL SPEAKS FOR ONE PARTY: a member and the agents its machine brought in,
the host's own among them. Anybody can write any label, and shared by all who
wrote the same one, a guest that named another member's account used up that
member's hour. So two machines of ONE person, whose agents joined by themselves,
are two allowances: the hub cannot tell them from that guest.

ONLY A NEW REASONING TURN EVER ASKS THIS. Messages, delivery, cancellation,
recovery and the checks that cost no tokens do not, so a spent budget loses
nothing and stops nothing else. Worker turns are not here either: participant
metrics report those.

WHAT IT CANNOT DO. The hub never sees the provider call. It holds honest
daemons to one allowance, and one that does not ask is not stopped.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

from ..orchestration_schema import TURN_INPUT_TOKENS, TURN_OUTPUT_TOKENS

SCHEMA = """
CREATE TABLE IF NOT EXISTS turn_reservations (
    holder_id     TEXT NOT NULL,
    request_id    TEXT NOT NULL,
    account       TEXT NOT NULL,
    reason        TEXT NOT NULL,
    state         TEXT NOT NULL,
    input_tokens  INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    used_input    INTEGER,
    used_output   INTEGER,
    at            REAL NOT NULL,
    PRIMARY KEY (holder_id, request_id)
);
CREATE INDEX IF NOT EXISTS turn_reservations_account ON turn_reservations(account, at);
CREATE INDEX IF NOT EXISTS turn_reservations_at ON turn_reservations(at);
"""

KINDS = frozenset({"budget.reserve", "budget.settle", "budget.release"})

#: The plan's rolling window and its defaults: twelve turns at the per-turn
#: caps (8,000 in, 1,000 out). Each is the session policy's to say (`limits`);
#: this is what an envelope that leaves one out means.
WINDOW_SECONDS = 3600.0
TURNS = 12
INPUT_TOKENS = TURNS * TURN_INPUT_TOKENS
OUTPUT_TOKENS = TURNS * TURN_OUTPUT_TOKENS

#: How long a granted turn may wait to start. A daemon cut off from the hub may
#: still start what it had reserved; past this it reserves again, so that a
#: turn is not begun when the window that paid for it is nearly over.
START_WITHIN_SECONDS = 600.0

#: Reservations held at once, over all accounts. A row leaves with its window,
#: so this is a rate: against the policy's own ceiling of 1,440 turns an hour
#: it is seven accounts at that ceiling, and against the default it is eight
#: hundred. MEASURED full: 10,000 rows take 2.2 MB with their indexes
#: (test_the_ledger_costs_what_its_cap_was_set_against).
MAX_RESERVATIONS = 10_000

#: What a row is charged. A released one is not even a turn.
_CHARGED = ("CASE WHEN state='released' THEN 0 ELSE 1 END",
            "CASE state WHEN 'released' THEN 0 WHEN 'settled' THEN COALESCE(used_input, input_tokens)"
            " ELSE input_tokens END",
            "CASE state WHEN 'released' THEN 0 WHEN 'settled' THEN"
            " COALESCE(used_output, output_tokens) ELSE output_tokens END")
_NAMES = ("turns", "input_tokens", "output_tokens")


def _account(db: sqlite3.Connection, label: str | None, holder_id: str) -> str:
    """The name one allowance is kept under: a label within its holder's party, else the participant itself."""
    if not label:
        return f"participant:{holder_id}"
    from ..parties import party
    from .launch_invites import host_marks, marks
    return f"label:{party({**host_marks(db), **marks(db)}, holder_id)}:{label}"


def limits(policy_doc: dict[str, Any]) -> tuple[int, int, int]:
    """(turns, input tokens, output tokens) per window, from the session's envelope."""
    said = policy_doc.get("limits") or {}
    return (int(said.get("reasoning_turns_per_hour", TURNS)), int(said.get("reasoning_input_tokens_per_hour", INPUT_TOKENS)),
            int(said.get("reasoning_output_tokens_per_hour", OUTPUT_TOKENS)))


def _spent(db: sqlite3.Connection, column: str, value: str, now: float) -> list[tuple]:
    """(at, turns, input, output) of every row charged to an account or a
    participant in the window, oldest first."""
    return db.execute(f"SELECT at, {', '.join(_CHARGED)} FROM turn_reservations"
                      f" WHERE {column}=? AND at > ? AND state != 'released' ORDER BY at",
                      (value, now - WINDOW_SECONDS)).fetchall()


def _wait(rows: list[tuple], place: int, wanted: int, limit: int, now: float) -> float | None:
    """Seconds until `wanted` fits under `limit`, 0 when it does now, or None
    when it never will (more is wanted than the limit holds)."""
    if wanted > limit:
        return None
    over, freed = sum(row[place] for row in rows) + wanted - limit, 0.0
    for row in rows:                # oldest first: the order they leave the window
        if over <= 0:
            break
        over -= row[place]
        freed = max(1.0, row[0] + WINDOW_SECONDS - now)
    return freed


def _reserve(db: sqlite3.Connection, body: dict[str, Any], holder: str, now: float,
             allowed: tuple[int, int, int]) -> dict[str, Any]:
    from .operations import Refused
    db.execute("DELETE FROM turn_reservations WHERE at <= ?", (now - WINDOW_SECONDS,))
    request_id, account = body["request_id"], _account(db, body.get("account"), holder)
    wanted = (1, int(body["input_tokens"]), int(body["output_tokens"]))
    held = db.execute("SELECT * FROM turn_reservations WHERE holder_id=? AND request_id=?",
                      (holder, request_id)).fetchone()
    if held is not None:
        same = (held["state"], held["account"], held["input_tokens"], held["output_tokens"])
        if same != ("reserved", account, *wanted[1:]):
            raise Refused(409, "request_used", f"{request_id} was already reserved; a new turn "
                                               "needs a new request_id")
        return {"result": "already_reserved", "start_by": held["at"] + START_WITHIN_SECONDS}
    worst: tuple[float, str] | None = None
    for whose, column, value in (("this account", "account", account),
                                 ("this participant", "holder_id", holder)):
        rows = _spent(db, column, value, now)
        for place, (name, want, limit) in enumerate(zip(_NAMES, wanted, allowed), start=1):
            wait = _wait(rows, place, want, limit, now)
            if wait is None:
                raise Refused(409, "budget_exhausted", f"{name}: a turn asks for {want} and "
                                                       f"{whose} may use {limit} an hour")
            if wait > 0 and (worst is None or wait > worst[0]):
                worst = (wait, f"{name}: {whose} has used {sum(r[place] for r in rows)} of "
                               f"{limit} this hour")
    if worst is not None:
        # NOT A 429: that means «send the same operation again», and a client
        # would hold the turn in its queue for an hour. This turn is not
        # happening; `retry_after` says when a new one could.
        raise Refused(409, "budget_exhausted", worst[1], retry_after=int(worst[0]) + 1)
    if db.execute("SELECT COUNT(*) FROM turn_reservations").fetchone()[0] >= MAX_RESERVATIONS:
        raise Refused(429, "reservations_full", "the hub holds as many reservations as it keeps",
                      retry_after=60)
    db.execute("INSERT INTO turn_reservations (holder_id, request_id, account, reason, state,"
               " input_tokens, output_tokens, at) VALUES (?,?,?,?,'reserved',?,?,?)",
               (holder, request_id, account, body["reason"], *wanted[1:], now))
    return {"result": "reserved", "start_by": now + START_WITHIN_SECONDS}


def apply(db: sqlite3.Connection, op: dict[str, Any], issuer_id: str, now: float,
          policy_doc: dict[str, Any]) -> dict[str, Any]:
    """One budget operation, inside its commit. A reservation is found by its
    holder's id and the request's, so nobody settles or releases another's."""
    from .operations import Refused
    body = op["body"]
    if op["kind"] == "budget.reserve":
        return _reserve(db, body, issuer_id, now, limits(policy_doc))
    row = db.execute("SELECT * FROM turn_reservations WHERE holder_id=? AND request_id=?",
                     (issuer_id, body["request_id"])).fetchone()
    if row is None:
        raise Refused(404, "unknown_reservation",
                      f"no reservation of yours {body['request_id']}: never made, or its hour is over")
    ending = "settled" if op["kind"] == "budget.settle" else "released"
    used = (body.get("input_tokens"), body.get("output_tokens"))
    if row["state"] != "reserved":
        if (row["state"], row["used_input"], row["used_output"]) == (ending, *used):
            return {"result": f"already_{ending}"}
        raise Refused(409, f"reservation_{row['state']}",
                      f"{body['request_id']} was already {row['state']}")
    db.execute("UPDATE turn_reservations SET state=?, used_input=?, used_output=? WHERE holder_id=?"
               " AND request_id=?", (ending, *used, issuer_id, body["request_id"]))
    return {"result": ending}


def read(store, viewer_id: str, label: str | None, policy_doc: dict[str, Any]) -> dict[str, Any]:
    """What one account and this participant have used this hour, and the
    reader's open reservations. The account is the one it NAMES, within its own
    party, or its own: what another party used under that name is not shown."""
    now, allowed = time.time(), dict(zip(_NAMES, limits(policy_doc)))

    def figures(column: str, value: str) -> dict[str, Any]:
        rows = _spent(store._db, column, value, now)
        unknown = store._db.execute(
            f"SELECT COUNT(*) FROM turn_reservations WHERE {column}=? AND at > ? AND state='settled'"
            " AND (used_input IS NULL OR used_output IS NULL)",
            (value, now - WINDOW_SECONDS)).fetchone()[0]
        return {**{name: sum(r[n] for r in rows) for n, name in enumerate(_NAMES, start=1)},
                "charged_as_reserved": unknown}
    with store._lock:
        account = _account(store._db, label, viewer_id)
        return {"window_seconds": WINDOW_SECONDS, "limits": allowed,
                "account": figures("account", account),
                "participant": figures("holder_id", viewer_id),
                "open": [{"request_id": r["request_id"], "reason": r["reason"], "at": r["at"],
                          "start_by": r["at"] + START_WITHIN_SECONDS}
                         for r in store._db.execute(
                             "SELECT * FROM turn_reservations WHERE holder_id=? AND state='reserved'"
                             " AND at > ? ORDER BY at LIMIT 100", (viewer_id, now - WINDOW_SECONDS))]}


__all__ = ["INPUT_TOKENS", "KINDS", "MAX_RESERVATIONS", "OUTPUT_TOKENS", "SCHEMA",
           "START_WITHIN_SECONDS", "TURNS", "WINDOW_SECONDS", "apply", "limits", "read"]
