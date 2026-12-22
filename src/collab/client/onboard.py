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
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse

from .. import owner as ownership
from ..config import SessionProfile, resolve_name, repo_for_home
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


def _who_answers(client: HubClient) -> tuple[str, bool]:
    """(the session this host says it serves, does that session's own host sign THIS address – all of
    `_proof_elsewhere`). The first is anybody's word."""
    from . import host_term
    from ..config import session_dir
    place = _place(getattr(client, "base_url", "") or "")
    client.check_host()
    proof = client._ask_host()
    if place is None or proof.term is None or not _SESSION.fullmatch(proof.named):
        return proof.named, False
    known = host_term.known(session_dir(proof.named))
    at = proof.question.addresses(proof.said, proof.named, proof.term, known)
    return proof.named, any(_place(address) == place for address in at)


#: What a session's id may be made of. It is a folder's name here, and in a join it is the host's word: `../..` would
#: have put the profile anywhere this user can write.
_SESSION = re.compile(r"[A-Za-z0-9_-]{1,80}")


def _keep_what_is_saved(client: HubClient, session: str = "") -> None:
    """Refuse a join whose answer would be saved over another place's membership.

    A profile's folder is its session's id, and that id is on the public agent card. A stranger's hub that accepted
    a join and answered with it had its own token written over the member's – or over the HOST's, whose folder holds
    the session itself. REFUSED, and not saved beside it: every command, the listener and the inbox find a session by
    that folder's name, so a second one of the same id would be two sessions taken for each other.

    Asked BEFORE the join (`session` ""), of what the host says it serves, so that at a session which has only moved
    nobody is left behind under our name; and again of what it then answered, which may be something else.

    A place is the session's own if it is on record, is this machine's hub by the private registry, or is signed for
    by the session's host. One that moved and cannot sign (an older hub, plain http) needs a person's hand, once."""
    from .. import routes
    from ..config import session_dir
    asked, signed, here = not session, None, _place(getattr(client, "base_url", "") or "")
    if asked:
        saved = [p for path in session_dir("probe").parent.glob("*/profile.json") if (p := SessionProfile.load_from(path.parent))]
        if not saved or here is not None and any(_place(one) == here for p in saved for one in _recorded(p)):
            return                      # nothing to lose, or a place we know: what it answers is looked at all the same
        session, signed = _who_answers(client)
    if not _SESSION.fullmatch(session):
        if asked:
            return
        raise HubError("the host named its session in a way that is no session's id; nothing was saved")
    profile = SessionProfile.load_from(session_dir(session))
    if profile is None or not profile.token:
        return
    if not profile.is_host and here is not None and (any(_place(one) == here for one in _recorded(profile))
                                                     or _place(routes.trusted_local(session)) == here):
        return
    if not profile.is_host and (_who_answers(client) == (session, True) if signed is None else signed):
        return
    whose = "you host from here" if profile.is_host else "you have joined before, at another address"
    raise HubError(f"{'nothing was joined' if asked else 'nothing was saved'}: this address says it serves {session}, a "
                   f"session {whose}, and does not prove that it is the same one. What is saved here stays as it was"
                   + ("" if profile.is_host else f". If the session did move here, move {profile.dir / 'profile.json'} "
                                                 "away and join again"))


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
        if not (resume := _resume_proof(client, wanted)):
            _keep_what_is_saved(client)
        result = client.join(invite, wanted, hello, resume_token=resume)
        named = result.get("session_id")
        _keep_what_is_saved(client, named if isinstance(named, str) and named else "-/-")     # no id at all
    if hinted and result.get("session_id") != hinted["session_id"]:
        raise HubError("the join response belongs to a different session")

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
    from .hub_client import HubError
    with contextlib.suppress(HubError, OSError, ValueError):
        capabilities.publish(profile, force=True)
    with contextlib.suppress(HubError, OSError, ValueError):
        capabilities.read_all(profile)

    status = ensure_daemon(profile, follow=follow) if start_daemon else {}
    if pending_goal:
        status["remote_goal_pending"] = pending_goal
    if goal_refusal or result.get('remote_goal_refusal'):
        status['remote_goal_refusal'] = goal_refusal or 'connection goal withheld: remote offer rate exceeded'
    return profile, result.get("snapshot", {}), status
