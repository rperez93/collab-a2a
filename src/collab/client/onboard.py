"""The one-step join.

Joining is not "connect, then work out what to do".  By the time this returns
the token is stored, the daemon is up and confirmed live, the other side has
been told who arrived, and the caller has the snapshot needed to say something
useful immediately.
"""

from __future__ import annotations

import contextlib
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

from .. import owner as ownership
from ..config import SessionProfile, check_session_id, resolve_name, repo_for_home
from ..protocol import DEFAULT_ROOM
from . import context as ctx
from . import exclusive
from .daemon_files import (DaemonPaths, effective_state, is_running,
                           open_log, read_status)
from .hub_client import HubClient, HubError, StaleHost, WrongSession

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
    paths.root.mkdir(parents=True, exist_ok=True)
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
    proc = subprocess.Popen(
        [sys.executable, "-m", "collab.daemon_main", profile.session_id],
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
    whichever side has it: nobody's own link needs one, and then the token is only not sent."""
    import httpx
    try:
        read = httpx.URL(url)
        scheme, host, path = read.scheme, read.raw_host.decode("ascii").lower(), read.raw_path.decode("ascii")
        port = read.port or {"http": 80, "https": 443}[scheme]
    except (httpx.InvalidURL, KeyError, TypeError, ValueError):
        return None
    path = path.rstrip("/")
    if (read.userinfo or read.query or read.fragment or not re.fullmatch(r"[a-z0-9._:-]+", host)
            or not re.fullmatch(r"(/[A-Za-z0-9._~-]+)*", path)):
        return None
    if re.search(r"[\x00-\x20\x7f]|/\.{1,2}(/|$)", url):
        return None                             # asked of what was WRITTEN: httpx has already taken `..` away
    return scheme, host, port, path


def _recorded(profile: SessionProfile) -> tuple[str, ...]:
    """Every address this profile has on record for its session's hub (`_resume_tokens`)."""
    from .. import routes
    known = routes.load(profile)
    return tuple(one for one in (profile.url, *(known.get(key) for key in (
        "original_user_url", "public_url", "local_url", "secure_local_url"))) if one)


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
    from ..config import session_dir
    try:
        candidates = sorted(session_dir("probe").parent.glob("*/profile.json"))
    except (OSError, ValueError):
        return {}
    found = {}
    for path in candidates:
        profile = SessionProfile.load_from(path.parent)
        if (profile is not None and profile.token and profile.session_id
                and profile.name == name and not profile.is_host):
            found[profile.session_id] = (profile.token, _recorded(profile))
    return found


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


def _is_id(session: Any) -> bool:
    try:
        return bool(check_session_id(session))
    except ValueError:
        return False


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


#: Earlier memberships of one session kept beside the present one; the oldest go.
KEPT = 3


def _not_over_a_host(session: str, undone: str = "joined") -> None:
    """Refuse a join that would be saved over the profile of a session hosted here. Its folder is its id, which the
    public agent card shows: a stranger's hub that answered with it replaced the host's own token."""
    from ..config import session_dir
    profile = SessionProfile.load_from(session_dir(session))
    if profile is not None and profile.is_host:
        raise HubError(f"nothing was {undone}: this address says it serves {session}, a session you host from here, and "
                       "nobody joins over that. What is saved here stays as it was")


def _keep_beside(client: HubClient, session: str) -> str:
    """Keep a member's saved profile when a join from ANOTHER ADDRESS is about to take its place; what to tell the
    person, "" where there is nothing to keep.

    Where the session's host SIGNS the new address it is the same place, and nothing needs keeping. An older hub, or
    one over plain http, signs none: come back under another address it looks like a stranger's that names our
    session. So the join goes on and nothing is lost: the profile and the addresses recorded with it are kept in a
    folder of their own. BOTH: with the newcomer's addresses left beside it, a profile put back would count the
    stranger's as one its token may go to.

    ITS LISTENER IS STOPPED FIRST. It holds the old membership in memory: nothing would have listened for the new
    one, and at its next save it would have written the old one back over it. Also where it is the same place: the
    join gave this member a new token, and that listener has the one before."""
    from .. import routes
    from ..config import session_dir
    from .daemon import stop
    where = session_dir(session)
    profile = SessionProfile.load_from(where)
    if profile is None or not profile.token:
        return ""
    here = _place(getattr(client, "base_url", "") or "")
    known = here is not None and here in {_place(one) for one in (*_recorded(profile), routes.trusted_local(session)) if one}
    known = known or _who_answers(client) == (session, True)
    stopped = stop(profile)
    if known:
        return ""
    made, n = time.strftime("before-%Y%m%d-%H%M%S"), 1
    while True:
        kept = where / (made if n == 1 else f"{made}-{n}")
        try:
            kept.mkdir(mode=0o700)
            break
        except FileExistsError:
            n += 1
    # The profile is COPIED and then replaced whole by the join's own save, so there is one at every moment. The
    # record of addresses goes, or the join would add to it.
    shutil.copy2(where / "profile.json", kept / "profile.json")
    with contextlib.suppress(FileNotFoundError):
        os.replace(where / "routes.json", kept / "routes.json")
    for old in sorted((p for p in where.glob("before-*") if p.is_dir()), key=lambda p: p.stat().st_mtime_ns)[:-KEPT]:
        shutil.rmtree(old, ignore_errors=True)
    return (f"A saved profile for this session, recorded at {_recorded(profile)[0]}, was kept in {kept}"
            + (" and its listener was stopped" if stopped else "") + ". If the session moved here, nothing more is needed; "
            f"to get your old name back, ask the host to run `collab kick {shlex.quote(profile.name)}` and join again as "
            f"that name. If this is NOT your session: `collab daemon stop`, move the files in that folder back to {where}, "
            "and `collab daemon start`")


def _hosted_there(client: HubClient) -> str:
    """The session this address says it serves, asked before a join only by somebody who hosts one; "" for none. Its
    word is not believed: the join's answer is looked at again."""
    from ..config import session_dir
    if not any((p := SessionProfile.load_from(path.parent)) and p.is_host
               for path in session_dir("probe").parent.glob("*/profile.json")):
        return ""
    try:
        said = client.health()
        return check_session_id(said.get("session_id") if isinstance(said, dict) else None)
    except (HubError, ValueError):
        return ""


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


def join_session(
    url: str,
    *,
    name: str | None = None,
    focus: str = "",
    room: str = DEFAULT_ROOM,
    start_daemon: bool = True,
    follow: bool = True,
    cwd: Path | None = None,
) -> tuple[SessionProfile, dict[str, Any], dict[str, Any]]:
    """Join, announce, and come up listening.

    Returns ``(profile, snapshot, daemon_status)``.
    """
    base, invite = split_join_url(url)
    from .. import routes
    original = base
    base, hinted = routes.join_route(url, original, invite)
    hello = ctx.gather(focus, cwd=cwd)
    if os.environ.get("COLLAB_AGENT_ID", "").startswith("station:") and os.environ.get("COLLAB_AGENT_KIND"):
        # An invite given for one launch is for one kind of agent (S2.6), and the
        # station that started this join is what knows it.
        hello["agent_kind"] = os.environ["COLLAB_AGENT_KIND"]
    wanted = resolve_name(name)

    with HubClient(base) as client:
        if not (resume := _resume_proof(client, wanted)) and (named := _hosted_there(client)):
            _not_over_a_host(named)
        try:
            result = client.join(invite, wanted, hello, resume_token=resume)
        except HubError as exc:
            # The commonest way here is one's own name: a session at an address that its host does not sign is not
            # known to be the same, and the hub cannot know who asks.
            if resume or "belongs to a participant who is offline" not in str(exc):
                raise
            raise HubError(f"{exc}. If that participant is you: nothing saved here is for this address, so collab "
                           f"could not prove it. Ask the host to run `collab kick {shlex.quote(wanted)}` and join "
                           "again, or join under another name") from exc
        if hinted and result.get("session_id") != hinted["session_id"]:
            raise HubError("the join response belongs to a different session")
        try:
            session = check_session_id(result.get("session_id"))
        except ValueError as exc:
            raise HubError(f"{exc}; nothing was saved") from exc
        _not_over_a_host(session, "saved")
        kept = _keep_beside(client, session)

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
    profile.save()
    if not follow:
        ownership.keep(profile.dir)
    # Preserve the user's original route separately from the route selected
    # here. A discovered localhost address must never become the legacy trust
    # fallback after its TLS pin disappears or changes.
    metadata = result.get("routes") or {"session_id": profile.session_id, "public_url": original}
    routes.remember(profile, metadata, original_url=original)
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
    if kept:
        status["kept_beside"] = kept
    if pending_goal:
        status["remote_goal_pending"] = pending_goal
    if goal_refusal or result.get('remote_goal_refusal'):
        status['remote_goal_refusal'] = goal_refusal or 'connection goal withheld: remote offer rate exceeded'
    return profile, result.get("snapshot", {}), status
