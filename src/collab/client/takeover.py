"""Taking a session over from its host (H6.3) – the standby's half. `server/handoff.py` is the other.

Run by the standby's waiting process (`collab.standby_main`), which holds the
address the session will be served at; and again by whatever starts next, if
that process died on the way.

WHAT MAKES A CRASH HARMLESS. Until the grant is on this disk nothing here has
changed, and asking for it again gives the same one. From then on `grant.json`
is the to-do list: every step below looks at what is there, does only what is
missing, and the file goes last. Two rules hold between the steps:

* THE COPY BECOMES THE SESSION IN ONE TRANSACTION, still under its own name: the
  next term, this member as its host, the grant among the session's own, a new
  invite, and the line that tells everybody. A file that is half that is never
  seen by anybody.
* ONLY THEN DOES IT GET THE NAME A HUB OPENS, and never over a file that says it
  still holds a session.

EVERY STEP IS ON THE DISK, name and bytes, before the next one leans on it.

WHAT IS CHECKED. The grant must follow, by its signature, from the host this
machine enrolled with; name this machine's key; and, in the details that come
with it, the very snapshot held here and the claim it was asked with. One that
does not is not kept.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from .. import succession
from ..protocol import DEFAULT_ROOM, EXT_PREFIX, KIND_SYSTEM, Envelope
from ..server import authority
from ..server.replica import ReplicaError
from . import standby
from .standby import _sync
from ..private_dirs import private_db

#: The grant, from its arrival until the hub it is for has been started.
PENDING = "grant.json"


def pending(directory: Path) -> dict[str, Any]:
    try:
        doc = json.loads((Path(directory) / PENDING).read_text())
        return doc if isinstance(doc, dict) and isinstance(doc.get("link"), dict) else {}
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        # It was written whole and synced: this is a damaged disk, and carrying
        # on as if there were no grant would leave the session with no host.
        raise ReplicaError("damaged", f"{Path(directory) / PENDING} cannot be read ({exc})") from None


def _ask(profile: Any, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    from .light_http import LightError, get_json
    try:
        said = get_json(profile, f"{EXT_PREFIX}{path}", params=params, maximum=64 * 1024, timeout=15.0, deadline=30.0)
    except LightError as exc:
        code = next((known for known in ("granted_to_another", "not_the_last_round", "not_the_standby", "not_frozen",
                                         "bad_signature") if exc.status and f'"{known}"' in str(exc)), "unreachable")
        if code == "granted_to_another" and not _refused_by_the_host(profile, params or {}, str(exc)):
            raise ReplicaError("unproven", "whoever answers at the host's address says that another machine has the "
                                           "session, and does not prove that it is the host") from None
        raise ReplicaError(code, str(exc)[:400]) from None
    return said if isinstance(said, dict) else {}


def _refused_by_the_host(profile: Any, asked: dict[str, Any], said: str) -> bool:
    """Whether that refusal is signed, for the very claim it answers, by the host
    this machine enrolled with. A session at term 1 has a host nobody made prove
    itself, and this answer ends a standby."""
    try:
        signature = json.loads(said[said.index("{"):])["detail"]["signature"]
    except (ValueError, KeyError, TypeError):
        return False
    return succession.signed_by(standby.Keys(Path(profile.dir) / "standby").host_signing(), "refused", {
        "session": profile.session_id, "claim": asked.get("claim")}, signature)


def is_ours_to_take(profile: Any) -> bool:
    """Whether the host is handing the session to this machine, or already let go
    for it. No answer is no."""
    try:
        said = _ask(profile, "/handoff")
    except ReplicaError:
        return False
    return (said.get("state") in (authority.FROZEN, authority.RELINQUISHED)
            and said.get("participant") == profile.participant_id)


def attempt(profile: Any, chosen: dict[str, Any], *, seconds: float = 600.0) -> bool:
    """Take the session over if its host is handing it to this machine. True
    when a hub should be started here (`start`); False when nothing is under way."""
    directory, said = Path(profile.dir) / "standby", None
    if not pending(directory):
        said = _ask(profile, "/handoff")
        if (said.get("state") not in (authority.FROZEN, authority.RELINQUISHED)
                or said.get("participant") != profile.participant_id):
            return False
    # ONE HOLD FROM THE LAST ROUND TO THE END. Let go of in between, another round
    # could begin on a copy that the host was giving the session away for.
    with standby.Replica(directory, profile.session_id).alone():
        if not pending(directory):
            if said is None:
                return False                    # another process finished it in this moment
            _take_the_grant(profile, directory, said, chosen, seconds)
        _finish(profile)
    return True


def _take_the_grant(profile: Any, directory: Path, said: dict[str, Any], chosen: dict[str, Any],
                    seconds: float) -> None:
    # BEFORE THE HOST GIVES ANYTHING UP. Found after it, a session file in
    # the way left the session with no host at all.
    _may_replace(Path(profile.dir) / "hub.db", int(said.get("term") or 0) + 1)
    # THE LAST ROUND, whatever is held: «frozen» in our own record may be
    # of a handoff that was given up since. Once relinquished the host has
    # nothing newer, and the grant names the snapshot it was given for.
    state = (standby.one_round(profile, seconds=seconds, locked=True).state if said["state"] == authority.FROZEN
             else standby.Replica(directory, profile.session_id).state(strict=True))
    if state.authority != authority.FROZEN and said["state"] != authority.RELINQUISHED:
        raise ReplicaError("not_the_last_round", "the copy is not of the frozen session")
    # WHO WAS GIVEN IT ONLY THE HOST KNOWS, and it is asked whatever is held here.
    # This machine used to conclude it: it could not read its own copy for five
    # seconds, took that for «it was another», and stopped for good – the one
    # machine that had the session (review R9c-1).
    keys = standby.Keys(directory)
    holds = {"snapshot": state.snapshot, "missing": len(state.owed), "lost": len(set(state.missing) - set(state.owed)),
             "claim": _claim(directory, "" if said["state"] == authority.RELINQUISHED else state.snapshot)}
    said = _ask(profile, "/handoff/finish", {**holds, "signature": succession.sign(
        keys.signing()[0], "holds", {**holds, "session": profile.session_id})})
    _check(said, profile, state, keys, holds["claim"])
    from ..server.tokens import new_secret
    succession.write_private(directory / PENDING, {
        "link": said["link"], "title": str(said["details"].get("title") or "")[:200], "invite": new_secret(), "serve": {
            k: chosen.get(k) or "" for k in ("domain", "url", "bind", "port")}})


def _claim(directory: Path, snapshot: str) -> str:
    """What this machine, and no copy of it made before now, asks with: made up
    once for one snapshot and on the disk before the host hears it. A second
    claim after a crash would be refused as another machine's. With no `snapshot`
    – the host has let go, and any claim of this machine's was made before – the
    one that is here, whatever it was made for."""
    path = directory / "claim.json"
    try:
        doc = json.loads(path.read_text())
        if (not snapshot or doc["snapshot"] == snapshot) and type(doc["claim"]) is str:
            return doc["claim"]
    except FileNotFoundError:
        pass
    except (ValueError, KeyError, TypeError) as exc:
        raise ReplicaError("damaged", f"{path} cannot be read ({exc})") from None
    claim = os.urandom(24).hex()
    succession.write_private(path, {"snapshot": snapshot, "claim": claim})
    return claim


def _check(said: dict[str, Any], profile: Any, state: standby.State, keys: standby.Keys, claim: str) -> None:
    link, details = said.get("link"), said.get("details")
    known = succession.Term(state.term, keys.host_signing())
    reached = succession.follow(profile.session_id, known, [link])
    if (int(reached), getattr(reached, "key", "")) != (state.term + 1, keys.signing()[1]) \
            or not isinstance(details, dict) or link["grant"].get("details") != succession.digest(details) \
            or details.get("participant") != profile.participant_id \
            or details.get("snapshot") != state.snapshot or details.get("claim") != claim:
        raise ReplicaError("bad_grant", "the host's answer does not hand this session, as copied here, to "
                                        "this machine")


def _term_of(path: Path) -> tuple[str, int]:
    """(state, term) of a session's file; ("", 0) for none. SQLite finishes or
    undoes a commit this machine died in as the file is opened, so what is
    read is always one of the two and never «neither»."""
    from ..server.host_role import Busy, Unreadable, file_state
    try:
        held = file_state(path)
    except Busy as exc:
        raise ReplicaError("busy", str(exc)) from None
    except Unreadable as exc:
        raise ReplicaError("damaged", str(exc)) from None
    return held.get("state", ""), int(held.get("term") or 0)


def _may_replace(live: Path, term: int) -> None:
    """Refuse unless nothing is under the name a hub opens, or a file that says
    itself that it no longer holds the session."""
    state, held = _term_of(live)
    if live.exists() and (state not in (authority.RELINQUISHED, authority.STANDBY) or held >= term):
        raise ReplicaError("live_file", f"{live} still holds a session; it was not replaced")


def finish(profile: Any) -> None:
    """From a grant on this disk to a session ready to be served. Any part of it
    may have been done already.

    NO ROUND RUNS BESIDE IT. A `collab standby sync` begun before the grant went
    on after it, found the copy gone and put a whole second one in its place,
    which every later try then stopped at (review R9-6)."""
    with standby.Replica(Path(profile.dir) / "standby", profile.session_id).alone():
        _finish(profile)


def _finish(profile: Any) -> None:
    home, directory = Path(profile.dir), Path(profile.dir) / "standby"
    doc = pending(directory)
    grant = doc["link"]["grant"]
    term, copy, live = int(grant["term"]), directory / standby.NAME, home / "hub.db"
    if copy.exists():
        _may_replace(live, term)                    # asked before too; nothing here is worth a session
        if _term_of(copy)[0] == authority.STANDBY:
            _adopt(copy, doc, profile)
        if _term_of(copy) != (authority.ACTIVE, term):
            raise ReplicaError("bad_copy", "the copy did not become the session")
        # BEFORE THE FILE IS WHERE A HUB LOOKS: a hub on it without this key
        # would make another, which no member could follow the grant to.
        private, public = standby.Keys(directory).signing()
        succession.write_private(home / succession.FILE, {"private": private, "public": public})
        _move_files(directory / "files", home / "files")
        for name in ("hub.db-wal", "hub.db-shm"):       # of the file about to go
            (home / name).unlink(missing_ok=True)
        os.replace(copy, live)
        _sync(home)
    elif _term_of(live) != (authority.ACTIVE, term):
        raise ReplicaError("bad_copy", "neither the copy nor the session it was to become is here")
    # An enrolment from when this machine hosted the session before, and what
    # this one knew of its own host: neither is true any more. ONCE, for the first
    # of them: the grant goes only after the hub serves, so a process that dies in
    # between leaves it, and whoever comes by next finishes again, beside a host
    # that may have enrolled a standby of its own by then.
    if not doc.get("settled"):
        (home / "replica" / "standby.json").unlink(missing_ok=True)
    for name in ("replica.json", "claim.json"):
        (directory / name).unlink(missing_ok=True)
    standby.Keys(directory).forget_host()
    _settle(profile, doc)


def _move_files(source: Path, target: Path) -> None:
    target.mkdir(mode=0o700, exist_ok=True)
    if source.is_dir():
        for path in source.iterdir():
            if not path.name.endswith(authority.RECEIVING):
                os.replace(path, target / path.name)
        _sync(target)


def _adopt(copy: Path, doc: dict[str, Any], profile: Any) -> None:
    from ..server import launch_invites, remote_launch_grants
    from ..server.session import INVITE_MAX_USES, INVITE_TTL
    from ..server.store import token_hash
    grant, now = doc["link"]["grant"], time.time()
    db = sqlite3.connect(private_db(copy), isolation_level=None)
    try:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        authority.adopt(db, int(grant["term"]), now)
        # WHAT DID NOT COME IS NOT «available» HERE: the list said so to everybody for good, and each fetch that the file was gone. THE DISK SAYS WHICH. Where nobody
        # named a copy, the row says where its bytes may be yet.
        came = {path.name for path in (copy.parent / "files").iterdir()} if (copy.parent / "files").is_dir() else set()
        for file_id, in db.execute("SELECT id FROM files WHERE state='available'").fetchall():
            if file_id not in came:
                db.execute("UPDATE files SET state='expired', source=CASE WHEN COALESCE(source, '')='' THEN ? ELSE source END WHERE id=?",
                           (f"none that is known; it did not come over at the handoff, and may lie yet on the former host's machine as `files/{file_id}` in this session's directory", file_id))
        db.execute("INSERT OR REPLACE INTO succession (term, link) VALUES (?,?)",
                   (int(grant["term"]), json.dumps(doc["link"])))
        name = db.execute("SELECT name FROM participants WHERE id=? AND revoked=0",
                          (profile.participant_id,)).fetchone()
        if name is None:
            raise ReplicaError("bad_copy", "this machine's member is not in the session it was handed")
        # ONE HOST. The one before is a member from here, with the token it had.
        db.execute("UPDATE participants SET is_host = (id = ?)", (profile.participant_id,))
        # NO LINK SHARED BEFORE OPENS THIS HOST: they lead to the old address.
        db.execute("DELETE FROM invites")
        launch_invites.close(db)
        launch_invites.change_hands(db, profile.participant_id)
        db.execute("INSERT INTO invites (code_hash, created_at, expires_at, max_uses, uses) VALUES (?,?,?,?,0)",
                   (token_hash(doc["invite"]), now, now + INVITE_TTL, INVITE_MAX_USES))
        closed = remote_launch_grants.change_hands(db)
        told = [(f"{name[0]}'s machine hosts this session now",
                 {"event": "handoff-done", "participant": profile.participant_id, "term": int(grant["term"])})]
        if closed:
            # ONCE, and here: whoever allowed it gave their yes to the host before.
            told.append((f"no longer open to launches from other members: the machine of {', '.join(closed.values())}. That "
                         "was allowed under the host before; whoever wants it still runs `collab remote-launch allow`, or "
                         "`ask`, on that machine again",
                         {"event": "remote-launch-ended", "participants": list(closed)}))
        for text, body in told:
            env = Envelope(kind=KIND_SYSTEM, sender="collab", room=DEFAULT_ROOM, text=text, body=body)
            env.seq = int(db.execute("INSERT INTO events (kind, room, sender, ts, payload) VALUES (?,?,?,?,'')",
                                     (env.kind, env.room, env.sender, env.ts)).lastrowid)
            db.execute("UPDATE events SET payload=? WHERE seq=?", (json.dumps(env.to_dict()), env.seq))
        db.execute("COMMIT")
        # All of it in the one file that is about to be renamed.
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except authority.WrongState as exc:
        raise ReplicaError(exc.code, exc.detail) from None
    except sqlite3.Error as exc:
        raise ReplicaError("bad_copy", f"the copy could not become the session: {exc}") from None
    finally:
        db.close()                      # an open transaction is rolled back by it


def _settle(profile: Any, doc: dict[str, Any]) -> None:
    """The records a host has: `hub.json`, and a profile that says so."""
    from ..server.session import HubConfig
    from ..server.tunnel import free_port
    serve = doc["serve"]
    cfg = HubConfig.load(profile.session_id, profile.home)
    # ONCE, and that it was done is kept with the grant: from then on `hub.json`
    # is a running hub's, whose link its host may have rotated. The one from an
    # earlier time as host looks no different, so it is not asked.
    if cfg is None or not doc.get("settled"):
        cfg = HubConfig(
            session_id=profile.session_id, host_name=profile.name, home=str(profile.home),
            title=str(doc.get("title") or ""),
            port=int(serve.get("port") or 0) or free_port(), bind=str(serve.get("bind") or "127.0.0.1"),
            invite=doc["invite"], host_token=profile.token, working_path=getattr(profile, "working_path", "") or "",
            # THE ADDRESS MEMBERS WERE TOLD, by the means it was served by.
            domain=str(serve.get("domain") or ""), domain_from="flag" if serve.get("domain") else "",
            tunnel_mode="own" if serve.get("domain") else "", no_tunnel=not serve.get("domain"),
            fixed_url=str(serve.get("url") or ""), taken_over=True)
        cfg.save()
        # ON THE DISK BEFORE «settled» IS: a power cut that took this back and left
        # that would start the hub on whatever `hub.json` was here before.
        _sync(cfg.dir / "hub.json")
        _sync(cfg.dir)
        succession.write_private(Path(profile.dir) / "standby" / PENDING, {**doc, "settled": True})
    profile.is_host, profile.url, profile.host_name = True, cfg.local_url, profile.name
    profile.save(make_current=False)
    _sync(Path(profile.dir) / "profile.json")
    _sync(Path(profile.dir))


#: Seconds to wait for the new hub to serve. `collab host` waits as long.
READY = 45.0


def start(profile: Any) -> int:
    """Start the hub this machine now hosts, unless one runs; its pid once it
    SERVES, or 0. Until then the grant stays: a hub that died on its way up is
    started again by whoever comes by next, and nobody else would."""
    from ..server.session import HubConfig, lock_holder, spawn_hub
    from .daemon_files import DaemonPaths
    from .exclusive import NOT_SAID, stamp_for
    cfg = HubConfig.load(profile.session_id, profile.home)
    if cfg is None:
        return 0
    if (running := lock_holder(cfg)) is None:
        pid = spawn_hub(cfg, {**os.environ, "COLLAB_HOME": cfg.home}, DaemonPaths(cfg.dir).root / "hub.log")
    else:
        pid = running.pid
    until = time.monotonic() + READY
    while pid and (HubConfig.load(profile.session_id, profile.home) or cfg).ready_pid != pid:
        # NOT SAID IS NOT ENDED: a `ps` that did not answer was read as a hub that had died, and the start was given up.
        if time.monotonic() >= until or not (began := stamp_for(pid).started) and began is not NOT_SAID:
            return 0
        time.sleep(0.1)
    if pid:
        from .. import standby_main
        standby_main.forget_choice(Path(profile.dir) / "standby")
        (Path(profile.dir) / "standby" / PENDING).unlink(missing_ok=True)
    return pid


__all__ = ["PENDING", "attempt", "finish", "pending", "start"]
