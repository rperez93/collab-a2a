"""The one-step join.

Joining is not "connect, then work out what to do".  By the time this returns
the token is stored, the daemon is up and confirmed live, the other side has
been told who arrived, and the caller has the snapshot needed to say something
useful immediately.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

from .. import own_python
from .. import owner as ownership
from ..config import SessionProfile, check_session_id, resolve_name, repo_for_home
from ..protocol import DEFAULT_ROOM
from . import context as ctx
from . import exclusive
from .daemon_files import (DaemonPaths, effective_state, is_running,
                           open_log, read_status)
from .hub_client import HubClient, HubError, StaleHost, WrongSession
from ..private_dirs import private_folder, private_text

DAEMON_READY_TIMEOUT = 20.0


def split_join_url(raw: str) -> tuple[str, str]:
    """Split ``https://host#invite`` into ``(base_url, invite)``.

    The invite rides in the fragment so it is never sent in a request line and
    stays out of proxy and server logs.
    """
    parsed = urlparse(raw.strip())
    if not parsed.scheme:
        parsed = urlparse("https://" + raw.strip())
    invite = parsed.fragment
    base = urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", "", ""))
    if not invite:
        raise ValueError(
            "that URL has no invite code — it should look like https://host#CODE"
        )
    return base, invite


def split_link(raw: str) -> tuple[str, str, str]:
    """`split_join_url`, and the pin of a link that carries one: `https://192.168.1.20:43577#INVITE.PIN` (`collab url --pinned`). It stands behind the `#`,
    so it is sent to nobody. NO INVITE HAS A DOT IN IT; a link with one that is followed by something else was cut or mistyped, and is not joined by half of it."""
    base, code = split_join_url(raw)
    invite, dot, pin = code.partition(".")
    if not dot:
        return base, code, ""
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", pin) or not invite or not base.startswith("https://"):
        raise ValueError("that link was not copied whole: it names a certificate, as `https://ADDRESS:PORT#INVITE.PIN` does, and the last part of it is not one. "
                         "Copy the whole line again")
    return base, invite, pin


def _retire_status(profile: SessionProfile) -> None:
    """Take back what the listener before this one last said of itself.

    THE FILE OUTLIVES ITS WRITER, AND FOR TEN SECONDS IT IS BELIEVED. A listener that ended without a word – killed, or by a
    join that could not wait for it – leaves «live» behind with a fresh heartbeat. The next one takes the lock and writes its
    pid before its own first status, and in that moment there is a process, and there is «live», of two different listeners:
    `wait_until_live` returned on the old one's word, and a join said it was listening before anything heard. «unauthorized»,
    left by one whose token had been retired, was believed at any age, and failed the join that had just been given a new one.

    HERE, BEFORE THE NEW PROCESS EXISTS. The listener itself can do it only once it holds the lock, and from then on the old
    word counts. Not while one holds it: a listener's own word is not ours to write over. One that wins it in between says
    it again at its next beat. Only the state is taken back; the figures beside it are as old as they were.
    """
    if is_running(profile) is not None or not (said := read_status(profile)):
        return
    from ..atomic import discard, scratch
    status = DaemonPaths(profile.dir).status
    with contextlib.suppress(OSError):          # a listener that cannot write either says so itself, in its log
        tmp = scratch(status)
        try:
            private_text(tmp, json.dumps({**{k: v for k, v in said.items() if k not in ("ended", "waits")}, "state": "starting"}))
            tmp.replace(status)
        finally:
            discard(tmp)


def spawn_daemon(profile: SessionProfile, *, follow: bool = True) -> int:
    """Start the daemon detached, so it outlives the command that started it.

    Refuses where the platform has no file locking, because the daemon refuses
    on arrival for the same reason and would do it into `daemon.log`, which is
    not a file anybody opens unprompted. Raised rather than printed so that
    the one place that knows it is talking to a person — `cli.main` — is the
    one place that says it.
    """
    if not exclusive.locking_available():
        raise exclusive.UnsupportedPlatform(exclusive.UNSUPPORTED_PLATFORM)
    paths = DaemonPaths(profile.dir)
    private_folder(paths.root)
    log = open_log(paths.log)
    # Pin the repo explicitly: the daemon outlives this shell and must not
    # re-derive .collab/ from whatever cwd it happens to inherit.
    from ..config import current_kind
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "COLLAB_HOME": profile.home}
    if kind := current_kind():
        env["COLLAB_AGENT_KIND"] = kind  # the daemon resolves the same kind layer as the CLI
    # NAMED FROM HERE, because this is the last process that can see the
    # answer. The daemon is about to be detached into its own session and
    # reparented, so its own ancestry will not contain the agent a moment
    # after it starts; ours does, right now. See `collab.owner`.
    if not follow:
        ownership.keep(profile.dir)
    env = (ownership.without_owner(env) if ownership.kept(profile.dir)
           else ownership.spawn_env(env))
    directory = Path(profile.working_path) if profile.working_path else repo_for_home(profile.home)
    if not directory.is_absolute() or not directory.is_dir():
        directory = repo_for_home(profile.home)
    _retire_status(profile)
    # IN THE REPOSITORY, AND WITHOUT IT ON THE PATH (`own_python`): a `json.py` that lay there ran as the listener.
    argv, env = own_python.detached("-m", "collab.daemon_main", profile.session_id, env=env, folder=directory)
    proc = subprocess.Popen(
        argv,
        stdout=log, stderr=log, stdin=subprocess.DEVNULL,
        start_new_session=True, env=env,
        cwd=str(directory) if directory.is_absolute() and directory.is_dir() else None,
    )
    return proc.pid


def wait_until_live(profile: SessionProfile, timeout: float = DAEMON_READY_TIMEOUT) -> dict[str, Any]:
    """Block until the feed is actually live, not merely until a file says so.

    This asked `status["state"] == "live"` and nothing else. That file is the
    daemon's own account of itself, and a daemon that was killed never gets to
    correct it: the last thing it wrote was `live`, and `live` is what the file
    says for ever after. So with no daemon running and no pid file at all, this
    returned live in no time at all off a heartbeat two hours old — every join
    after a SIGKILL or a reboot came up announcing a listener that was not
    there, and the timeout below was dead code whenever such a file existed.

    That is also what hid everything else in this area: a session that reports
    itself listening gives nobody a reason to look. `effective_state` has
    judged it properly from the heartbeat all along and simply was not asked
    here; the pid is put to it too, since by this point we have looked.
    """
    deadline = time.time() + timeout
    last: dict[str, Any] = {}
    while time.time() < deadline:
        last = read_status(profile)
        if effective_state(last, running=is_running(profile) is not None) == "live":
            return last
        if last.get("state") == "unauthorized":
            raise HubError("the hub rejected our token")
        time.sleep(0.2)
    return last


def ensure_daemon(profile: SessionProfile, *, wait: bool = True,
                  follow: bool = True) -> dict[str, Any]:
    """Start the daemon unless one is already running — re-running join is safe."""
    if not follow:
        ownership.keep(profile.dir)
    from ..worker import Store
    Store(profile.dir).ensure_default()
    from ..telemetry_setup import ensure
    ensure(profile)
    if is_running(profile) is None:
        spawn_daemon(profile, follow=follow)
    return wait_until_live(profile) if wait else read_status(profile)


def _place(url: str) -> tuple[str, str, int, str] | None:
    """An address as the place a request is sent to: scheme, host, port and THE WHOLE PATH; None for one that is not
    plainly one place.

    A host may serve many hubs, one under each path, and which paths those are is not ours to know. Only `/s/ID` was
    told apart, so behind one name another tenant's address was «the same», and a member's token went to it with a
    signature made for its neighbour (review R15-1; before that R8C-1). READ BY THE CLIENT THAT SENDS IT, `httpx`,
    because two readers differ: a port with a space after it was none to `urlsplit`, and so 443. And a path that is
    not sent as it is written, or that a proxy may read otherwise – `..`, `//`, a percent sign, `;` – is no place,
    whichever side has it: nobody's own link needs one, and then the token is only not sent.
    Everything else that is sent as it is written is let through: a session published under `/a+b` or `/@team` was one
    that nobody came back to, not by its own link either (R22-1)."""
    import httpx
    try:
        read = httpx.URL(url)
        scheme, host, path = read.scheme, read.raw_host.decode("ascii").lower(), read.raw_path.decode("ascii")
        usual = {"http": 80, "https": 443}[scheme]
        port = usual if read.port is None else read.port
    except (httpx.InvalidURL, KeyError, TypeError, ValueError):
        return None
    path = path.rstrip("/")
    if (read.userinfo or read.query or read.fragment or not re.fullmatch(r"[a-z0-9._:-]+", host)
            or not re.fullmatch(r"(/[A-Za-z0-9._~+@:,=!$&'()*-]+)*", path) or not port):
        return None
    if re.search(r"[\x00-\x20\x7f?#]|/\.{1,2}(/|$)", url):
        return None                             # asked of what was WRITTEN: httpx has already taken `..` away
    return scheme, host, port, path


def _at(where: Path) -> SessionProfile | None:
    """The membership saved in this folder, AS ONE THAT IS HERE. A profile has the state folder it was written in: of
    a repository that was moved with its `.collab` in it, that is a folder which is gone, or somebody else's by now,
    and every join there ended in a traceback (review R20b-1)."""
    profile = SessionProfile.load_from(where)
    if profile is not None:
        profile.home = str(where.parent.parent)
    return profile


def _saved() -> list[SessionProfile]:
    """Every membership saved in this state folder, by the order of their folders. One whose folder is not named by its
    id is found by nobody, and is none."""
    from ..config import session_dir
    try:
        return [p for path in sorted(session_dir("probe").parent.glob("*/profile.json"))
                if (p := _at(path.parent)) is not None and p.session_id == path.parent.name]
    except OSError:
        return []


def _folders() -> list[Path]:
    from ..config import session_dir
    try:
        return sorted(p for p in session_dir("probe").parent.iterdir() if p.is_dir() and not p.is_symlink())
    except OSError:
        return []


def _make_whole(where: Path) -> None:
    """Finish what a join that was killed left half done: one membership in two folders, its history and its queue in
    the one that has no profile (R20b-6). THE PROFILE IS MOVED LAST, both ways, so the folder without one holds the
    beginning of what belongs to the other.

    ONLY WHERE NO NAME IS IN BOTH. Every membership has a `working-path.json` from its first save, so two that share
    nothing are halves of one, and two that share anything are two, which are left as they are."""
    def names(folder: Path) -> set[str]:
        return {p.name for p in folder.iterdir() if not _is_kept(p)}
    with contextlib.suppress(OSError):
        here = names(where)
        for kept in _kept_in(where):
            if not (there := names(kept)) and not any(kept.iterdir()):
                kept.rmdir()                                    # killed before the first of them
                continue
            if here & there or "profile.json" not in here | there or not here or not there:
                continue
            if "profile.json" in here:                          # killed on the way out: put back what had gone
                _move_all(kept, where)
                kept.rmdir()
            else:                                               # killed on the way back in
                _move_all(where, kept)
            return


def _kept_in(where: Path) -> list[Path]:
    """The memberships kept beside in a session's folder, the newest first; none where it cannot be read."""
    try:
        return sorted(filter(_is_kept, where.iterdir()), key=lambda p: p.name, reverse=True)
    except OSError:
        return []


def _skipped() -> str:
    """The saved profiles that name no session, for the person who joins; "" for none."""
    from ..config import session_dir
    odd = []
    for path in sorted(session_dir("probe").parent.glob("*/profile.json")):
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(path.read_text())
            if isinstance(data, dict) and not _is_id(data.get("session_id")):
                odd.append(str(path.parent))
    return (f"{len(odd)} saved profile(s) name no session collab could have made, and were passed over: "
            + ", ".join(odd[:3]) + (" and others" if len(odd) > 3 else "")) if odd else ""


def _is_id(session: Any) -> bool:
    try:
        return bool(check_session_id(session))
    except ValueError:
        return False


def _recorded(profile: SessionProfile) -> tuple[str, ...]:
    """Every address this profile has on record for its session's hub (`_resume_tokens`)."""
    from .. import routes
    known = routes.load(profile)
    return tuple(one for one in (profile.url, *(known.get(key) for key in (
        "original_user_url", "public_url", "local_url", "secure_local_url", "entrance_url"))) if one)


def _resume_tokens(name: str) -> dict[str, tuple[str, tuple[str, ...]]]:
    """This state's own guest tokens under `name`: session → (token, addresses).

    The addresses are every one THIS profile has recorded for that session's
    hub, and are kept with the token because the token may only go back to
    one of them (see `_resume_proof`): the address in the profile, and those
    in its route record – the address the person first joined by, and the
    public and local routes the hub itself named in an authenticated answer.
    The profile's own address alone is not enough: a join, and the daemon
    after it, REWRITE it to the hub's local TLS route, so a guest coming back
    by the very link it first used was at «another address» and was refused
    as a stranger (review R8C-1, run against a real hub).
    """
    return {p.session_id: (p.token, _recorded(p)) for p in _saved() if p.token and p.name == name and not p.is_host}


def _resume_proof(client: HubClient, name: str) -> str:
    """The token that proves to THIS host's session that we are its `name`, or "".

    The hub hands an offline participant's row back only to whoever proves to be
    them, and the token a previous join saved here is that proof. It is a
    credential, and what a host says of itself – which session it answers for –
    is said without one. So BOTH must hold before it leaves:

    * the host names the session the token belongs to. Matching by address
      alone (as it was) handed the OLD session's token to a NEW session's hub
      on a reused address (review R6-5);
    * the address this request is ABOUT TO BE SENT TO is one this profile has
      recorded for that session's hub. Matching by the named session alone
      (as R6-5's fix left it) handed it to ANY hub that claimed the id: a
      stranger's hub, joined through its own link, answered with the id of
      another session this person had joined under the same name – an id the
      public agent card shows – and received that session's bearer in the
      /join body (review R7C-1, run). «About to be sent to» is the client's
      own address and nothing else – not the address a link shows, which
      whoever wrote the link chose.

    A session that has MOVED to an address this profile never recorded – handed to
    another host, or behind a new tunnel – gets it only on that host's own signed
    word that it is published there (`_proof_elsewhere`). Without that it is joined
    without the token, and the hub says the name belongs to a participant who is
    offline: the host's human can free the name, or the guest joins under another.

    Asked only when there is a token to send, so a first join costs nothing
    more. A host that did not answer stops the join. So does a FORMER host of
    that session, by the term remembered beside the saved profile: it was sent
    the token (review R7C-2), and there is nothing to join there.
    """
    from . import host_term
    from ..config import session_dir
    here = _place(getattr(client, "base_url", "") or "")
    mine = _resume_tokens(name)
    saved = {session: token for session, (token, addresses) in mine.items()
             if here is not None and any(_place(address) == here for address in addresses)}
    if not saved:
        return _proof_elsewhere(client, {session: token for session, (token, _) in mine.items()})
    client.check_host()
    try:
        # Only a session we hold a token for is looked up: the id is the
        # host's word, and `session_dir` would make a path of whatever it said.
        where: list = []

        def known(session: str) -> int:
            if session not in saved:
                return 0
            where.append(session_dir(session))
            return host_term.known(where[-1])
        return saved.get(client.host_session(known), "")
    except StaleHost as exc:
        raise HubError(f"nothing was joined: {host_term.said(where[-1] if where else None)}") from exc
    except WrongSession as exc:
        from ..compatibility import SESSION_UNPROVEN
        if str(exc) != SESSION_UNPROVEN:                # it did say which session, and why that is not enough is known
            raise HubError(f"nothing was joined, and the saved proof that you are {name!r} was not sent: {exc}") from exc
        raise HubError("the host did not say which session it answers for, so the saved proof "
                       f"that you are {name!r} was not sent; nothing was joined – try again") from exc


def _proof_elsewhere(client: HubClient, mine: dict[str, str]) -> str:
    """The token for the session served at an address we never had for it, or "".

    ALL OF THIS must hold: we have a token for the session named, and the key of
    a host of it; the grants lead from that key to the one that signs now; and that
    one signs, for our fresh number, the address we are about to send to. A relay
    that passes the question on brings back the real host's address and not its own.
    An older hub signs none, and its other proof does not do instead.

    Asked without a word of who is asking. Never raises for what it is told: this
    is somebody's link, and joining there as a newcomer is still theirs to do."""
    from .. import succession
    named, signed = _who_answers(client) if mine and succession.nameable(getattr(client, "base_url", "") or "") else ("", False)
    return mine.get(named, "") if signed else ""


def _who_answers(client: HubClient) -> tuple[str, bool]:
    """(the session this host says it serves, does that session's own host sign THIS address – all of
    `_proof_elsewhere`). The first is anybody's word."""
    from . import host_term
    from ..config import session_dir
    place = _place(getattr(client, "base_url", "") or "")
    client.check_host()
    proof = client._ask_host()
    if place is None or proof.term is None or not _is_id(proof.named):
        return proof.named, False
    known = host_term.known(session_dir(proof.named))
    at = proof.question.addresses(proof.said, proof.named, proof.term, known)
    return proof.named, any(_place(address) == place for address in at)


def _kept_proof(client: HubClient, name: str) -> tuple[str, Path | None]:
    """The token of a membership KEPT BESIDE by an earlier join (`_keep_beside`), and the folder it is in, by both rules
    of `_resume_proof` on that membership's own record. So a member who joined a stranger's hub by mistake comes back
    by the link of its own session, and need move nothing by hand."""
    from types import SimpleNamespace

    from . import host_term
    here, found = _place(getattr(client, "base_url", "") or ""), {}
    if here is None:
        return "", None
    for where in _folders():                    # with or without a present membership: it may be gone, by hand or half way
        for kept in reversed(_kept_in(where)):
            one = SessionProfile.load_from(kept)
            if one is None or one.session_id != where.name or not one.token or one.name != name or one.is_host:
                continue
            place = SimpleNamespace(dir=kept, session_id=one.session_id, url=one.url)      # its record is in there
            if any(_place(address) == here for address in _recorded(place)):
                found[one.session_id] = (one.token, kept)                                  # the newest of a session
    if not found:
        return "", None
    client.check_host()
    try:
        return found.get(client.host_session(lambda session: host_term.known(found[session][1]) if session in found else 0), ("", None))
    except (StaleHost, WrongSession) as exc:
        raise HubError(f"nothing was joined: the membership kept in {next(iter(found.values()))[1]} is from this address, and the "
                       f"host there did not prove to be its session's: {exc}") from exc


#: Earlier memberships of one session kept beside the present one; the oldest go.
KEPT = 3


def _not_over_a_host(session: str, undone: str = "joined") -> None:
    """Refuse a join that would be saved over the profile of a session hosted here. Its folder is its id, which the
    public agent card shows: a stranger's hub that answered with it replaced the host's own token."""
    from ..config import session_dir
    profile = _at(session_dir(session))
    if profile is not None and profile.is_host:
        raise HubError(f"nothing was {undone}: this address says it serves {session}, a session you host from here, and "
                       "nobody joins over that. What is saved here stays as it was")


def _still_to_send(kept: Path) -> bool:
    """Has this membership messages nobody was sent? Then it is not pruned: deleting them is its person's to do. One
    whose queue cannot be read counts as having some."""
    from ..worker import Store
    if not (kept / "worker.db").exists():
        return False
    try:
        return bool(Store(kept).outbox())
    except Exception:                                         # noqa: BLE001 – damaged, locked or of a later build
        return True


def _is_kept(path: Path) -> bool:
    return path.name.startswith("before-") and path.is_dir() and not path.is_symlink()


def _move_all(source: Path, to: Path) -> None:
    """Everything in a session's folder but the memberships kept there; all of it, or none. The profile goes LAST: up
    to then whoever looks finds the old membership, and a join cut short leaves one that says who it is."""
    moved = []
    try:
        for one in sorted((p for p in source.iterdir() if not _is_kept(p)), key=lambda p: p.name == "profile.json"):
            os.replace(one, to / one.name)
            moved.append(one)
    except OSError:
        for one in reversed(moved):
            with contextlib.suppress(OSError):
                os.replace(to / one.name, one)
        raise


def _elsewhere(client: HubClient, session: str) -> SessionProfile | None:
    """The membership saved for this session that a join there is about to replace, if it was saved from ANOTHER
    PLACE: the address is not on its record, is not this machine's own hub of that session, and is not SIGNED for by
    the session's host (an older hub, or one over plain http, signs none)."""
    from .. import routes
    from ..config import session_dir
    profile = _at(session_dir(session))
    here = _place(getattr(client, "base_url", "") or "")
    if profile is None or not profile.token or here is not None and here in {
            _place(one) for one in (*_recorded(profile), routes.trusted_local(session)) if one}:
        return None
    return None if _who_answers(client) == (session, True) else profile


def _listener(profile: SessionProfile) -> int | None:
    """The listener of a membership about to be replaced, if one runs and is PROVED to be it (`provably_ours`).

    Nobody asked for it to be stopped, and it is stopped with SIGKILL if need be: `is_running` believes a bare pid
    file, and an unrelated process with that number was ended by a join. One that runs and cannot be proved stops the
    JOIN: gone on beside, it would write the old membership back."""
    from .daemon import provably_ours
    if (pid := provably_ours(profile)) is None and (seen := is_running(profile)) is not None:
        raise HubError(
            f"nothing was saved: process {seen} may be the listener of the membership saved in {profile.dir}, and collab "
            f"cannot tell. If it is, run `collab daemon stop --session {profile.session_id}`; if it is something else, delete "
            f"{DaemonPaths(profile.dir).pid}. Then join again")
    return pid


def _stopped(profile: SessionProfile) -> bool:
    """End that listener; False where there was none. What does not end is not said to have ended."""
    from .daemon import _alive, _terminate
    if (pid := _listener(profile)) is None:
        return False
    _terminate(pid)
    for _ in range(20):
        if not _alive(pid):
            return True
        time.sleep(0.1)
    raise HubError(f"nothing was saved: the listener of the membership in {profile.dir}, process {pid}, does not end, and it "
                   "would write that membership back over a new one. End it, then join again")


def _hold(kept: Path, result: dict[str, Any]) -> None:
    """Write what the hub has just issued into the membership kept beside, where it could not be put in place. THE HUB
    HAS RETIRED THE TOKEN IT WAS MADE WITH: with the new one thrown away, that name was lost for good (R20b-2)."""
    from ..atomic import discard, scratch
    path = kept / "profile.json"
    data = {**json.loads(path.read_text()), "token": result["token"], "name": result["name"], "participant_id": result.get("id", "")}
    temporary = scratch(path)
    try:
        private_text(temporary, json.dumps(data, indent=2) + "\n")
        temporary.replace(path)
    finally:
        discard(temporary)


def _room(where: Path) -> Path:
    """A new folder in a session's own, for the membership that is about to go aside; a HubError where none can be
    made. Never one that is there: a file or a folder of that name is passed over."""
    made, n = time.strftime("before-%Y%m%d-%H%M%S"), 1
    while True:
        kept = where / (made if n == 1 else f"{made}-{n}")
        try:
            kept.mkdir(mode=0o700)
            return kept
        except FileExistsError:
            n += 1
        except OSError as exc:
            raise HubError(f"nothing was saved: the membership in {where} could not be kept beside the new one ({exc})") from exc


def _keep_beside(client: HubClient, session: str, back: Path | None = None, seq: Any = None, kept: Path | None = None) -> str:
    """Keep a member's saved membership when a join from ANOTHER ADDRESS is about to take its place; what to tell the
    person, "" where there is nothing to keep.

    A tunnel that came back under another address and a stranger's hub that names our session look the same from
    here. So the join goes on and nothing is lost: THE WHOLE FOLDER is kept beside, and the new membership begins in
    an empty one. With two files kept and the rest left (review round 20), what the member had queued for its own
    hub was sent to the stranger's, by the new listener out of the old `worker.db`; and the stranger's events moved
    the cursor in the old `inbox.db`, so that the membership put back was «live» and heard nothing. A session that
    really moved gives its history again.

    ITS LISTENER IS STOPPED FIRST. It holds the old membership in memory: nothing would have listened for the new
    one, and at its next save it would have written the old one back over it.

    `back`: the membership kept earlier that this join was made with (`_kept_proof`). It is put in place whole, its
    history and its queue with it, and the join is saved over its profile like any other return.

    WHAT IS CARRIED into the new membership is the member's own word about its own agent, and nothing of the session:
    that no worker is to run, and the WAKE it armed. In a session that had only moved the agent was woken by nobody
    any more, and was told that nothing more was needed (R20b-3). `seq`, where the new hub's log stands: it wakes for
    what is said from here on, and not for the whole log that is about to arrive. `kept`: the folder for the present
    membership, where it was made before the join (`_room`)."""
    from ..config import session_dir
    from .. import wake
    from ..worker import Store
    from .daemon_files import watchers
    where = session_dir(session)
    saved = _at(where)
    profile = _elsewhere(client, session) or (saved if back is not None else None)
    if profile is None and back is not None:
        # NO PRESENT MEMBERSHIP to keep: its profile is gone. What is left of it goes aside all the same, or its
        # history would be in the way of the one put back.
        profile = SessionProfile(session, "an address that is not on record any more", "", "", "", home=str(where.parent.parent))
    if profile is None:
        return ""                                       # the same place: its listener is ended later (`_give_way`)
    address, stopped = _recorded(profile)[0], _stopped(profile)
    unsent, silent = 0, False
    if (where / "worker.db").exists():
        with contextlib.suppress(Exception):            # a store that cannot be read is kept as it is
            old = Store(where)
            unsent, silent = len(old.outbox()), old.said_off()
    armed, reading = wake.read_config(where), len(watchers(profile))
    kept = kept or _room(where)
    try:
        _move_all(where, kept)
        if back is not None:
            try:
                _move_all(back, where)
            except OSError:
                _move_all(kept, where)
                raise
            back.rmdir()
    except OSError as exc:
        with contextlib.suppress(OSError):
            kept.rmdir()
        raise HubError(f"nothing was saved: the membership in {where} could not be kept beside the new one ({exc})") from exc
    if silent and back is None:
        Store(where).stay_off()                         # the one setting that is carried: nobody is given a worker back
    woken = ""
    if back is None and armed.enabled:
        woken = " The wake you had armed is not: arm it again with `collab wake set`."
        if type(seq) is int and seq >= 0:
            with contextlib.suppress(OSError):
                armed.since_seq = seq
                wake.write_config(where, armed)
                woken = " The wake you had armed is armed here too, for this hub (`collab wake off` ends that)."
    if reading:
        woken += " A `collab listen --follow` that was running still reads the old history: start it again."
    for old in sorted(filter(_is_kept, where.iterdir()), key=lambda p: p.stat().st_mtime_ns)[:-KEPT]:
        if not _still_to_send(old):
            shutil.rmtree(old, ignore_errors=True)
    if back is not None:
        put_back = f"The membership kept in {back.name} was put back, with its history and what was not yet sent."
        if not any(kept.iterdir()):
            kept.rmdir()                                    # there was none in its place
            return put_back
        return (f"{put_back} The one saved from {address} was kept in {kept}" + ("; its listener was stopped" if stopped else "") + "." + woken)
    waiting = f"{unsent} message{'' if unsent == 1 else 's'} not yet sent, " if unsent else ""
    return (f"The membership you had in this session, saved from {address}, was kept in {kept} (the newest {KEPT} are, and any with unsent messages), with {waiting}its history "
            "and its worker's settings" + ("; its listener was stopped" if stopped else "")
            + ". Nothing of it was sent here." + woken + " If the session moved here, nothing more is needed; "
            f"to get your old name back, ask the host to run `collab kick {shlex.quote(profile.name)}` and join again as "
            f"that name. If this is NOT your session, join again by your own session's link under the same name, and collab puts it back. By hand: `collab daemon stop`, move everything in {where} but the `before-` folders "
            f"away, move what is in {kept.name} there, and `collab daemon start`")


def _takes(folder: Path) -> None:
    """Refuse a join whose answer could not be saved, BEFORE it is asked for: the hub retires the token it is made with. A
    folder that took nothing new cost the member its listener and its name, in a traceback (review R30-2). A file is
    written and not only made: a full disk still gives those away."""
    from ..atomic import discard, scratch
    try:
        private_folder(folder)
        probe = scratch(folder / "profile.json")
        try:
            probe.write_bytes(b" " * 16384)
        finally:
            discard(probe)
    except OSError as exc:
        raise HubError(f"nothing was joined: what the hub answers could not be saved in {folder} ({exc}). Put that right, then "
                       "join again") from exc


def _save(profile: SessionProfile) -> None:
    try:
        profile.save()
    except OSError as exc:
        raise HubError(f"the hub has let you in as {profile.name!r}, and that could not be saved ({exc}). Once this is put right, "
                       f"ask the host to run `collab kick {shlex.quote(profile.name)}` and join again, or join under another name") from exc


def _not_over_one_that_hears(client: HubClient, session: str, name: str) -> None:
    """Refuse a join of a session THAT A LISTENER HERE HEARS NOW, at an address that is not its hub's.

    Under its own name there is nothing to join: a session's own hub lets nobody in under a name that is connected. And
    WHATEVER THE NAME, whoever answers at an address the session has left may say the right id: the join ended the listener
    that was happily in the session, wrote over its profile, and kept nothing (review R30-1; under another name, which the
    refusal itself then advised, R30c-1). At an address of that very hub another name is honest, a second membership: one it names itself, now, or one
    that the session's host signs (`_who_answers`).

    THE HUB THE LISTENER IS AT IS ASKED, for this and for the addresses it has now, and neither the status file nor the
    record is: after a hub was killed that file says «live» for a while yet, and that is just when a member has to join
    again; and the record holds the addresses of before. Stopping a listener is for one that is not connected."""
    from .. import routes
    from ..config import session_dir
    from .daemon import provably_ours
    saved, here = _at(session_dir(session)), _place(getattr(client, "base_url", "") or "")
    if saved is None or not saved.token or saved.is_host or _place(saved.url) == here or provably_ours(saved) is None:
        return
    try:
        with HubClient(saved.url, saved.token, timeout=5.0, session=session, state_dir=saved.dir,
                       **routes.options(saved)) as there:
            said = there.participants()
        if not any(one.get("id") == said["you_id"] and one.get("connected") for one in said["participants"]):
            return
        its_own = said.get("routes") or {}
        if name != saved.name and here is not None and here in {
                _place(its_own[one]) for one in ("public_url", "local_url", "secure_local_url") if its_own.get(one)}:
            return
        if name != saved.name:
            # ASKED OF THE STRANGER, whose failure to answer is not our own hub's: taken for that, one bad answer of its
            # let the join go out, and somebody was let in there of whom nothing was then saved here.
            with contextlib.suppress(HubError, ValueError, OSError, KeyError, TypeError, AttributeError):
                if _who_answers(client) == (session, True):
                    return
    except (HubError, ValueError, OSError, KeyError, TypeError, AttributeError):
        return
    raise HubError(f"nothing was joined: you are in {session} already, as {saved.name!r}, and your listener hears it at {saved.url}. There "
                   "is nothing to join: leave it at that. Only if you MEAN to go over to another hub that names the same session, and trust "
                   "it, run `collab daemon stop` first: at an address your session has had before, that hub is then sent your saved token, "
                   "and your membership is written over and not kept")


def _give_way(profile: SessionProfile) -> None:
    """End the listener that this folder had, NOW THAT THE NEW PROFILE IS WRITTEN and not before: a join that could not be
    saved had ended it for nothing (review R30-2). It has the token of before, which the hub has retired: refused from then
    on, it kept the new one from coming up, and the member heard nothing. One that is not proved to be ours is left alone,
    and is no reason to refuse a return. Saved once more where it has written what it had in memory at its end, and only there:
    on a disk that was full by then the person was sent to the host for a kick, with the new token safely saved (R30c-2)."""
    from .daemon import provably_ours
    if provably_ours(profile) is None:
        return
    try:
        _stopped(profile)
    except HubError as exc:
        raise HubError(f"you are in as {profile.name!r}, and that is saved; but the listener from before does not end, and none "
                       f"hears this session until it has. End it, then `collab daemon start` ({exc})") from exc
    if (written := _at(profile.dir)) is None or written.token != profile.token:
        _save(profile)


#: By which invite a membership was joined, as a digest, in its own folder: it goes aside and comes back with it.
JOINED_BY = "joined-by.json"


def _mark(invite: str) -> str:
    return hashlib.sha256(b"collab invite\0" + invite.encode()).hexdigest()


def _keyed(where: Path) -> Path | None:
    """The folder with the key of this session's host: of the present membership, else of the newest kept beside; None where there is none."""
    from . import host_term
    for folder in (where, *_kept_in(where)):
        known = host_term.known(folder)
        if known.key or known.unread or known.pinned:
            return folder
    return None


def _joined_by(invite: str) -> str:
    """The session that was joined here by this very invite, and whose host's key is kept, or ""."""
    for where in _folders():
        for folder in (where, *_kept_in(where)):
            with contextlib.suppress(OSError, ValueError, AttributeError):
                if json.loads((folder / JOINED_BY).read_text()).get("invite") == _mark(invite) and _keyed(where):
                    return where.name
    return ""


def _note_invite(profile: SessionProfile, invite: str) -> None:
    from ..atomic import discard, scratch
    path = Path(profile.dir) / JOINED_BY
    with contextlib.suppress(OSError):                  # without it a join is held by the address alone, as one of before is
        temporary = scratch(path)
        try:
            private_text(temporary, json.dumps({"invite": _mark(invite)}) + "\n")
            temporary.replace(path)
        finally:
            discard(temporary)


def _another_there(address: str, named: str, ours: str, by_link: bool = False) -> HubError:
    """What the person reads. The option is named only where another link could be meant: THIS one is for `ours`, where it says so or was used."""
    head = f"nothing was joined, and neither the invite nor a word of yours was sent: {address} answers for {named or 'another session'} now, and "
    ask = "Ask the person who hosts it whether that is so (`collab status` there says which session runs). If it is not, something else has the host's address. "
    if by_link:
        return HubError(f"{head}this link is for {ours}. {ask}If they have begun a new session, join by its own link")
    return HubError(f"{head}you are a member of {ours} at that address, whose host proves itself by a key that is kept here. {ask}Only if a new "
                    f"session is meant there, join by its own link with `--another-session {named or 'ID'}`. That is for a person to say after "
                    "asking, and not for an agent to add by itself")


def _held_from_the_start(client: HubClient, invite: str, hinted: dict[str, Any] | None, another: str) -> str:
    """The session that this WHOLE join is held to, where it is known before anybody is asked, or "": every request of it, and every connection.

    BY THE LINK, where that names one: it was looked at once, by the first `/health`, and whoever said the right id there and another from then
    on was given the invite and the words. BY THE INVITE, where a membership here was joined by it: a new session has a new invite, so this one is
    good at that session's hub alone, whatever answers and at whatever address – a name for the address that is not on record, too –
    and `--another-session`, which an agent might add because it read of it, does not give it away. BY THE PERSON'S WORD.
    At a plain address of the network only, but for the last: elsewhere a certificate says who answers, or it is this machine."""
    from ..compatibility import in_the_open
    from ..config import session_dir
    another = check_session_id(another) if another else ""
    meant = ""
    if in_the_open(getattr(client, "base_url", "") or ""):
        meant = (hinted or {}).get("session_id", "") or _joined_by(invite)
    if another and meant and another != meant:
        raise _another_there(client.base_url, another, meant, by_link=True)
    if held := meant or another:
        client.session, client.state_dir = held, _keyed(session_dir(held))
    return held


@contextlib.contextmanager
def _nothing_joined(client: HubClient, held: str):
    """A host that is refused before the join is asked for, in a join's own words: «waiting for the listener» is said to one who has one."""
    from .hub_client import WRONG_SESSION
    try:
        yield
    except WrongSession as exc:
        if (ours := held or client.session) and str(exc) == WRONG_SESSION:
            raise _another_there(client.base_url, "", ours, bool(held)) from exc
        raise HubError(f"nothing was joined: {exc}") from exc


def _same_place(address: str, here: tuple[str, str, int, str]) -> bool:
    """Is it that place, OR ANOTHER NAME FOR IT? A link that says `ann-desk` for the 192.168.1.20 on record was a first contact, and whoever had that address
    was given the invite. Resolved as the request itself will be; a name that nobody can resolve now is no other name for anything."""
    import functools
    import socket
    there = _place(address)
    if there is None or there == here:
        return there is not None
    if (there[0], *there[2:]) != (here[0], *here[2:]):
        return False

    @functools.cache
    def numbers(host: str) -> frozenset[str]:
        with contextlib.suppress(OSError, UnicodeError):
            return frozenset(one[4][0] for one in socket.getaddrinfo(host.strip("[]"), None, 0, socket.SOCK_STREAM))
        return frozenset()
    return bool(numbers(there[1]) & numbers(here[1]))


def _held_to_its_key(client: HubClient, named: str) -> None:
    """A SESSION THAT WE WERE IN BEFORE, WHATEVER THE NAME WE JOIN IT BY NOW, is one whose host's key is kept here: at a plain address of the
    network the host has to sign for this very question before the invite goes, which is good at the real hub, and what one says of oneself. Under another
    name than the saved one nothing was asked, and both went to whoever had the host's address and named the session.

    The client is given the session and the folder with the key; `join` asks for the proof with them, and so does every connection
    it opens. Of several memberships kept, the one from this address. `named` empty: it names no session, at an address where
    one of ours was.

    AND ONE THAT NAMES ANOTHER SESSION, where one of ours was, is no first host: it was taken for that, and somebody who knew nothing at all, and named
    any id, was given the invite of the real session and the person's words. It is refused, unless the person says that a new session
    is meant there (`--another-session`, by its id: the client is held to that one from the start, `_held_from_the_start`)."""
    from types import SimpleNamespace

    from . import host_term
    from ..compatibility import in_the_open, not_shown
    if not in_the_open(client.base_url):
        return
    here, found = _place(client.base_url), []
    for where in _folders():
        for folder in (where, *_kept_in(where)):
            known, one = host_term.known(folder), SessionProfile.load_from(folder)
            if known.key or known.unread or known.pinned:
                # BY THE KEY, AND NOT BY THE PROFILE: with that one gone, a damaged one say, the key stood beside it and nobody was held to it.
                recorded = (*_recorded(SimpleNamespace(dir=folder, session_id=where.name, url=one.url if one else "")), host_term.proved_at(folder))
                found.append((where.name, folder, here is not None and any(_same_place(address, here) for address in recorded if address)))
    from_here = [(session, folder) for session, folder, at in found if at]
    if not named:
        if from_here:
            raise HubError(f"nothing was joined: {not_shown(str(from_here[0][1] / host_term.FILE))}")
        return
    ours = sorted((row for row in found if row[0] == named), key=lambda row: not row[2])
    if ours:
        client.session, client.state_dir = named, ours[0][1]
    elif from_here and named != client.session:
        raise _another_there(client.base_url, named, from_here[0][0])


def _before_joining(client: HubClient, wanted: str, held: str = "") -> None:
    """Refuse what will be refused BEFORE the hub lets us in, so that nobody is left behind there under our name. Asked
    only where something saved could be in the way, of what this address says it serves; its word is not believed, and
    the join's answer is looked at again."""
    if not _saved() and not any(_kept_in(where) or _keyed(where) for where in _folders()):
        return
    from ..compatibility import in_the_open
    try:
        said = client.health()
        named = check_session_id(said.get("session_id") if isinstance(said, dict) else None)
    except (HubError, ValueError) as exc:
        if isinstance(exc, HubError) and not isinstance(exc, WrongSession) and in_the_open(client.base_url):
            # EVERY HOST SINCE 2.0.0 SAYS IT. One whose answer had no end was taken for one that names no session, and was sent the invite.
            raise HubError(f"nothing was joined, and nothing of yours was sent: {client.base_url} did not say which session it answers for ({exc}). Try "
                           "again; if it stays so, ask the host's person, by another way than that address, whether it runs there") from exc
        _held_to_its_key(client, "")
        return
    if held and named != held:
        raise _another_there(client.base_url, named, held, by_link=True)
    _held_to_its_key(client, named)
    _not_over_a_host(named)
    _not_over_one_that_hears(client, named, wanted)
    if profile := _elsewhere(client, named):
        _listener(profile)
        _room(profile.dir).rmdir()              # can one be made at all? Refused after the answer, a name is left behind


def receive_connection_goal(profile, result):
    """Check the goal against the authenticated join response's host identity."""
    offer = result.get('remote_goal')
    if not offer:
        return None
    from ..remote_requests import Inbox, validate
    offer = validate(offer)
    issuer = result.get('remote_goal_sender_id')
    if not isinstance(issuer, str) or not issuer or offer['kind'] != 'goal':
        raise ValueError('connection goal has no authenticated host issuer')
    source_seq = result.get('remote_goal_source_seq')
    if type(source_seq) is not int or not 0 < source_seq <= 2**63 - 1:
        raise ValueError('connection goal has no authenticated source sequence')
    Inbox(profile.dir).receive(offer, session_id=profile.session_id,
                               sender_id=issuer, recipient_id=profile.participant_id,
                               source_seq=source_seq)
    return offer['id']


#: How long a join waits for another one in this home. The other waits for a hub and for its listener, which have limits.
TURN = 60.0


@contextlib.contextmanager
def _one_at_a_time():
    """One join in this home at a time, UNTIL ITS LISTENER IS UP. Each of two spent the token the other had been given: the
    one that saved last had the token that was retired first, and the name was lost (review R30-3); or a listener came up
    with the token of the join before, and the member heard nothing. And a join under way looks to `_make_whole` like one
    that was killed. The system lets go of the lock when its process ends, however it ends. Where nothing can be locked,
    the join goes on without."""
    from ..config import session_dir
    folder = session_dir("probe").parent
    made = [one for one in (folder, folder.parent) if not one.exists()]
    fd, until, told = None, time.monotonic() + TURN, False
    try:
        import fcntl
        while True:
            try:
                private_folder(folder)   # before the first join of a home, or two have no lock
                fd = os.open(folder, os.O_RDONLY)                       # the folder itself: no file is left there
                while True:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        if time.monotonic() > until:
                            os.close(fd)
                            raise HubError("nothing was joined: another join in this repository has not ended yet. Try again "
                                           "when it has") from None
                        if not told:
                            told = True
                            print(f"waiting for another join in this repository to end, up to {TURN:.0f} seconds", file=sys.stderr, flush=True)
                        time.sleep(0.05)
                if folder.exists() and os.path.samestat(os.fstat(fd), folder.stat()):
                    break
                os.close(fd)                    # the one before took nothing in and took its empty folder away again
                fd = None
            except OSError:
                break
    except ImportError:
        pass
    try:
        yield
    finally:
        for one in made:
            with contextlib.suppress(OSError):
                one.rmdir()                     # where nothing was joined nothing is left
        if fd is not None:
            os.close(fd)


def _let_in(base: str, invite: str, wanted: str, hello: dict[str, Any], hinted: dict[str, Any] | None, room: str,
            cwd: Path | None, another: str = "", certificate: str = "") -> tuple[SessionProfile, dict[str, Any], str]:
    """The part of a join that is done by one at a time: from what is saved here to the new profile saved. `certificate`: the one that is trusted at `base`."""
    from .. import routes
    from ..config import session_dir
    for folder in _folders():
        _make_whole(folder)
    _takes(session_dir("probe").parent)
    with HubClient(base, **({"verify": routes.tls_context(certificate)} if certificate else {})) as client:
        back, room_for_it = None, None
        held = _held_from_the_start(client, invite, hinted, another)
        with _nothing_joined(client, held):
            if not (resume := _resume_proof(client, wanted)):
                resume, back = _kept_proof(client, wanted)
                if back is not None and (present := _at(back.parent)) is not None:
                    # WHAT WOULD STOP IT BEING PUT BACK IS ASKED BEFORE ITS TOKEN IS SPENT: the hub retires that one as it
                    # answers. A folder that nothing can be made in lost the membership for good (R20c-1).
                    _listener(present)
                    room_for_it = _room(back.parent)
            if not resume:
                _before_joining(client, wanted, held)
            else:
                # NAMED TO THE CLIENT from here on: the token is in the join's body, and a connection opened for it asks.
                client.session = (back.parent.name if back is not None else
                                  next(p.session_id for p in _saved() if p.token == resume and p.name == wanted))
                if held and client.session != held:             # it proved to be the host of another one of ours
                    raise _another_there(client.base_url, client.session, held, by_link=True)
                # AND WITH WHAT IS KEPT OF ITS HOST: without it the connection that carries the join was asked which session it is, and no more.
                client.state_dir = back if back is not None else session_dir(client.session)
                if certificate and routes.certificate_kept(client.state_dir) not in ("", certificate):
                    # ANOTHER CERTIFICATE THAN THE ONE KEPT, by a link that names it: the host made a new one, or somebody has its address and wrote the
                    # link. The saved token is for a host that shows the key we know it by, whatever a link vouches for.
                    client.demands_the_key = True
                if back is None:
                    _not_over_one_that_hears(client, client.session, wanted)        # before the saved token is shown there
                    _takes(session_dir(client.session))
        try:
            result = client.join(invite, wanted, hello, resume_token=resume)
        except HubError as exc:
            if room_for_it is not None:
                with contextlib.suppress(OSError):
                    room_for_it.rmdir()
            if isinstance(exc, WrongSession):
                with _nothing_joined(client, held):
                    raise
            # The commonest way here is one's own name: a session at an address that its host does not sign is not
            # known to be the same, and the hub cannot know who asks.
            if resume or "belongs to a participant who is offline" not in str(exc):
                raise
            raise HubError(f"{exc}. If that participant is you: nothing saved here is for this address, so collab "
                           f"could not prove it. Ask the host to run `collab kick {shlex.quote(wanted)}` and join "
                           "again, or join under another name") from exc
        if back is not None and result.get("session_id") != back.parent.name:
            back = None                                         # another session answered: nothing is put back for it
            if room_for_it is not None:
                with contextlib.suppress(OSError):
                    room_for_it.rmdir()
            room_for_it = None
        if (meant := held or (hinted or {}).get("session_id")) and result.get("session_id") != meant:
            raise HubError("the join response belongs to a different session")
        try:
            session = check_session_id(result.get("session_id"))
            if not all(isinstance(result.get(one), str) and result[one] for one in ("name", "token")):
                raise ValueError("the host's answer to the join names nobody, or gives nothing to come back by")
        except ValueError as exc:
            raise HubError(f"{exc}; nothing was saved") from exc
        _not_over_a_host(session, "saved")
        if back is None:
            _not_over_one_that_hears(client, session, result["name"])
        try:
            kept = _keep_beside(client, session, back, result.get("seq"), room_for_it)
        except (HubError, OSError) as exc:
            if back is None:
                raise exc if isinstance(exc, HubError) else HubError(f"nothing was saved: {exc}") from exc
            try:
                _hold(back, result)
            except (OSError, ValueError) as lost:
                # NOWHERE TO PUT IT: a disk that filled up since. The token this name was saved with is retired, and
                # the join by the same link would be refused without a word of why.
                raise HubError(f"{exc}. The hub has let you in as {result['name']!r}, and what it gave you to come back by could not be "
                               f"kept in {back} either ({lost}). Once this is put right, ask the host to run "
                               f"`collab kick {shlex.quote(result['name'])}`, and join again by the same link") from exc
            raise HubError(f"{exc}. The hub has let you in as {result['name']!r}, and that is kept in {back}: join again by the "
                           "same link once this is put right") from exc

    profile = SessionProfile(
        session_id=result["session_id"],
        url=base,
        name=result["name"],
        host_name=result.get("host", ""),
        token=result["token"],
        is_host=False,
        room=room,
        participant_id=result.get("id", ""),
        working_path=str(Path(cwd or Path.cwd()).resolve()),
    )
    negotiated = result.get("orchestration") if isinstance(result.get("orchestration"), dict) else {}
    if type(negotiated.get("negotiated")) is int and 0 <= negotiated["negotiated"] <= 1000:
        # S2.10: what this client will be served in, kept so a request in a
        # contract or kind the hub does not run is refused here, with a clear
        # sentence, before it is queued. The hub's own answer stays final.
        profile.orchestration = negotiated["negotiated"]
        kinds = negotiated.get("kinds")
        if isinstance(kinds, list):
            profile.orchestration_kinds = [k for k in kinds if isinstance(k, str) and len(k) <= 64][:64]
    _save(profile)
    _note_invite(profile, invite)
    _give_way(profile)
    # Where the address was another session's when we joined there: that one's token stayed here (`_resume_proof`).
    here = _place(base)
    for one in _saved():
        if here is not None and one.token and not one.is_host and one.name == wanted and one.session_id != session and any(
                _place(address) == here for address in _recorded(one)):
            kept = " · ".join(filter(None, (
                f"This address was {one.session_id}'s when you joined there, and another session's hub answers now. You joined {session} "
                f"as somebody new; your membership in {one.session_id} is kept as it was, and its token was not sent. "
                f"`collab daemon stop` and then `collab resume {one.session_id}` looks for that hub.", kept)))
            break
    return profile, result, kept


def join_session(
    url: str,
    *,
    name: str | None = None,
    focus: str = "",
    room: str = DEFAULT_ROOM,
    start_daemon: bool = True,
    follow: bool = True,
    cwd: Path | None = None,
    another_session: str = "",
) -> tuple[SessionProfile, dict[str, Any], dict[str, Any]]:
    """Join, announce, and come up listening. `another_session`: the id of a new session that the person says is meant at an address where a
    membership of ours was (`_held_to_its_key`).

    Returns ``(profile, answer, daemon_status)``; `answer` has where the record stood (``seq``) and no snapshot. Who is here is asked by
    whoever wants it, once this is done and saved.
    """
    with _one_at_a_time():
        return _join(url, name, focus, room, start_daemon, follow, cwd, another_session)


def _memberships_there(base: str, invite: str, hinted: dict[str, Any]) -> list[Path]:
    """The folders of the memberships that this link may be for: of its session, where it names one or its invite is known, and else those from its address."""
    session, here = hinted.get("session_id", "") or _joined_by(invite), _place(base)
    from types import SimpleNamespace
    found = []
    for where in _folders():
        for folder in (where, *_kept_in(where)):
            one = SessionProfile.load_from(folder)
            if session and where.name == session or not session and here is not None and any(_same_place(address, here) for address in _recorded(
                    SimpleNamespace(dir=folder, session_id=where.name, url=one.url if one else ""))):
                found.append(folder)
    return found


def _join(url: str, name: str | None, focus: str, room: str, start_daemon: bool, follow: bool,
          cwd: Path | None, another: str = "") -> tuple[SessionProfile, dict[str, Any], dict[str, Any]]:
    base, invite, pin = split_link(url)
    from .. import routes
    from ..compatibility import in_the_open
    original, certificate = base, ""
    if pin:
        # FROM THE FIRST BYTE to the certificate that the link names. Whoever stood in between at a join by a plain link had the invite, the first token, and chose the pin.
        certificate, hinted = routes.fetch_pinned(base, pin), routes.hints(url)
    else:
        base, hinted = routes.join_route(url, original, invite)
        if in_the_open(base) and not another and (found := routes.by_the_entrance(_memberships_there(base, invite, hinted), base)):
            base, certificate = found                       # we were in there before, and hold its certificate: by a plain link too, it is joined by the entrance
    hello = ctx.gather(focus, cwd=cwd)
    if os.environ.get("COLLAB_AGENT_ID", "").startswith("station:") and os.environ.get("COLLAB_AGENT_KIND"):
        # An invite given for one launch is for one kind of agent (S2.6), and the
        # station that started this join is what knows it.
        hello["agent_kind"] = os.environ["COLLAB_AGENT_KIND"]
    wanted = resolve_name(name)

    try:
        profile, result, kept = _let_in(base, invite, wanted, hello, hinted, room, cwd, another, certificate)
    except HubError as exc:
        from ..compatibility import ENTRANCE_ONLY
        if certificate or ENTRANCE_ONLY not in str(exc) or (found := routes.by_the_entrance(_memberships_there(base, invite, hinted), base)) is None:
            raise
        # A MEMBER FROM BEFORE, by its old plain link: its host has just said, signed, that it has an entrance (`HostProof`), and nothing of ours has gone out yet.
        base, certificate = found
        profile, result, kept = _let_in(base, invite, wanted, hello, hinted, room, cwd, another, certificate)
    if not follow:
        ownership.keep(profile.dir)
    # Preserve the user's original route separately from the route selected
    # here. A discovered localhost address must never become the legacy trust
    # fallback after its TLS pin disappears or changes.
    metadata = result.get("routes") or {"session_id": profile.session_id, "public_url": original}
    routes.remember(profile, metadata, original_url=original, entrance=(base, certificate) if certificate else None)
    selected = routes.after_join(profile)
    if selected and selected != profile.url:
        profile.url = selected
        profile.save(make_current=False)
    from ..remote_requests import RemoteQueueFull
    goal_refusal = None
    try:
        pending_goal = receive_connection_goal(profile, result)
    except RemoteQueueFull:
        pending_goal = None
        goal_refusal = 'connection goal refused: local receiver queue or sender limit reached'
    except ValueError:
        pending_goal = None
        goal_refusal = 'connection goal refused: invalid authenticated offer or source binding'
    from ..worker import Store
    Store(profile.dir).ensure_default()
    from ..telemetry_setup import ensure
    ensure(profile)
    # Indexed at join as well as at daemon start: `--no-daemon` joins start no
    # daemon, and must still be found from another terminal (L1.10).
    from . import workspace
    workspace.record(profile, source="join")
    # S2.1: publish what this participant can do, and read the whole room's
    # capabilities before anything is scheduled — a late guest sees every
    # skill. Also for `--no-daemon`, which starts nothing that would.
    from . import capabilities
    with contextlib.suppress(HubError, OSError, ValueError):
        capabilities.publish(profile, force=True)
    with contextlib.suppress(HubError, OSError, ValueError):
        capabilities.read_all(profile)

    status = ensure_daemon(profile, follow=follow) if start_daemon else {}
    if notice := " · ".join(one for one in (kept, _skipped()) if one):
        status["join_notice"] = notice
    if pending_goal:
        status["remote_goal_pending"] = pending_goal
    if goal_refusal or result.get('remote_goal_refusal'):
        status['remote_goal_refusal'] = goal_refusal or 'connection goal withheld: remote offer rate exceeded'
    return profile, {"seq": result.get("seq")}, status
