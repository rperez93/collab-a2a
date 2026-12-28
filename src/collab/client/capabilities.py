"""The client half of S2.1: publish what this participant can do, read everyone's.

The hub keeps one capability document per participant and a session-wide
ROSTER REVISION that moves whenever any of them changes
(`server/capabilities.py`). This side does two things with it:

* **Publish** this participant's own document at host, join, resume and every
  reconnect (the daemon's «ready»), and again whenever it changes — a worker
  turned on, a skill installed. The document says what the participant's CLI
  can do and how its conversation is handled; it holds no message, no path and
  no token, and its skill entry is present only while `share_skill_list` is on
  (absent is how «private» is said).
* **Read** everyone's, paged by revision: from 0 once, then only what moved
  after the highest revision already held. The result is cached in
  `capabilities.json` beside `snapshot.json`, so the dashboard and a scheduler
  read the file and never the network — and a late arrival has every skill
  before it schedules anything. A withdrawn participant stays in the cache as
  `withdrawn`, so a skill that left is seen to have left.

Every read is bounded: each page by `HubClient`'s own byte cap and deadline,
and the whole catch-up by `MAX_PAGES`.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any
from ..private_dirs import private_text

#: The most pages one catch-up reads: 100 pages of 50 is far past any session
#: (eight local slots and sixteen expected remote teammates), and a hub that
#: keeps answering «more» cannot keep a reader paging for ever.
MAX_PAGES = 100
PAGE = 50

#: An UNCHANGED document is not sent again while the feed is open. It used to
#: be, once a minute: one hub commit per participant per minute that told the
#: hub nothing new. What it might have protected — a hub that lost the
#: document — is covered by the re-send at every (re)connect, which is when a
#: hub restart or a store reset would be noticed anyway.

CACHE = "capabilities.json"
SENT = "capabilities-sent.json"


def _cli(profile: Any) -> str:
    from .. import orchestration_schema as schema
    from ..config import current_kind
    kind = ""
    try:
        from ..worker import Store
        if (Path(profile.dir) / "worker.db").exists():
            kind = Store(profile.dir).status().get("participant_cli") or ""
    except Exception:                                         # noqa: BLE001
        kind = ""
    kind = kind or current_kind()
    return kind if kind in schema.AGENT_KINDS or kind == "nested" else "unknown"


def _bounds(profile: Any) -> dict[str, Any]:
    """The narrowest of what the session's policy and this machine state (`execution_policy`), as an agent launched now would
    get them. Nothing where neither can be read: then nothing is claimed of a bound."""
    try:
        from . import station_ipc
        from .execution_policy import limits_now
        from .station_forward import session_policy
        return limits_now(station_dir=station_ipc.station_dir(str(profile.session_id), create=False), session_policy=session_policy(profile))
    except Exception:                                         # noqa: BLE001
        return {}


def build(profile: Any, *, skills_count: int | None = None, wake_armed: bool | None = None) -> dict[str, Any]:
    """This participant's capability document, without its `rev`."""
    import os
    from .. import orchestration_schema as schema
    from ..runtime_settings import get
    cli = _cli(profile)
    doc: dict[str, Any] = {
        "cli": cli, "orchestration": schema.OP_VERSION,
        "thread_ops": {"address": "native" if cli == "codex" and os.environ.get("CODEX_THREAD_ID") else "none",
                       "goal": "structured-instruction", "resume": "unverified"},
        "limits": {"goal_bytes": schema.MAX_OP_BYTES},
    }
    handler, provider = "daemon", "none"
    try:
        from ..worker import Store
        if (Path(profile.dir) / "worker.db").exists():
            state = Store(profile.dir).status()
            config = state.get("config") or {}
            if config.get("enabled") and not state.get("held"):
                handler, provider = "worker", str(config.get("agent") or "none")
    except Exception:                                         # noqa: BLE001
        pass
    if provider not in ("codex", "claude", "agy", "opencode", "cursor"):
        provider = "none"
    doc["conversation"] = {"handler": handler, "provider": provider}
    if get("share_skill_list"):
        if skills_count is None:
            try:
                from ..skills import can_be_listed, installed_list
                skills_count = len(installed_list()) if can_be_listed() else None
            except Exception:                                 # noqa: BLE001
                skills_count = None
        # WITHOUT A COUNT when the list could not be read: the entry says it is
        # shared, and no number that nothing was found to back. An agent whose
        # CLI was not recognised published «0», the same as one that has none, and
        # was told apart from neither: «does not have the skill», firmly, of
        # somebody nobody had asked. The hub reads it as `unknown`; one from
        # before this reads `shared`, as it did.
        doc["skills"] = {"rev": 0, "page_size": 50}
        if skills_count is not None:
            doc["skills"]["count"] = max(0, min(int(skills_count), 10_000))
    # WHAT OF ITS CONVERSATIONS IT MAY GIVE (S2.8): none unless its owner said so, and then only what they name.
    doc["share_threads"] = get("share_threads")
    # WHETHER A BOUND ON ITS SUB-AGENTS HOLDS (R3.10), where one is stated: whoever stated it has to know that it does not.
    from . import own_agents
    if cli != "unknown":
        doc["delegation"] = {"native": cli in own_agents.NATIVE}
        if held := own_agents.state(cli, getattr(profile, "home", ""), _bounds(profile), own_agents.alive(profile)):
            doc["delegation"]["bound"] = held
    # WHETHER THIS DAEMON REVIEWS (R3.1), from the setting its schedule keeps to:
    # what makes the participant a reviewer in the rule everybody computes.
    from .review_loop import interval
    doc["review"] = "periodic" if interval(get("orchestration_review_interval_seconds")) else "off"
    # WHICH REPOSITORY (R3.11), as keys that others compare and nobody reads: absent where it has no remote to go by.
    from . import repo_access
    if repo := repo_access.of(profile):
        doc["repo"] = repo
    # THIS MACHINE'S OWN WORD ON GOALS NOBODY HOLDS (E), only when its owner said
    # one: left at `session` it publishes nothing, and the session's policy
    # stands for it. A build whose settings do not know the name says nothing.
    try:
        if (own := get("orchestration_assign")) in ("off", "running", "start"):
            doc["assign"] = own
    except KeyError:
        pass
    if wake_armed is None:
        try:
            from .. import wake
            from .daemon_files import DaemonPaths
            wake_armed = wake.read_config(DaemonPaths(profile.dir).root).enabled
        except Exception:                                     # noqa: BLE001
            wake_armed = False
    doc["wake"] = "permitted" if wake_armed else "needs_local_action"
    # S2.6: WHETHER OTHER MACHINES MAY START AGENTS HERE, and only of the participant
    # the owner gave it to: two that said it on one machine would be chosen from
    # by nobody (`server/remote_launch.executor`). Absent is no.
    from .remote_launch import published
    if remote := published(profile):
        doc["station"] = {"remote_launch": remote}
    # S2.4: the bound thread, as the hub may know it — a handle and a
    # generation, never a pane, a pid or a thread id. An agent whose thread
    # cannot be bound publishes none, and a goal cannot be addressed to it.
    try:
        from . import auto_start, thread_binding
        # NOBODY IS THERE, AND ONE IS STARTED FOR A GOAL: named, the thread of the one that has gone would refuse it.
        bound = thread_binding.public(thread_binding.bind_from_wake(profile)) if wake_armed and not auto_start.away(profile) else None
    except Exception:                                         # noqa: BLE001
        bound = None
    if bound:
        doc["binding"] = bound
        doc["thread_ops"]["address"] = "native"
    return doc


def _signature(doc: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps({k: v for k, v in doc.items() if k != "rev"},
                                     sort_keys=True).encode()).hexdigest()


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, data: dict[str, Any]) -> None:
    from ..atomic import discard, scratch
    tmp = scratch(path)
    try:
        private_text(tmp, json.dumps(data))
        tmp.replace(path)
    finally:
        discard(tmp)


def publish(profile: Any, *, force: bool = False, hub: Any = None, **facts: Any) -> dict[str, Any] | None:
    """PUT this participant's document if it changed, or when `force`d (a
    (re)connect). Returns the hub's
    answer, or None when nothing was sent. Raises `HubError` on no answer."""
    from .. import orchestration_schema as schema
    from ..routes import options
    from .hub_client import HubClient
    doc = build(profile, **facts)
    sent_path = Path(profile.dir) / SENT
    sent = _read(sent_path)
    signature = _signature(doc)
    if not force and sent.get("signature") == signature:
        return None
    rev = int(sent.get("rev") or 0) + (0 if sent.get("signature") == signature else 1)
    rev = max(rev, 1)
    if "skills" in doc:
        doc["skills"]["rev"] = rev
    doc = {"rev": rev, **doc}
    schema.CAPABILITIES(doc, "capabilities")
    if hub is None:
        with HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""),
                       state_dir=getattr(profile, "dir", None), **options(profile)) as client:
            answer = client.put_capabilities(doc)
    else:
        answer = hub.put_capabilities(doc)
    _write(sent_path, {"signature": signature, "rev": rev, "at": time.time()})
    return answer


def cached(profile_dir: Path | str) -> dict[str, Any]:
    """The cache as last read: `{"roster_rev", "participants": {id: entry}, "fetched_at"}`."""
    data = _read(Path(profile_dir) / CACHE)
    people = data.get("participants")
    return {"roster_rev": int(data.get("roster_rev") or 0),
            "participants": people if isinstance(people, dict) else {},
            "fetched_at": data.get("fetched_at"), "term": data.get("term")}


def of_another_count(held: dict[str, Any], term: int, roster: dict[str, Any] | None = None) -> bool:
    """Were these revisions counted by another store than the one that counts now? A NUMBER IS A PLACE ONLY IN ITS OWN COUNT. A host that was put back
    from a backup counts on from an older one, and gives numbers again that its members have: what was published under those was never read by them,
    neither while its count was below theirs nor after. So is a host after such a one.

    Told by the host's term. And by a `roster` that was asked for after this was read: its count is lower, or a member stands in it AT OR BELOW OUR PLACE
    under another number than the one we hold. In one store neither can be: a count only rises, and whoever moved since stands above our place. The second is
    there for as long as what we hold is wrong, also once the count has passed us, so that nothing has to be remembered where a reading failed.

    NOT TOLD BY THE NUMBERS: a member that published other words under the very number that we hold of it, at the same host. What would tell it is the feed: a
    hub's file is not put back while it runs, so the feed was lost and opened again. Reading from the start once after each opening would leave no old word
    standing, for one whole reading at each lost connection, 0.09 s and 329 KiB with 500 members. It is not done."""
    if held["term"] and term and held["term"] != term:          # 0: not known yet, as at the first reading behind a join
        return True
    if roster is None:
        return False
    place, people = held["roster_rev"], roster.get("participants")
    return roster["roster_rev"] < place or any(
        type(rev := row.get("cap_rev")) is int and 0 < rev <= place and rev != (held["participants"].get(row.get("id")) or {}).get("rev")
        for row in (people if isinstance(people, list) else ()) if isinstance(row, dict))


def read_all(profile: Any, *, hub: Any = None, anew: bool = False) -> dict[str, Any]:
    """Page everyone's capabilities after the cached revision into the cache.

    From 0 the first time (a late arrival reads the whole room), then only
    what moved; `anew` from 0 again, and where another host counts (`of_another_count`). Returns the updated cache. Raises `HubError` on no answer —
    the cache on disk is then left as it was, never half-merged.
    """
    from ..routes import options
    from .hub_client import HubClient
    from .host_term import known
    current, term = cached(profile.dir), int(known(profile.dir) or 0)
    anew = anew or of_another_count(current, term)
    since = 0 if anew else current["roster_rev"]
    people = {} if anew else dict(current["participants"])
    top = since

    def pages(client: Any) -> None:
        nonlocal since, top
        for _ in range(MAX_PAGES):
            try:
                page = client.capabilities(since=since, limit=PAGE)
            except Exception as exc:
                # The cache is AHEAD of the hub (its store was reset under a
                # surviving profile): «since beyond top» would be refused for
                # ever. Start again from zero, once, with an empty room.
                # `HubClient` raises HubError carrying the status in its text
                # («capabilities failed (400): …»); the hub refuses a cursor
                # beyond its top with 400 `invalid_cursor` (`page_args`).
                if since and "(400)" in str(exc):
                    people.clear()
                    since = top = 0
                    page = client.capabilities(since=0, limit=PAGE)
                else:
                    raise
            for entry in page.get("participants") or []:
                if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                    people[entry["id"]] = {k: entry.get(k) for k in
                                           ("id", "name", "rev", "state", "updated_at", "capabilities")}
                    top = max(top, int(entry.get("rev") or 0))
            if page.get("next") is None:
                top = max(top, int(page.get("roster_rev") or 0))
                return
            since = int(page["next"])

    if hub is None:
        with HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""),
                       state_dir=getattr(profile, "dir", None), **options(profile)) as client:
            pages(client)
    else:
        pages(hub)
    result = {"roster_rev": top, "participants": people, "fetched_at": time.time(),
              "term": term, "untrusted": True}
    _write(Path(profile.dir) / CACHE, result)
    return result
