"""HTTP client for a collab hub.

New named messages go over standard A2A ``SendMessage``. Replies and queued
sends already bound to a participant ID use a separate guarded extension:
an older hub must refuse instead of resolving a recycled display name.
Everything multi-party (join, roster, rooms, tasks) uses the extension.
"""

from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from ..protocol import CLIENT_KINDS, EXT_PREFIX, MAX_FILE_BYTES, Envelope, RPC_PATH, new_id, surroundings_refusal

# httpx IS IMPORTED WHERE IT IS CALLED, not here. cli.py imports this module
# for every command so that `except HubError` can be written, and httpx at the
# top of it — with its own CLI's rich and click behind it — was 80 ms of a
# 180 ms `import collab.cli`, paid by `recv`, `send` and `status`, which never
# construct a client. A second `import httpx` inside a method is a dictionary
# lookup once the first has run.

#: The 1.0 dispatcher assumes 0.3 unless told otherwise, so this header is
#: required on every JSON-RPC call, not optional.
A2A_HEADERS = {"A2A-Version": "1.0"}

DEFAULT_TIMEOUT = 15.0

_MIB = 1024 * 1024
#: WHAT AN ANSWER MAY WEIGH, each set against the largest honest one. Measured with every field of 50 members at its limit in characters of
#: four bytes: the roster 0.58 MB with an empty board and 1.6 MB with 1,000 open tasks; the snapshot 0.64 MB more, for its 20 messages. A join's
#: answer has no board in it and is a few KB; what it has is the token, so its bound is far away.
ROSTER_MOST, SNAPSHOT_MOST, JOIN_MOST = 2 * _MIB, 4 * _MIB, 4 * _MIB
#: Any other: a write's own answer, a room list, a batch. And those that a person asks for whole – the board with every description, a
#: project, what was said on a task, the files, the record – of which nobody has set how much there may be: 32 MiB is a thousand tasks with
#: 8,000 characters of four bytes each.
ANSWER_MOST, WHOLE_MOST = 8 * _MIB, 32 * _MIB
#: Seconds for the whole of one answer. Nothing coming ends it after `DEFAULT_TIMEOUT`.
ANSWER_WITHIN = 60.0
#: Seconds for a whole file, there or back: 10 MiB at 6 KiB a second.
FILE_WITHIN = 1800.0
#: Rows asked for at a time of a list that has no limit. 500 with 8,000 characters of four bytes each are 16 MiB, half of `WHOLE_MOST`.
PAGE = 500


class HubError(RuntimeError):
    pass


class HostAway(HubError):
    """The question that comes before every token was not answered: this session's host could not be reached or trusted
    (`unreached`), and the request that waited for it did not leave."""


class TooLarge(HubError):
    """An answer went past the bound of its reader and was not read to its end."""


class NoSuchMember(HubError):
    """The hub answered with its roster, and nobody in it has that name. Every other failure of `resolve_recipient` leaves
    open whether somebody has: a hub out of reach was asked and said nothing."""


class OpRefused(HubError):
    """The hub answered an operation and refused it, with a stable `code`.

    A DIFFERENT THING FROM a plain `HubError`, and the difference is the whole
    retry rule. A refusal is an answer: the operation was not recorded, and
    sending the same bytes again gets the same refusal. A `HubError` from
    `submit_op` is the absence of an answer — the request may or may not have
    been committed — and the only safe next step is to send the SAME operation,
    same `op_id`, again: the hub returns the recorded outcome if it landed.
    """

    def __init__(self, status: int, code: str, detail: str = "") -> None:
        super().__init__(f"operation refused ({status}) {code}" + (f": {detail}" if detail else ""))
        self.status = status
        self.code = code
        self.detail = detail


class AnswerTooLarge(HubError):
    """The hub's answer passed the reader's bound. A FACT ABOUT THE RECORD,
    not the network: read again, it is as large again (F7)."""


class MalformedAnswer(HubError):
    """The hub answered, and the answer is not what the route returns: the
    same read gives the same answer (F7)."""


class InvalidCursor(HubError):
    """The hub would not page from this cursor (400 `invalid_cursor`)."""


class OpDeferred(HubError):
    """The hub said «not now» (429). NOT a refusal: nothing was recorded, and
    the same operation — same op_id — is to be sent again after `retry_after`
    seconds. A subclass of `HubError` rather than `OpRefused` on purpose, so a
    caller that treats every `HubError` as «no answer, resend the same op» is
    already right about it."""

    def __init__(self, retry_after: int, detail: str = "") -> None:
        super().__init__(f"the hub deferred the operation; send it again in {retry_after} s"
                         + (f" ({detail})" if detail else ""))
        self.retry_after = retry_after


#: The largest answer `submit_op` reads. The outcome is a handful of fields; a
#: refusal is a code and a sentence. Sixty-four KiB is a hundred times either,
#: and a hub — or something pretending to be one — that sends more is refused
#: rather than buffered.
MAX_OP_RESPONSE = 64 * 1024

#: The whole exchange, enforced between chunks even while none arrive: a peer
#: that answers one byte at a time cannot hold a dispatching daemon open.
OP_DEADLINE = 15.0

#: How long a client trusts what the host said about its session. The approval
#: of a strong request holds ONE client from its first read until a person has
#: decided, which is minutes; a proof made at the start says nothing about who
#: holds the port at the end (review R6-7). One exchange's deadline: a command
#: that asks and sends pays the question once, and the four a minute a long-held
#: client can add are far below the hub's 60.
VERIFIED_SECONDS = 15.0
#: Seconds that a request waits in all for a host that is asked too often from here, before it is refused. A BURST OF COMMANDS MET THE COUNT, and a script that does not read
#: exit codes lost what the refused ones carried. Ten for whatever has something else to do meanwhile; a command that a person or an agent waits for has `AS_LONG_AS_IT_TAKES`.
PATIENCE = 10.0
#: A host counts by the minute, so nobody is told to wait for longer. Of 70 messages in 35 s to a 2.5.0 host, which answers sixty a minute, the first that is refused is told
#: some 30 s: ten were too few there.
AS_LONG_AS_IT_TAKES = 62.0


#: Said when the saved address answers for another session (review L8). Never
#: names that session: its id is not this person's to learn.
WRONG_SESSION = ("the saved address now answers for another session – waiting for "
                 "the listener to find the hub. Where none runs, `collab resume` with this session's id finds it")


class NotSent(HubError):
    """No connection to this session's hub was made, so nothing of the request left this machine. Every other `HubError` of
    a request leaves open whether the hub has it."""


class WrongSession(HubError):
    """The host at the saved address answers for ANOTHER session (L8).

    A session's hub restarts on a new port; until the listener rewrites
    `profile.url`, commands read the old one – and if another session's hub
    has taken that port, it passes `/compatibility` (which names no session)
    and would be handed this session's bearer. Measured by the daemon lane:
    an outbox op sent so came back 401 «invalid or revoked token» and was
    SETTLED refused, «not run», though the right hub never saw it.

    So this is «no answer», not a refusal: a `HubError`, which every outbox
    sender already treats as «keep it queued, send the same op again» – and
    it is raised before any request carrying `Authorization` is made."""

    def __init__(self, said: str = WRONG_SESSION) -> None:
        super().__init__(said)


class SessionUnproven(WrongSession):
    """The host did not say which session it answers for (review R6-6).

    Handled exactly as `WrongSession`, of which it is one: nothing carrying the
    bearer was sent, so a queued operation keeps waiting and no attempt is
    counted. Its own sentence, because «another session» is not known."""

    def __init__(self, said: str = "") -> None:
        from ..compatibility import SESSION_UNPROVEN
        super().__init__(said or SESSION_UNPROVEN)


class StaleHost(WrongSession):
    """This session's id, under a lower term than the one remembered (H6.1): a
    host the session has moved away from. Handled as `WrongSession` is – no
    bearer goes to it, and a queued operation waits for the current host."""

    def __init__(self, state_dir: Path | str | None = None) -> None:
        from . import host_term
        super().__init__(host_term.said(state_dir))


class NotAuthority(HubError):
    """503 `not_authority`: the right hub, which does not hold the session now
    (H6.1). An answer, and it says the write was not recorded: the operation
    waits for whichever host holds the session next. `retry_after` is set only
    while a handoff is under way."""

    def __init__(self, authority: Any) -> None:
        frozen = authority == "frozen"
        super().__init__("the session is being handed to another host, and nothing is accepted until "
                         "that ends" if frozen else
                         "the host at this address no longer holds the session – waiting for the "
                         "listener to find the one that does")
        self.retry_after = 5.0 if frozen else None


def _refuse_without_authority(status: int, answer: Any) -> None:
    """Raise `NotAuthority` for that one 503; the hub's own words are not quoted."""
    if status == 503 and isinstance(answer, dict) and answer.get("error") == "not_authority":
        raise NotAuthority(answer.get("authority"))


def _loaded(data: Any) -> Any:
    import json
    try:
        return json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        return None


def _part(limit: int, after: str) -> dict[str, Any]:
    return {**({"limit": limit} if limit > 0 else {}), **({"after": after} if after else {})}


def _with_status(error: HubError, response: Any) -> HubError:
    """The refusal's status beside its sentence, for a caller that must tell a
    404 from a 503 (`host_session`). A 200 whose page could not be read keeps
    0: it answered nothing."""
    error.status = response.status_code if response.status_code >= 300 else 0
    error.retry_after = response.headers.get("retry-after", "") if error.status == 429 else ""
    return error


#: A read the hub refuses only for now (429 with `Retry-After`: answers to this
#: member are still under way, `server/paced.py`) is asked again so many times,
#: and only where the wait it names is this short, in seconds. The hub says 2.
#: Without it four pages read side by side were a failure for a person to repeat
#: (review R10P-4). A longer wait, or none named, is a limit on how often one may
#: ask, and nobody is kept waiting for that.
#: And only while the whole of it, from the first question, is within `ASKING`
#: seconds: a hub that took 4 s to say «in 5 s» each time held a command for 22
#: (review R10Q-5).
ASKED_AGAIN, SHORT_WAIT, ASKING = 2, 5, 8.0


def _ask_again_in(method: str, response: Any, tried: int) -> int:
    """Seconds until a refused READ is worth asking again; 0 for «this is the answer».
    Never a write: whether to send one twice is its caller's to say."""
    named = response.headers.get("retry-after", "")
    if method != "GET" or response.status_code != 429 or tried >= ASKED_AGAIN:
        return 0
    return int(named) if re.fullmatch(r"[0-9]", named) and int(named) <= SHORT_WAIT else 0


#: The most a room list may weigh. A hub serves names; a session with ten
#: thousand rooms of forty characters is under half of this.
ROOMS_MAX_BYTES = 1024 * 1024


def _passed_by(base: str) -> str:
    """What to add where an address of this machine did not answer and the environment names a proxy that was not used: in a
    sandbox with a network of its own the proxy may be the only way there, and 2.4.3 took it (review R29b-2). The
    variable's name and not its value, which may hold a password."""
    from urllib.request import getproxies

    from ..peers import is_loopback
    named = getproxies() if is_loopback(base) else {}
    scheme = base.partition(":")[0].lower()
    which = next((f"{one.upper()}_PROXY" for one in (scheme, "all") if named.get(one)), "")
    return (f". collab goes to an address of this machine directly: it did not use the proxy that {which} names in the environment"
            if which else "")


class HubClient:
    #: Class-level, for a client built with `__new__` that sets only what its
    #: case needs: no expected session, nothing proved, nothing remembered.
    session = ""
    state_dir: Path | str | None = None
    _verified_url: str | None = None
    _verified_at = 0.0
    _term_offered: int | None = None
    #: The term, with its key, that the host proved when it was last asked; None for one that proved none. NOT the one on
    #: file, which another process may have moved on meanwhile.
    served_by: Any = None
    vouched = False
    #: What asks on each connection as it is opened (`asks_first`); None where nothing can.
    _asks = None

    def __init__(self, base_url: str, token: str | None = None,
                 *, timeout: float = DEFAULT_TIMEOUT, verify=True, session: str = "",
                 state_dir: Path | str | None = None) -> None:
        """`session` is the session this client expects to be talking to – the
        profile's `session_id`. Given, no bearer is sent until the host has
        said, without credentials, that it answers for that session (L8).
        Left empty – discovery and the route probe, which send no token, and
        join, which has none for this session yet – the client asks nothing.
        JOIN MAY SEND ONE IN ITS BODY: `resume_token`, the proof that a
        returning guest is who it was. The caller chooses it by what
        `host_session` answers (onboard._resume_proof), never by address.

        `state_dir` is the profile's directory, where the highest term the
        session was served under is remembered (`host_term`). Without it the
        host's session is still asked, and a former host is not recognised."""
        self.base_url = base_url.rstrip("/")
        #: By one certificate that the caller holds, the pinned entrance's, and not by the public ones.
        self.vouched = verify is not True
        self.token = token
        self.session = str(session or "")
        self._verified_url = None
        self._verified_at = 0.0
        self.state_dir = state_dir
        #: The term the host named, until it has accepted our token.
        self._term_offered = None
        import httpx

        from ..routes import shared_trust
        from ..peers import is_loopback
        from . import bounded_answer
        from .asks_first import install
        # AN ADDRESS OF THIS MACHINE IS GONE TO DIRECTLY, whatever proxy the environment
        # names: one elsewhere cannot reach it, and one here was handed the token, on
        # connections of its own that nobody could ask whose hub they lead to.
        self._client = httpx.Client(timeout=timeout, follow_redirects=True,
                                    verify=shared_trust(verify), trust_env=not is_loopback(self.base_url))
        bounded_answer.install(self._client)
        self._asks = install(self._client, lambda: self.base_url, lambda: self.session, self._known, lambda: self.token or "")
        self.be_patient(PATIENCE if timeout > PATIENCE else 0.0)        # who wants an answer soon wants a refusal soon too

    def be_patient(self, seconds: float, told: Callable[[float], None] = lambda seconds: None) -> None:
        """Wait so long in all, and no longer, for a host that is asked too often from here to prove itself, before a request is refused; `told` hears of each wait."""
        if self._asks is not None:
            self._asks.patience, self._asks.told = seconds, told

    #: Has the host to show the key that is kept of it, at an https address too (`onboard._let_in`)?
    demands_the_key = False

    def _known(self) -> Any:
        from . import host_term
        found = host_term.known(self.state_dir)
        found.demanded = self.demands_the_key
        return found

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> HubClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- plumbing -------------------------------------------------------------

    def _headers(self, extra: dict[str, str] | None = None, *, authenticated: bool = True) -> dict[str, str]:
        """BEFORE THE ADDRESS OF THE REQUEST IS PUT TOGETHER, by every caller: this may change where the client goes."""
        from ..compatibility import request_headers
        if authenticated and self.token:
            from ..routes import STILL_CHOOSING, still_choosing
            if still_choosing(self.state_dir, self.base_url):
                raise SessionUnproven(STILL_CHOOSING)
            knew = self._knows_the_entrance()
            if knew:
                self._go_in()
            try:
                self.check_host()
            except WrongSession:
                if knew or not self._knows_the_entrance() or not self._go_in(told=True):     # not twice; but it may have just been told of it (`HostProof`)
                    raise
                self.check_host()
        return request_headers(self.token if authenticated else None, extra)

    def _knows_the_entrance(self) -> bool:
        from ..compatibility import in_the_open
        from ..routes import holds_a_pin
        return bool(self.state_dir) and in_the_open(self.base_url) and holds_a_pin(self.state_dir)

    def _go_in(self, told: bool = False) -> bool:
        """From a plain address of the network to the pinned entrance of the host, where that is known and answers. The refusal said that the listener looks for it: a command typed
        after an update, with no listener yet, was refused for want of one."""
        from ..routes import go_in
        if (found := go_in(Path(self.state_dir), told)) is None:
            return False
        import httpx
        from . import bounded_answer
        from .asks_first import install
        waits, told = (self._asks.patience, self._asks.told) if self._asks is not None else (0.0, lambda seconds: None)
        timeout = self._client.timeout
        self._client.close()
        self.base_url, self._verified_url, self.vouched = found[0].rstrip("/"), None, True
        self._client = httpx.Client(timeout=timeout, follow_redirects=True, verify=found[1], trust_env=True)
        bounded_answer.install(self._client)
        self._asks = install(self._client, lambda: self.base_url, lambda: self.session, self._known, lambda: self.token or "")
        self.be_patient(waits, told)
        return True

    def _waited(self) -> float:
        """How long this client has waited in all for a host that is asked too often. NONE OF A REQUEST'S OWN TIME: it begins as a connection is opened, so with the
        clock already running, and one that had waited fifteen seconds for its turn was ended for being late."""
        return self._asks.waited if self._asks is not None else 0.0

    def check_host(self, *, force: bool = False) -> None:
        import time
        if not force and self._verified_url == self.base_url and (
                not self.session or time.monotonic() - self._verified_at < VERIFIED_SECONDS):
            return
        from ..compatibility import MINIMUM_VERSION, incompatibility, other_major, own_hub
        from .asks_first import ask_apart, ended_without_a_word

        def compatibility() -> Any:
            return self._bounded_request('GET', f'{EXT_PREFIX}/compatibility',
                maximum=64 * 1024, label='compatibility', authenticated=False)
        try:
            for again in (True, False):
                try:
                    peer = compatibility()
                    break
                except HubError as exc:
                    if self._asks is None or not self.session or not ended_without_a_word(exc.__cause__):
                        raise
                    # ENDED AFTER ITS ANSWER WITHOUT A WORD, and twice: a connection that was
                    # asked is of no use there (`asks_first.prove`). The first request finds
                    # it out, and it carries no token.
                    if not again:
                        ask_apart(self._client, self._asks)
                        peer = compatibility()
        except WrongSession as exc:
            from ..compatibility import NOT_WHOLE
            if str(exc) == NOT_WHOLE:
                from .light_http import says_older
                raise SessionUnproven(NOT_WHOLE + says_older(self.base_url)) from exc
            raise
        except HubError as exc:
            from . import unreached
            if why := unreached.said(self.base_url, exc.__cause__, self.state_dir):
                raise HostAway(why + _passed_by(self.base_url)) from exc
            raise HubError(f'cannot establish host compatibility; a stable Collab {MINIMUM_VERSION} or newer is '
                           'required on both sides — upgrade/restart the host or check its address. No invite or bearer was '
                           'submitted' + _passed_by(self.base_url)) from exc
        if reason := incompatibility(peer, role='host', vouched=self.vouched):
            if other_major(peer):
                reason = own_hub(self.state_dir) or reason
            raise HubError(reason + '; no invite or bearer was submitted')
        if self.session:
            self._check_session()
        self._verified_url, self._verified_at = self.base_url, time.monotonic()

    def recheck_session(self) -> None:
        """After a refusal: is the host that gave it still this session's?

        A REFUSAL IS ONLY AN ANSWER FROM THE RIGHT HUB (review R6-7, R7C-4).
        The port can change hands after the check. The hub of another session
        refuses a token it never issued; any other program answers for itself –
        every FastAPI app says 404 `{"detail": "Not Found"}` – and settled as
        the final word, each operation of an outbox round was lost as «refused»
        though its own hub never saw it. So EVERY verdict a caller acts on for
        good is questioned, whatever its status, and not a 401 alone.
        Raises `WrongSession` – queued, not settled – when the host is not, or
        does not say; returns when it is, and then the refusal is real. The
        old proof is dropped first and only a new one replaces it.

        THE WHOLE CHECK AGAIN, `/compatibility` with it: a program that says 404
        to everything says it to that and to the session's two routes as well."""
        if not self.session:
            return
        self._verified_url = None
        refused = SessionUnproven("the host refused this request and then did not say which session "
                                  "it answers for")
        try:
            self.check_host()
        except WrongSession as exc:
            from ..compatibility import ASKED_TOO_OFTEN
            if str(exc).startswith(ASKED_TOO_OFTEN):         # and not «nothing was sent»: this request was
                refused = SessionUnproven("the host refused this request, and is asked too often just now to prove that it is this session's")
            raise (refused if isinstance(exc, SessionUnproven) else exc) from None
        except HubError:                    # not a Collab hub at all, or no answer
            raise refused from None

    def _check_session(self) -> None:
        """Does the host answer for `self.session`? Asked WITHOUT credentials,
        once per client object (cached with the compatibility check), and with
        the same three bounds as every read here (bytes, 15 s for the whole
        answer, 5 s between bytes).

        The cases are `host_session`'s. A mismatch is never inferred from a
        missing answer, and since R6-6 neither is a match: no answer, or none
        that names a session, raises `SessionUnproven`.
        """
        if self._asks is not None and (term := self._asks.shown(self.base_url)):
            self._term_offered = self.served_by = term
            return
        proof = self._ask_host(self._known())
        if proof.fault:
            raise (WrongSession() if proof.fault == "wrong" else
                   StaleHost(self.state_dir) if proof.fault == "stale" else SessionUnproven(proof.why))
        self._term_offered = self.served_by = proof.proved

    def _accepted(self) -> None:
        """An authenticated answer came back good: the term it proved is remembered now."""
        if self._term_offered is not None:
            from . import host_term
            host_term.remember(self.state_dir, self._term_offered, self.base_url)
            self._term_offered = None

    def host_session(self, known: Callable[[str], int] | None = None) -> str:
        """The session this host says it answers for; `""` from one that says
        it names none, to which no caller sends a token. Raises
        `SessionUnproven` when it did not answer.

        `/identity` first (hubs since M5.5). Where that is a 404 (an older
        hub), a 429 (its bound on how often, `server/identity_limit.py`) or no answer,
        `/health`: unauthenticated on every hub and carrying `session_id`
        since 1.x – what `cmd_resume` reads for the same question.

        `known(session)` gives the term remembered for the session it named, for
        a caller about to send that session's credential and no `session` of
        its own to be checked against: a former host raises `StaleHost`."""
        proof = self._ask_host()
        if not proof.named and proof.silent:
            raise SessionUnproven()
        if proof.named and known is not None:
            kept = known(proof.named)
            proof.session = proof.named
            proof.keep(kept)
            if proof.fault:
                raise StaleHost() if proof.fault == "stale" else SessionUnproven(proof.why)
        return proof.named

    def _ask_host(self, known: int = 0) -> Any:
        from ..compatibility import SESSION_ROUTES, HostProof
        # One clock for all of it, once it is asked again; the first time each read has its own, as every read here.
        until, deadline, proof = time.monotonic() + 15, None, None
        for tried in range(3):
            proof = HostProof(self.session, known, self.token or "" if self.session else "", proof, self.base_url)
            for path, maximum in SESSION_ROUTES:
                named = ""
                try:
                    # ASKED AGAIN HERE AND NOT THERE (`tried`): there each 429 would be waited for, also where the next route settles it.
                    status, answer = 200, self._bounded_request(
                        "GET", f"{EXT_PREFIX}{proof.asked(path)}", maximum=maximum,
                        label="session check", authenticated=False, deadline=deadline, tried=ASKED_AGAIN)
                except WrongSession:                # said as the connection was opened
                    raise
                except HubError as exc:
                    status, answer, named = getattr(exc, "status", 0), None, getattr(exc, "retry_after", "")
                if proof.take(status, answer, named):
                    break
            if not (wait := proof.ask_again_in(tried, until - time.monotonic())):
                break
            time.sleep(wait)
            deadline = until
        return proof

    def _failed(self, exc: Exception, said: str) -> HubError:
        """An httpx failure as what it is here: on a connection that did not say it is this session's hub's nothing was
        sent, and an operation waits for the next try (`WrongSession`)."""
        from .asks_first import Former, NotShown, NotSaid, WrongHub
        if isinstance(exc.__cause__, Former):
            return StaleHost(self.state_dir)
        if isinstance(exc.__cause__, NotShown):
            return SessionUnproven(str(exc.__cause__))
        if isinstance(exc.__cause__, NotSaid):
            return SessionUnproven(f"the hub at {self.base_url} did not say which session it is ({exc.__cause__}), and nothing was sent "
                                   "to it. If it is only away for a moment, try again")
        return WrongSession() if isinstance(exc.__cause__, WrongHub) else HubError(f"{said}: {exc}")

    def _request(self, method: str, path: str, *, maximum: int = ANSWER_MOST, **kw: Any) -> Any:
        """NO CALLER IS WITHOUT A BOUND: `maximum` bytes, `ANSWER_WITHIN` seconds for the whole, the client's timeout for a silence."""
        import httpx

        from . import bounded_answer

        headers, tried, began = kw.pop("headers", None), 0, time.monotonic()
        while True:
            try:
                sent = self._headers(headers)
                r = bounded_answer.request(self._client, method, f"{self.base_url}{path}", headers=sent,
                                           maximum=maximum, within=ANSWER_WITHIN, waited=self._waited, **kw)
            except httpx.HTTPError as exc:
                raise self._failed(exc, f"cannot reach the hub at {self.base_url}") from exc
            except bounded_answer.Over as exc:
                # AS A CONNECTION THAT WAS LOST BEHIND THE REQUEST: what a write asked for may have been done (`kept.may_have_arrived`).
                raise TooLarge(f"the hub's answer to {method} {path} {exc}, and was not read"
                               + ("" if method == "GET" else "; what was asked may have been done")) from httpx.ReadError(str(exc))
            wait = _ask_again_in(method, r, tried)
            if not wait or time.monotonic() - began + wait > ASKING:
                break
            tried += 1
            time.sleep(wait)
        if r.status_code == 401:
            self.recheck_session()
            # The hub says *why* — a stale invite and a revoked token are very
            # different problems, and guessing sends people the wrong way.
            said = _loaded(r.content)
            detail = str(said.get("detail") or "")[:2000] if isinstance(said, dict) else ""
            raise _with_status(HubError(detail or "the hub rejected this token — you may have been removed from the session"), r)
        if r.status_code >= 300:
            _refuse_without_authority(r.status_code, said := _loaded(r.content))
            detail = said.get("detail") if isinstance(said, dict) else ""
            if not detail or isinstance(detail, str):
                detail = (detail or r.text)[:2000]          # a page of whatever stands between may be megabytes
            if r.status_code == 426:
                from ..compatibility import refused_by_version
                raise _with_status(HubError(refused_by_version(str(detail))), r)
            raise _with_status(HubError(f"{method} {path} failed ({r.status_code}): {detail}"), r)
        try:
            answer = r.json()
        except (ValueError, RecursionError) as exc:
            # A 200 THAT IS NO ANSWER: a sign-in page of whatever stands between. A join that had been made ended in a traceback here, without
            # a word on how to listen.
            raise MalformedAnswer(f"the hub's answer to {method} {path} could not be read: it is not JSON") from exc
        self._accepted()
        return answer

    # --- session --------------------------------------------------------------

    def join(self, invite: str, name: str, hello: dict[str, Any],
             resume_token: str = "") -> dict[str, Any]:
        from ..compatibility import advertisement
        self.check_host(force=True)
        return self._request(
            "POST", f"{EXT_PREFIX}/join", maximum=JOIN_MOST,
            json={"invite": invite, "name": name, "hello": hello, **advertisement(),
                  **({"resume_token": resume_token} if resume_token else {})},
        )

    def health(self) -> dict[str, Any]:
        """BOUNDED as every read of somebody not yet known: `collab join` asks this first where something is saved, and `collab resume` too. Read whole, an
        answer without an end had them at 1,364 MiB and still reading; now 256 KiB, 15 s for all of it, 5 s between bytes."""
        from ..compatibility import SESSION_ROUTES
        path, maximum = SESSION_ROUTES[-1]
        return self._bounded_get(f"{EXT_PREFIX}{path}", params={}, maximum=maximum, label="health")

    def snapshot(self) -> dict[str, Any]:
        return self._request("GET", f"{EXT_PREFIX}/snapshot", maximum=SNAPSHOT_MOST)

    def bounded_snapshot(self, maximum: int = SNAPSHOT_MOST) -> dict[str, Any]:
        """The snapshot, read with the three bounds (`maximum` bytes, 15 s for
        the whole page, 5 s between bytes): for a command a person waits on,
        where a hub dribbling bytes must not hold it for ever."""
        return self._bounded_get(f"{EXT_PREFIX}/snapshot", params={}, maximum=maximum,
                                 label="snapshot")

    def participants(self) -> dict[str, Any]:
        return self._request("GET", f"{EXT_PREFIX}/participants", maximum=ROSTER_MOST)

    def resolve_recipient(self, name: str) -> str:
        """Freeze a queue target before names can change during delivery.

        A missing/offline roster is not permission to enqueue a private name.
        Reuse the bounded reader: this response also comes from an untrusted
        hub, so neither one enormous roster nor a trickle can consume forever.
        """
        try:
            data = self._bounded_request("GET", f"{EXT_PREFIX}/participants",
                                         maximum=ROSTER_MOST, label="recipient lookup")
        except TooLarge as exc:
            raise TooLarge(
                f"nothing was sent: the hub's list of who is here was over {ROSTER_MOST // _MIB} MiB and was not read. The titles of all open tasks and "
                "projects come with it, so the board has most likely grown too large. Cancel or complete open tasks that nobody needs any "
                "more (`collab task list --open` shows them), or write to the room, which needs no such list"
            ) from exc
        rows = data.get("participants") if isinstance(data, dict) else None
        if not isinstance(rows, list) or len(rows) > 4096:
            raise HubError("cannot establish the intended recipient identity; nothing queued")
        found = [row.get("id") for row in rows if isinstance(row, dict) and row.get("name") == name]
        if not found:
            raise NoSuchMember(f"nobody here is called {name}: `collab who` names those who are; nothing was sent or queued")
        if (len(found) != 1 or not isinstance(found[0], str) or not found[0]
                or len(found[0]) > 128 or "\0" in found[0]):
            raise HubError("cannot establish the intended recipient identity; nothing queued")
        return found[0]

    def history(self, room: str | None = None, limit: int = 50) -> list[Envelope]:
        """The newest `limit`, oldest first. A hub ends a page by its size too and names in `before` where it got to.
        Five hundred of the largest are 56 MB, more than is read of one answer."""
        found: list[Envelope] = []
        before, until = 0, time.monotonic() + ANSWER_WITHIN * 2
        while True:
            data = self._request("GET", f"{EXT_PREFIX}/history", maximum=WHOLE_MOST, params={
                "limit": limit - len(found), **({"room": room} if room else {}), **({"before": before} if before else {})})
            found[:0] = [Envelope.from_dict(e) for e in data["events"]]
            further = data.get("before")
            if type(further) is not int or further < 1 or (before and further >= before) or len(found) >= limit:
                return found
            if time.monotonic() > until:
                raise TooLarge(f"the history did not end within {ANSWER_WITHIN * 2:.0f} seconds; ask for fewer than {limit}")
            before = further

    def _smaller(self, rows: int, until: float, ask: Callable[[int], Any]) -> Any:
        """The page that `ask` gets with so many rows, or with half as many, down to one, while it is too large to be read. Our own hub ends
        one by size (`store.PAGE_BYTES`). THE TWO NUMBERS ARE IN TWO PROGRAMS: where they did not fit, the same page came each time, for ever.
        WITHIN ONE TIME FOR ALL OF THEM, and for a small page alone: a hub that floods is asked eight times, and has sent eight times the bound."""
        rows = min(rows, self._rows or rows)
        while True:
            try:
                return ask(rows)
            except TooLarge:
                if rows <= 1 or time.monotonic() > until:
                    raise
                rows //= 2
                self._rows = rows                               # the page behind it is as large, and would be read twice again

    def replay_page(self, after: int = 0, *, through: int | None = None,
                    limit: int = 200) -> dict[str, Any]:
        """Read one viewer-filtered page without guessing from global seqs."""
        params = {"after": after, "limit": limit}
        if through is not None:
            params["through"] = through
        # Eight MiB fits 200 complete 8,000-character messages even when
        # every character occupies four bytes. NOT WHAT TRAVELS BESIDE THEM:
        # 200 learnings at their limit are 14, and `recv --repair` failed on
        # them each time it was run.
        return self._smaller(limit, time.monotonic() + 15, lambda rows: self._bounded_get(
            f"{EXT_PREFIX}/replay", params={**params, "limit": rows}, maximum=8 * 1024 * 1024, label="replay"))

    def intakes(self) -> list[dict[str, Any]]:
        """Unclaimed requests this participant could claim: ids, revisions,
        requesters — never their words."""
        answer = self._bounded_get(f"{EXT_PREFIX}/intakes", params={},
                                   maximum=64 * 1024, label="intakes")
        rows = answer.get("intakes") if isinstance(answer, dict) else None
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    def ops_feed(self, after: int = 0, *, limit: int = 100) -> dict[str, Any]:
        """One page of the scoped operation feed (S2.10).

        `{"operations": [{"event", "outcome"}], "cursor", "committed_seq"}`.
        The hub caps a page at 1 MiB of events; two MiB here leaves room for
        the outcomes and the JSON around them, and a hub that sends more is
        refused rather than buffered. A cursor the hub will not take is
        `InvalidCursor`, so the caller can read from the start instead.
        """
        try:
            page = self._bounded_get(f"{EXT_PREFIX}/ops/feed",
                                     params={"after": int(after), "limit": int(limit)},
                                     maximum=2 * 1024 * 1024, label="operation feed")
        except HubError as exc:
            if "(400)" in str(exc) and "invalid_cursor" in str(exc):
                raise InvalidCursor(str(exc)) from exc
            raise
        if (not isinstance(page, dict) or not isinstance(page.get("operations"), list)
                or type(page.get("cursor")) is not int):
            raise HubError("the hub's operation feed page is malformed")
        return page

    def _bounded_get(self, path: str, *, params: dict[str, Any],
                     maximum: int, label: str) -> Any:
        return self._bounded_request("GET", path, params=params, maximum=maximum, label=label)

    def _bounded_request(self, method: str, path: str, *, params: dict[str, Any] | None = None,
                         body: dict[str, Any] | None = None, maximum: int, label: str,
                         authenticated: bool = True, deadline: float = 0.0, tried: int = 0) -> Any:
        # Inspect bytes as they arrive. A buffered request has already spent
        # the memory before it can reject a flooding or malformed peer.
        import httpx

        from . import bounded_answer

        # One deadline for the read AND for asking it again.
        deadline, wait, waited = deadline or time.monotonic() + 15, 0, self._waited()
        try:
            headers = self._headers({"Accept-Encoding": "identity"}, authenticated=authenticated)
            # WHAT WAS WAITED IN THERE, for a host that is asked too often, is none of this answer's time.
            deadline, waited = deadline + self._waited() - waited, self._waited()
            with bounded_answer.clocked(deadline - time.monotonic(), self._waited) as clock, self._client.stream(
                method, f"{self.base_url}{path}", params=params, json=body,
                headers=headers, timeout=5.0,
                follow_redirects=False,
            ) as response:
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise HubError(f"hub sent compressed {label} despite identity encoding")
                deadline += self._waited() - waited
                data = bytearray()
                # No chunk_size: waiting to fill a large chunk lets a peer
                # dribble bytes forever without returning to the clock check.
                for chunk in response.iter_raw():
                    if time.monotonic() > deadline:
                        raise HubError(f"{label} page exceeded its 15-second deadline")
                    clock.body += len(chunk)
                    if len(data) + len(chunk) > maximum:
                        raise TooLarge(f"{label} page exceeded the {maximum // 1024} KiB response limit")
                    data.extend(chunk)
                import json
                try:
                    parsed = json.loads(data)
                except (ValueError, UnicodeError, RecursionError) as exc:
                    raise _with_status(HubError(f"hub returned an invalid {label} page "
                                                f"({response.status_code})"), response) from exc
                if response.status_code == 401 and authenticated:
                    self.recheck_session()
                wait = _ask_again_in(method, response, tried)
                if time.monotonic() + wait >= deadline:
                    wait = 0
                if response.status_code >= 300 and not wait:
                    _refuse_without_authority(response.status_code, parsed)
                    detail = str(parsed.get('detail', 'request refused'))[:1000] if isinstance(parsed, dict) else 'request refused'
                    raise _with_status(HubError(f"{label} failed ({response.status_code}): {detail}"),
                                       response)
                if not wait:
                    if authenticated:
                        self._accepted()
                    return parsed
        except httpx.HTTPError as exc:
            raise self._failed(exc, f"cannot read {label} from the hub") from exc
        except bounded_answer.Over as exc:
            raise HubError(f"cannot read {label} from the hub: its answer {exc}") from httpx.ReadError(str(exc))
        time.sleep(wait)                    # with the connection given back
        return self._bounded_request(method, path, params=params, body=body, maximum=maximum, label=label,
                                     authenticated=authenticated, deadline=deadline, tried=tried + 1)

    def submit_message(self, body: dict[str, Any], leaving: Callable[[], bool] | None = None) -> dict[str, Any] | None:
        """One kept message (`client/kept.py`), under its delivery key, with `submit_op`'s bounds and its rule of what is an
        answer. Returns the hub's `{"seq", "ts"}`. `NotSent` where nothing left: whoever is told later that it «may or may
        not» have arrived goes and looks, and there was nothing to look for. `leaving` is asked when the host has been looked at,
        the moment before the message goes: a False from it, and nothing is sent and None returned."""
        import httpx
        try:
            self.check_host()
        except WrongSession:
            raise
        except HubError as exc:
            raise NotSent(str(exc)) from exc
        if leaving is not None and not leaving():
            return None
        try:
            answer = self._submit(f"/messages{'/by-id' if body.get('to_id') else ''}", body)
        except HubError as exc:
            if isinstance(exc.__cause__, (httpx.ConnectError, httpx.ConnectTimeout)):
                raise NotSent(str(exc)) from exc
            raise
        if type(answer.get("seq")) is not int:
            raise HubError("the hub's answer to a message has no number")
        self._accepted()
        return answer

    def submit_op(self, op: dict[str, Any]) -> dict[str, Any]:
        """Record one operation at the hub. Returns `{"operation", "replayed"}`.

        `op` is sent as given — `op_id` included, which the CALLER made once
        and stored before calling (see `dispatch_journal`), so that a retry
        after a lost answer is recognised as the same request. Raises
        `OpRefused` for an answer that refuses, and `HubError` when there was
        no answer to be had; the two call for different things (see
        `OpRefused`).

        Read with the same three bounds as every response this client streams:
        one response capped at `MAX_OP_RESPONSE`, the whole exchange at
        `OP_DEADLINE` checked between chunks, and httpx's own 5 s per read so
        a silent hub cannot hold the loop between chunks either.
        """
        parsed = self._submit("/ops", op)
        if not isinstance(parsed.get("operation"), dict):
            raise HubError("the hub's operation answer has no outcome")
        self._accepted()
        return parsed

    def _submit(self, path: str, op: dict[str, Any]) -> dict[str, Any]:
        """The exchange of `submit_op`: an accepted answer, or a raise that says what kind of none it is."""
        import httpx
        import json
        import time

        from . import bounded_answer

        deadline, waited = time.monotonic() + OP_DEADLINE, self._waited()
        try:
            headers = self._headers({"Accept-Encoding": "identity"})
            with bounded_answer.clocked(OP_DEADLINE, self._waited) as clock, self._client.stream(
                "POST", f"{self.base_url}{EXT_PREFIX}{path}", json=op,
                headers=headers,
                timeout=5.0, follow_redirects=False,
            ) as response:
                if response.headers.get("content-encoding", "identity") != "identity":
                    raise HubError("hub sent a compressed operation answer")
                deadline += self._waited() - waited
                data = bytearray()
                for chunk in response.iter_raw():
                    if time.monotonic() > deadline:
                        raise HubError(f"the operation answer took over {OP_DEADLINE:g} s")
                    clock.body += len(chunk)
                    if len(data) + len(chunk) > MAX_OP_RESPONSE:
                        raise HubError("the operation answer exceeded "
                                       f"{MAX_OP_RESPONSE // 1024} KiB")
                    data.extend(chunk)
                status = response.status_code
        except httpx.HTTPError as exc:
            raise self._failed(exc, f"cannot reach the hub at {self.base_url}") from exc
        except bounded_answer.Over as exc:
            raise HubError(f"{path}: the hub's answer {exc}") from httpx.ReadError(str(exc))
        _refuse_without_authority(status, _loaded(data) if status == 503 else None)
        if status >= 500:
            # NOT A REFUSAL. A 5xx can come after the commit — a fault while
            # answering, or a proxy in front of a hub that did record — so it
            # says nothing about whether the operation landed. Treated as a
            # refusal, the caller would mint a new op_id for a request that may
            # already exist: two launches. The same op_id, sent again, asks.
            raise HubError(f"the hub failed while answering an operation ({status})")
        try:
            parsed = json.loads(data)
        except (ValueError, UnicodeError, RecursionError) as exc:
            # An answer nobody can read is no answer: same op_id, again.
            raise HubError(f"the hub's operation answer is not JSON ({status})") from exc
        if status == 429:
            detail = parsed.get("detail") if isinstance(parsed, dict) else None
            wait = detail.get("retry_after") if isinstance(detail, dict) else None
            if type(wait) is not int or not 0 < wait <= 3600:
                wait = 60               # a hub that does not say: one window
            raise OpDeferred(wait, str(detail.get("detail") if isinstance(detail, dict) else "")[:300])
        if status >= 300:
            # Every 3xx and 4xx is an answer the hub gave before committing
            # anything: the token, the body, the checks – once
            # `recheck_session` has shown it is this session's hub that said it.
            self.recheck_session()
            detail = parsed.get("detail") if isinstance(parsed, dict) else None
            if isinstance(detail, dict) and isinstance(detail.get("code"), str):
                raise OpRefused(status, detail["code"][:64], str(detail.get("detail") or "")[:500])
            code = "unauthorized" if status == 401 else "refused"
            raise OpRefused(status, code, str(detail or "")[:500])
        if not isinstance(parsed, dict):
            raise HubError("the hub's operation answer has no outcome")
        return parsed

    def publish_skill(self, publication: dict[str, Any]) -> dict[str, Any]:
        from ..skill_sharing import validate_publication
        return self._bounded_request("POST", f"{EXT_PREFIX}/shared-skills",
                                     body=validate_publication(publication), maximum=1024 * 1024,
                                     label='skill publication')

    def participant_skills(self, *, since: int | None = None,
                           limit: int = 50) -> dict[str, Any]:
        """Every participant's skill list; or, given `since`, one page of the
        participants whose list moved after that roster revision (S2.1),
        with `next` naming the cursor for the page after it."""
        params = {} if since is None else {"since": int(since), "limit": int(limit)}
        return self._bounded_get(f"{EXT_PREFIX}/participant-skills", params=params,
                                 maximum=4 * 1024 * 1024, label='participant skill lists')

    def _coded(self, method: str, path: str, body: dict[str, Any] | None = None, *,
               maximum: int = MAX_OP_RESPONSE, waits: float = 5.0) -> dict[str, Any]:
        """A route that refuses with `{"detail": {"code", "detail"}}`, read with
        `submit_op`'s three bounds; `OpRefused` carries the code, `HubError`
        means no answer was had. Callers give up for good on a refusal, on an
        answer too large and on one that is not JSON, so each of the three is
        said only of this session's own hub (`recheck_session`)."""
        import httpx
        import json
        import time

        from . import bounded_answer

        deadline, waited = time.monotonic() + OP_DEADLINE, self._waited()
        try:
            headers = self._headers({"Accept-Encoding": "identity"})
            with bounded_answer.clocked(OP_DEADLINE, self._waited) as clock, self._client.stream(
                method, f"{self.base_url}{path}", json=body,
                headers=headers,
                timeout=waits, follow_redirects=False,
            ) as response:
                deadline += self._waited() - waited
                data = bytearray()
                for chunk in response.iter_raw():
                    if time.monotonic() > deadline:
                        raise HubError(f"{path}: no complete answer within {OP_DEADLINE:g} s")
                    clock.body += len(chunk)
                    if len(data) + len(chunk) > maximum:
                        self.recheck_session()
                        raise AnswerTooLarge(f"{path}: answer over {maximum // 1024} KiB")
                    data.extend(chunk)
                status = response.status_code
        except httpx.HTTPError as exc:
            raise self._failed(exc, f"cannot reach the hub at {self.base_url}") from exc
        except bounded_answer.Over as exc:
            raise HubError(f"{path}: the hub's answer {exc}") from httpx.ReadError(str(exc))
        _refuse_without_authority(status, _loaded(data) if status == 503 else None)
        if status >= 500:
            raise HubError(f"{path}: the hub failed while answering ({status})")
        if status >= 300:
            self.recheck_session()
        try:
            parsed = json.loads(data)
        except (ValueError, UnicodeError, RecursionError) as exc:
            if status < 300:
                self.recheck_session()
            raise MalformedAnswer(f"{path}: the answer is not JSON ({status})") from exc
        if status >= 300:
            detail = parsed.get("detail") if isinstance(parsed, dict) else None
            if isinstance(detail, dict) and isinstance(detail.get("code"), str):
                raise OpRefused(status, detail["code"][:64], str(detail.get("detail") or "")[:500])
            raise OpRefused(status, "refused", str(detail or "")[:500])
        if not isinstance(parsed, dict):
            self.recheck_session()
            raise MalformedAnswer(f"{path}: not an object")
        self._accepted()
        return parsed

    #: One goal or one request, whole. A fully answered request is 32
    #: questions of up to 1,000 characters with answers of up to 2,000 – about
    #: 97 KB in ASCII, more in other scripts – so the 64 KiB that fits an
    #: operation's answer does not fit it. 256 KiB does, with room.
    MAX_RECORD = 256 * 1024

    def remote_launch(self, step: str = "", body: dict[str, Any] | None = None) -> dict[str, Any]:
        """What this participant's enrolled key has opened on its machine (`server/remote_launch_grants`):
        read it, `prepare` a change, `grant` it with the approval's receipt, or `off`."""
        path = f"{EXT_PREFIX}/remote-launch"
        if step == "off":
            return self._coded("DELETE", path)
        if step:
            return self._coded("POST", path + ("/prepare" if step == "prepare" else ""), body or {})
        return self._coded("GET", path)

    def launch_invite(self, op_id: str, name: str, agent_kind: str, slot: str = "") -> str:
        """The invite for the one agent that launch brings in, to the participant the hub chose to carry
        it out (POST /launches/{id}/invite). `slot`: which one it fills, where the agent is not called
        after it. Raises `OpRefused` with the hub's code."""
        from urllib.parse import quote
        answer = self._coded("POST", f"{EXT_PREFIX}/launches/{quote(op_id, safe='')}/invite",
                             {"name": name, "agent_kind": agent_kind, **({"slot": slot} if slot and slot != name else {})})
        if not isinstance(answer.get("invite"), str) or not answer["invite"]:
            raise MalformedAnswer("the hub's answer holds no invite")
        return answer["invite"]

    def goal(self, goal_id: str) -> dict[str, Any]:
        """One goal, whole (GET /goals/{id}), as far as this participant may
        read it: objective, checks, revision, holder.

        ONE DEFINITION, on purpose. There were two – one bounded at 256 KiB
        for the daemon, which types the whole record, and one that kept the
        hub's refusal code for the commands – added the same day by two
        changes that merged without a textual conflict. Python kept the later
        one, so the 256 KiB reader was dead code, the cap was 64 KiB, and a
        fully answered request could be neither shown nor committed (found in
        review, with a 97 KB record). This one has both properties: the
        larger bound, and `OpRefused` with the hub's code (`unknown_goal` for
        one that does not exist or is not theirs to read – the hub gives both
        the same answer), which a caller needs to tell «never» from «not now».
        `HubError` means no usable answer was had.
        """
        answer = self._coded("GET", f"{EXT_PREFIX}/goals/{quote(goal_id, safe='')}",
                             maximum=self.MAX_RECORD)
        if not isinstance(answer.get("goal"), dict):
            raise MalformedAnswer("the hub's goal answer is malformed")
        return answer["goal"]

    def open_goals(self) -> dict[str, Any]:
        """The goals this participant may read that have not ended (GET /goals):
        `{"goals": [...], "more": bool}`, at most 200 and 1 MiB of them by the
        hub's own caps; one goal over that is let through, hence the room."""
        answer = self._coded("GET", f"{EXT_PREFIX}/goals", maximum=2 * 1024 * 1024)
        rows = answer.get("goals")
        if not isinstance(rows, list):
            raise MalformedAnswer("the hub's list of goals is malformed")
        return {"goals": [row for row in rows if isinstance(row, dict)], "more": answer.get("more") is True}

    def disputes(self) -> list[dict[str, Any]]:
        """The open disputes this participant may read (GET /disputes), its own
        to decide first."""
        answer = self._coded("GET", f"{EXT_PREFIX}/disputes", maximum=1024 * 1024)
        rows = answer.get("disputes")
        if not isinstance(rows, list):
            raise MalformedAnswer("the hub's list of disputes is malformed")
        return [row for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)]

    def budget(self, account: str = "") -> dict[str, Any]:
        """What this participant and an account used of the reasoning budget this
        hour, and this participant's open reservations (GET /budget)."""
        from urllib.parse import quote
        answer = self._coded("GET", f"{EXT_PREFIX}/budget" + (f"?account={quote(account)}" if account else ""))
        found = answer.get("budget")
        if not isinstance(found, dict) or not isinstance(found.get("open"), list):
            raise MalformedAnswer("the hub's budget is malformed")
        return found

    def intake(self, intake_id: str) -> dict[str, Any]:
        """One request, whole (GET /intakes/{id}), to its requester or – once
        it has claimed – its handler: the words, the questions with their
        answers, the settled brief once ready. `OpRefused` for anybody else.
        See `goal` for why there is one definition and what it is bounded at."""
        answer = self._coded("GET", f"{EXT_PREFIX}/intakes/{quote(intake_id, safe='')}",
                             maximum=self.MAX_RECORD)
        if not isinstance(answer.get("intake"), dict):
            raise HubError("the hub's intake answer is malformed")
        return answer["intake"]

    def memory_timeline(self, after: int = 0, limit: int = 500) -> dict[str, Any]:
        """One page of the session timeline this participant may read (M5.1):
        `{rows, cursor, complete_to_seq, full, committed_seq, names}`. Read
        with the bounded reader: at most 1 MiB, 15 s, 5 s between bytes."""
        return self._bounded_get(f"{EXT_PREFIX}/memory/timeline",
                                 params={"after": int(after), "limit": int(limit)},
                                 maximum=1024 * 1024, label="timeline")

    def memory_summary(self, scope: str = "session") -> dict[str, Any]:
        """A summary (`session`, `goal:<id>`) or «since you left» counts
        (`since:<seq>`) for this participant."""
        return self._bounded_get(f"{EXT_PREFIX}/memory/summary", params={"scope": scope},
                                 maximum=1024 * 1024, label="summary")

    def policy(self) -> dict[str, Any]:
        """The session's current policy: revision, mode, orchestrator, record."""
        return self._coded("GET", f"{EXT_PREFIX}/policy")

    def policy_prepare(self, op: dict[str, Any]) -> dict[str, Any]:
        """Open a strong-approval request for a mode.set / policy.set: returns
        request_id, approval_digest, op_digest, result and changes."""
        return self._coded("POST", f"{EXT_PREFIX}/policy/prepare", {"op": op})

    def policy_commit(self, op: dict[str, Any], request_id: str, receipt: str) -> dict[str, Any]:
        """Write the change the human approved, with the approval's receipt."""
        return self._coded("POST", f"{EXT_PREFIX}/policy",
                           {"op": op, "approval_request_id": request_id, "receipt": receipt})

    def standby(self, step: str = "", body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Who keeps a copy of this session, and how far behind (H6.2); with a
        `step` – offer, prepare, enrol or remove – that step (`replica_routes`)."""
        if step:
            # FOR AN ADDRESS THE HOST LOOKS AT IT ITSELF, for five seconds (`standby_main.ask`): we gave up first, and its reason was lost.
            return self._coded("POST", f"{EXT_PREFIX}/replica/{step}", body or {}, waits=8.0 if step == "route" else 5.0)
        return self._coded("GET", f"{EXT_PREFIX}/replica")

    def handoff(self, step: str = "", body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Where a handoff of the session stands (H6.3); with a `step` – prepare
        or start – that step (`server/handoff.py`)."""
        if step:
            return self._coded("POST", f"{EXT_PREFIX}/handoff/{step}", body or {})
        return self._coded("GET", f"{EXT_PREFIX}/handoff")

    def put_capabilities(self, doc: dict[str, Any]) -> dict[str, Any]:
        """Publish this participant's capabilities (plan 4.6). Returns
        `{"rev", "changed", "roster_rev"}`. Validated here with the same
        schema the hub applies, so a bad document fails before it is sent."""
        from ..orchestration_schema import CAPABILITIES
        CAPABILITIES(doc, "capabilities")
        return self._bounded_request("PUT", f"{EXT_PREFIX}/capabilities", body=doc,
                                     maximum=16 * 1024, label="capabilities")

    def capabilities(self, *, since: int = 0, limit: int = 50) -> dict[str, Any]:
        """One page of everyone's capabilities after roster revision `since`.
        Read from 0 once; then keep the highest `rev` seen and ask from it."""
        return self._bounded_get(f"{EXT_PREFIX}/capabilities",
                                 params={"since": int(since), "limit": int(limit)},
                                 maximum=1024 * 1024, label="capabilities")

    def shared_skills(self, *, after: str = '', limit: int = 100) -> dict[str, Any]:
        return self._bounded_get(f"{EXT_PREFIX}/shared-skills",
                                 params={'after': after, 'limit': limit},
                                 maximum=1024 * 1024, label='shared skill inventory')

    def shared_skill(self, skill_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"sk_[0-9a-f]{20}", skill_id):
            raise ValueError("invalid shared skill ID")
        from ..skill_sharing import validate_publication
        data = self._bounded_get(f"{EXT_PREFIX}/shared-skills/{skill_id}", params={},
                                 maximum=2 * 1024 * 1024, label='shared skill')
        # The normalized record (computed hashes, sorted files) is what the
        # manifest, the review and the consent binding must all see.
        data['skill'] = {**data['skill'], **validate_publication(data.get('skill'))}
        return data

    def _excerpts(self, method: str, one: str = "", body: dict[str, Any] | None = None) -> dict[str, Any]:
        """One of the four routes. SENT ONCE: nothing of it is kept to be sent again, so no answer is said as none."""
        from ..excerpt import ID, MAX_BYTES
        if one and not ID.fullmatch(one):
            raise ValueError("that is not the id of an excerpt (x_ and twenty hex digits)")
        try:
            return self._bounded_request(method, f"{EXT_PREFIX}/excerpts" + (f"/{one}" if one else ""), body=body,
                                         maximum=6 * MAX_BYTES + 256 * 1024, label="excerpt")
        except HubError as exc:
            if getattr(exc, "status", 0) in (404, 405) and str(exc).endswith((": Not Found", ": Method Not Allowed")):
                raise HubError("this session's hub knows no excerpts: its host runs an older collab. Nothing was sent on") from exc
            raise

    def give_excerpt(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._excerpts("POST", body=body)

    def excerpts(self) -> dict[str, Any]:
        return self._excerpts("GET")

    def excerpt(self, one: str) -> dict[str, Any]:
        return self._excerpts("GET", one)

    def take_excerpt_back(self, one: str) -> dict[str, Any]:
        return self._excerpts("DELETE", one)

    def withdraw_skill(self, skill_id: str) -> dict[str, Any]:
        if not re.fullmatch(r"sk_[0-9a-f]{20}", skill_id):
            raise ValueError("invalid shared skill ID")
        return self._bounded_request("DELETE", f"{EXT_PREFIX}/shared-skills/{skill_id}",
                                     maximum=64 * 1024, label='skill withdrawal')

    def rooms(self) -> list[str]:
        """The rooms this participant may name. Read with a ceiling and held to
        its shape: `collab send --room` asks this before every send to a room,
        and through the plain `_request` a hub that answered a page of HTML or
        `{}` ended the command in a traceback, and a flooding one had 1.6 GB of
        its answer read into memory in 12 s first (review R10C-11)."""
        answer = self._bounded_get(f"{EXT_PREFIX}/rooms", params={}, maximum=ROOMS_MAX_BYTES,
                                   label="room list")
        found = answer.get("rooms") if isinstance(answer, dict) else None
        if not isinstance(found, list) or not all(isinstance(name, str) for name in found):
            raise HubError("the hub returned something that is not a room list")
        return found

    def create_room(self, name: str, *, private: bool = False,
                    members: list[str] | None = None) -> list[str]:
        """Create a room. `private` and `members` are sent only when asked for,
        so an open room is requested from an older hub exactly as it always was."""
        payload: dict[str, Any] = {"name": name}
        if private:
            payload["private"] = True
            payload["members"] = list(members or [])
        return self._request("POST", f"{EXT_PREFIX}/rooms", json=payload)["rooms"]

    def room_members(self, room: str, *, add: list[str] | None = None,
                     remove: list[str] | None = None) -> dict[str, Any]:
        """Let participants into a private room, or take them out. `{room, members}`."""
        payload: dict[str, Any] = {"room": room}
        if add:
            payload["add"] = list(add)
        if remove:
            payload["remove"] = list(remove)
        return self._request("POST", f"{EXT_PREFIX}/rooms/members", json=payload)

    def rename(self, name: str) -> str:
        return self._request("POST", f"{EXT_PREFIX}/rename", json={"name": name})["name"]

    def revoke(self, name: str) -> str:
        return self._request("POST", f"{EXT_PREFIX}/revoke", json={"name": name})["removed"]

    def kick(self, name: str, *, with_brought: bool = False) -> dict[str, Any]:
        """`revoke`, with the whole answer: `removed`, and of the agents that member brought in from its
        machine (S2.6), `also_removed` and `brought_and_still_here`. A hub from before says only the first."""
        return self._request("POST", f"{EXT_PREFIX}/revoke",
                             json={"name": name, **({"with_brought": True} if with_brought else {})})

    # --- tasks ----------------------------------------------------------------

    def tasks(self, open_only: bool = False, *, brief: bool = False) -> list[dict[str, Any]]:
        """All of them, read page by page. `brief`: without their descriptions."""
        return self._pages(lambda after: self.task_page(open_only, brief=brief, limit=PAGE, after=after), "tasks",
                           "read it in parts: `collab task list --json --limit 200`, and on from there with `--after ID`")

    def task_page(self, open_only: bool = False, *, brief: bool = False, limit: int = 0, after: str = "") -> dict[str, Any]:
        """`{"tasks", "next"?}`: so many behind the task `after`, in the order they were made; `next` is what to go on from."""
        return self._request("GET", f"{EXT_PREFIX}/tasks", maximum=WHOLE_MOST, params={
            "open_only": str(open_only).lower(), **({"brief": "true"} if brief else {}), **_part(limit, after)})

    def task(self, task_id: str) -> dict[str, Any] | None:
        """That one, open or not; None where there is none for this reader. THE ONE TO ASK whether a task is still somebody's: the roster has
        not all of a large board."""
        if not task_id:
            return None                                     # asked for nothing, the hub gives the whole board
        rows = self._request("GET", f"{EXT_PREFIX}/tasks", params={"task": task_id})["tasks"]
        return next((row for row in rows if isinstance(row, dict) and row.get("id") == task_id), None)

    #: How many rows a page was cut to that was too large, or 0.
    _rows = 0

    def _pages(self, page: Callable[[str], dict[str, Any]], what: str, instead: str) -> list[dict[str, Any]]:
        """A whole list by its pages. BOUNDED ALTOGETHER, as one answer was, and in time: a host that always names a next page never ends."""
        rows, size, after, until = [], 0, "", time.monotonic() + ANSWER_WITHIN * 2
        while True:
            part = page(after)
            found = part.get(what)
            if not isinstance(found, list):
                raise MalformedAnswer(f"the hub's answer has no {what}")
            rows += found
            size += sum(len(str(row)) for row in found)
            after = part.get("next")
            if not after or not isinstance(after, str) or not found:
                return rows
            if size > WHOLE_MOST or time.monotonic() > until:
                raise TooLarge(f"the {what} are too many to read at once ({len(rows):,} so far); {instead}")

    def task_action(self, action: str, *, task_id: str | None = None, title: str = "",
                    detail: str | None = None, room: str | None = None,
                    project: str | None = None, to: str | None = None,
                    depends_on: list[str] | None = None) -> dict[str, Any]:
        """One action on one task (`to`: with handoff, who it is offered to;
        `depends_on`: with propose, the tasks this one waits for).

        `project` is three-valued and the middle value is the useful one:
        `None` leaves the task where it is, a project id moves it into that
        project, and `""` takes it out of the one it is in. A single falsy
        check would have run «say nothing about it» and «take it out» together,
        and there would be no way to express the second.
        """
        # `detail` IS SENT ONLY WHEN THE CALLER SAID SOMETHING. Always sending
        # it — `""` by default — reached the route as «clear it», and a claim
        # or a move erased the description the claimant had just read. None
        # means the key is absent; "" is a real request to clear.
        payload: dict[str, Any] = {"action": action, "title": title}
        if detail is not None:
            payload["detail"] = detail
        if task_id:
            payload["id"] = task_id
        if room:
            payload["room"] = room
        if project is not None:
            payload["project"] = project
        if to:
            payload["to"] = to
        if depends_on:
            payload["depends_on"] = list(depends_on)
        return self._request("POST", f"{EXT_PREFIX}/tasks", json=payload)["task"]

    def task_request(self, payload: dict[str, Any]) -> dict[str, Any]:
        """One task action, with the hub's WHOLE answer.

        `task_action` returns the task and drops the rest, which was all there
        was. A report now also says `awaiting_verification` and how many
        participants could verify it, and a caller that never sees those would
        tell an agent its task is done when the hub has only been told so.
        """
        return self._request("POST", f"{EXT_PREFIX}/tasks", json=payload)

    # --- projects --------------------------------------------------------------
    #
    # A project is a bundle of tasks that belongs to somebody. It does not
    # interact with a batch: see `batch` below, which counts every task in its
    # window whether or not the task is in a project.

    def projects(self, *, owner: str = "",
                 archived: bool = False) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if owner:
            params["owner"] = owner
        if archived:
            params["archived"] = "true"
        return self._request("GET", f"{EXT_PREFIX}/projects", maximum=WHOLE_MOST,
                             params=params or None)["projects"]

    def project(self, project_id: str) -> dict[str, Any]:
        """One project with its tasks and its comments, in a single request."""
        return self._request("GET", f"{EXT_PREFIX}/projects/{project_id}", maximum=WHOLE_MOST)

    def project_action(self, action: str, *, project_id: str | None = None,
                       title: str = "", detail: str | None = None,
                       owner: str | None = None) -> dict[str, Any] | None:
        """propose / update / assign / delete.

        `owner` is sent only when given, and an empty string is a real value
        meaning «belongs to nobody just now» — which somebody is entitled to
        say, and which omitting the key could not express.
        """
        payload: dict[str, Any] = {"action": action}
        if project_id:
            payload["id"] = project_id
        if title:
            payload["title"] = title
        if detail is not None:            # "" is a real request: clear it
            payload["detail"] = detail
        if owner is not None:
            payload["owner"] = owner
        return self._request("POST", f"{EXT_PREFIX}/projects",
                             json=payload)["project"]

    # --- comments, and the pull requests a task produced ------------------------

    def comments(self, subject: str, subject_id: str) -> list[dict[str, Any]]:
        return self._pages(lambda after: self.comment_page(subject, subject_id, limit=PAGE, after=after), "comments",
                           f"read them in parts: `collab {subject} show --id {subject_id} --limit 200`, and on from there with `--after ID`")

    def comment_page(self, subject: str, subject_id: str, *, limit: int = 0, after: str = "", last: int = 0) -> dict[str, Any]:
        """`{"comments", "next"?}`, oldest first; with `last`, the last so many and how many were `earlier`."""
        return self._request("GET", f"{EXT_PREFIX}/comments", maximum=WHOLE_MOST, params={
            "subject": subject, "id": subject_id, **({"last": last} if last else {}), **_part(limit, after)})

    def add_comment(self, subject: str, subject_id: str, text: str) -> dict[str, Any]:
        return self._request("POST", f"{EXT_PREFIX}/comments",
                             json={"subject": subject, "id": subject_id,
                                   "text": text})["comment"]

    def task_prs(self, task_id: str) -> list[dict[str, Any]]:
        return self._request("GET", f"{EXT_PREFIX}/task-prs",
                             params={"id": task_id})["prs"]

    def task_pr_action(self, action: str, *, task_id: str, url: str,
                       number: int | None = None,
                       evidence: dict[str, str] | None = None) -> list[dict[str, Any]]:
        """add / remove. Returns every pull request the task has afterwards.

        The whole list rather than the one row, because a task has as many as
        the work took and the caller is about to print all of them.
        """
        payload: dict[str, Any] = {"action": action, "id": task_id, "url": url}
        if number is not None:
            payload["number"] = number
        if evidence:
            from collab.pr_review import FIELDS, commit_sha
            if action != "add" or any(field not in FIELDS for field in evidence):
                raise HubError("invalid PR evidence action or field")
            try:
                checked = {field: commit_sha(value) for field, value in evidence.items()}
            except ValueError as exc:
                raise HubError(str(exc)) from exc
            capabilities = self._request("GET", f"{EXT_PREFIX}/task-pr-capabilities")
            if capabilities.get("commit_evidence") != 1:
                raise HubError("host does not support commit evidence; upgrade it before recording a review")
            payload.update(checked)
        return self._request("POST", f"{EXT_PREFIX}/task-prs",
                             json=payload)["prs"]

    # --- batches ---------------------------------------------------------------

    def batch(self) -> dict[str, Any] | None:
        """The hub's count of the current batch. Never computed here.

        Two clients asking this get byte-identical arithmetic because neither
        of them does any — see collab.batch.
        """
        return self._request("GET", f"{EXT_PREFIX}/batch")["batch"]

    def batch_action(self, action: str, *, name: str = "",
                     batch_id: str | None = None) -> dict[str, Any] | None:
        payload: dict[str, Any] = {"action": action}
        if name:
            payload["name"] = name
        if batch_id:
            payload["id"] = batch_id
        return self._request("POST", f"{EXT_PREFIX}/batch", json=payload)["batch"]

    # --- sending, over real A2A ------------------------------------------------

    def send(self, env: Envelope) -> dict[str, Any]:
        # BEFORE ANYTHING IS POSTED, and in the hub's own words: `to_dict` cuts a
        # long name for whoever reads an old row, and cut here on its way out it
        # was «sent» into another thread, with the hub none the wiser.
        if env.kind in CLIENT_KINDS and (reason := surroundings_refusal(env)):
            raise HubError(f"{reason}; nothing was sent")
        waited = {"held_s": env.held_s, "held_least": env.held_least} if env.held_s else {}
        if env.to_id:
            # A2A deliberately discards client target IDs. Sensitive replies
            # instead use the explicit ID-targeted extension: the hub checks
            # the principal and normalizes its current display label.
            return self._request("POST", f"{EXT_PREFIX}/messages/by-id", json={
                "kind": env.kind, "text": env.text, "to": env.to,
                "to_id": env.to_id, "body": env.body or {},
                "thread": env.thread, "stats": env.stats or {}, **waited,
            })
        if waited:
            # The standard message has no place for how long something waited, and the hub drops what a part claims.
            return self._request("POST", f"{EXT_PREFIX}/messages", json={
                "kind": env.kind, "text": env.text, "to": env.to, "room": env.room, "body": env.body or {},
                "thread": env.thread, "stats": env.stats or {}, **waited})
        payload = {
            "jsonrpc": "2.0",
            "id": new_id("rpc"),
            "method": "SendMessage",
            "params": {
                "message": {
                    "messageId": new_id("msg"),
                    "role": "ROLE_USER",
                    "parts": [{
                        "data": env.to_dict(),
                        "mediaType": "application/json",
                    }],
                }
            },
        }
        result = self._request("POST", RPC_PATH, json=payload, headers=A2A_HEADERS)
        if "error" in result:
            raise HubError(f"hub rejected the message: {result['error'].get('message')}")
        return result.get("result", {})

    def report_stats(self, figures: dict[str, Any],
                     identity: dict[str, str] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"stats": figures}
        payload.update(identity or {})
        return self._request("POST", f"{EXT_PREFIX}/stats", json=payload)

    def report_activity(self, activity: dict[str, Any]) -> dict[str, Any]:
        """Say what this agent is doing now. Everyone's roster follows."""
        return self._request("POST", f"{EXT_PREFIX}/activity",
                             json=activity)["activity"]

    # --- files ------------------------------------------------------------

    def upload_file(self, path: Path, *, to: str | None = None,
                    room: str | None = None, delivery: str | None = None,
                    to_id: str | None = None, keep: bool | None = None,
                    source: str = "", waited: dict[str, Any] | None = None) -> dict[str, Any]:
        import httpx

        from . import bounded_answer

        if reason := surroundings_refusal(Envelope(kind="chat", room=room)):
            raise HubError(f"{reason}; nothing was sent")
        params: dict[str, Any] = {k: str(v).lower() for k, v in (waited or {}).items()}
        if to_id:
            params["to_id"] = to_id
        if delivery:
            params["delivery"] = delivery  # a retried delivery is stored once
        if to:
            params["to"] = to
        if room:
            params["room"] = room
        if keep is not None:
            params["keep"] = "true" if keep else "false"
        if source:
            params["source"] = source
        with path.open("rb") as fh:
            files = {"file": (path.name, fh, "application/octet-stream")}
            try:
                headers = self._headers()
                # A REDIRECT IS NEVER FOLLOWED, as `_request` never follows: the bearer
                # header goes wherever a redirect points, and behind the
                # shared proxy a relative Location such as `/files` is
                # the bare domain — the PRIMARY session, not this one.
                r = bounded_answer.request(
                    self._client, "POST", f"{self.base_url}{EXT_PREFIX}/files" + ("/by-id" if to_id else ""),
                    headers=headers, files=files, params=params, waited=self._waited,
                    maximum=bounded_answer.SMALL, within=FILE_WITHIN,
                    timeout=120.0,  # a 10MB upload over a tunnel needs room
                )
            except httpx.HTTPError as exc:
                raise self._failed(exc, "upload failed") from exc
            except bounded_answer.Over as exc:
                raise HubError(f"the hub's answer to the upload {exc}, and was not read; the file may have arrived") from httpx.ReadError(str(exc))
        if r.is_redirect:
            raise HubError(f"upload refused: the hub answered {r.status_code} "
                           "with a redirect, which is not followed")
        if r.status_code == 413:
            said = _loaded(r.content)
            raise HubError(str(said.get("detail") or "file too large") if isinstance(said, dict) else "file too large")
        if r.status_code == 401:
            self.recheck_session()
        if r.status_code >= 400:
            _refuse_without_authority(r.status_code, _loaded(r.content))
            raise _with_status(HubError(f"upload failed ({r.status_code}): {r.text}"), r)
        try:
            return r.json()
        except (ValueError, RecursionError) as exc:
            raise MalformedAnswer("the hub's answer to the upload could not be read: it is not JSON; the file may have arrived") from exc

    def list_files(self, *, include_ended: bool = False) -> list[dict[str, Any]]:
        return self.file_listing(include_ended=include_ended)["files"]

    def file_listing(self, *, include_ended: bool = False) -> dict[str, Any]:
        """The hub's file list; `ended` is absent from a hub too old to report it."""
        params = {"all": "true"} if include_ended else None
        return self._request("GET", f"{EXT_PREFIX}/files", maximum=WHOLE_MOST, params=params)

    def download_file(self, file_id: str, dest_dir: Path) -> tuple[Path, str]:
        """Stream a file to disk and return its path plus the server's checksum."""
        import httpx

        from . import bounded_answer

        try:
            headers = self._headers({"Accept-Encoding": "identity"})
            url = f"{self.base_url}{EXT_PREFIX}/files/{file_id}/content"
            # As it is, and not packed: what is counted is then what comes and what is written.
            with bounded_answer.clocked(FILE_WITHIN, self._waited) as clock, self._client.stream(
                    "GET", url, headers=headers,
                    timeout=120.0, follow_redirects=False) as r:
                # Never followed: see `upload_file`.
                if r.is_redirect:
                    raise HubError(f"download refused: the hub answered "
                                   f"{r.status_code} with a redirect, which is "
                                   "not followed")
                if r.status_code == 404:
                    raise HubError("no such file — it may already have been collected")
                if r.status_code == 401:
                    self.recheck_session()
                if r.status_code >= 400:
                    why = bytes(bounded_answer.taken(r, bounded_answer.SMALL, FILE_WITHIN, clock).data).decode("utf-8", "replace")
                    raise HubError(f"download failed ({r.status_code}): {why}")
                if r.headers.get("content-encoding", "identity") != "identity":
                    raise bounded_answer.Over("came in an encoding that was not asked for")
                # A PEER CHOSE THE NAME, and this is a folder of the person's: it wrote over whatever was there, a
                # `.envrc` among them, and an id with `../` in it went a folder up where the hub named no file. The
                # last part of either, and NEVER OVER A FILE: made here (`x` follows no link either), or not at all.
                name = _last_part(_filename_from(r.headers)) or _last_part(file_id)
                if not name:
                    raise HubError("download refused: neither the hub's name for that file nor its id can be a file's name")
                dest_dir.mkdir(parents=True, exist_ok=True)
                dest = dest_dir / name
                digest = hashlib.sha256()
                try:
                    out = dest.open("xb")
                except FileExistsError:
                    raise HubError(f"{dest} is already there and was not touched; nothing was fetched. Move it away, or fetch "
                                   "into another folder with `--output DIR`") from None
                except OSError as exc:
                    raise HubError(f"the file could not be saved as {dest}: {exc}") from exc
                try:
                    with out:
                        size = 0
                        for chunk in r.iter_raw():
                            clock.left()
                            clock.body += len(chunk)
                            # NO FILE OF A SESSION IS LARGER, and the disk is the person's.
                            if (size := size + len(chunk)) > MAX_FILE_BYTES:
                                raise bounded_answer.Over(f"was over {MAX_FILE_BYTES // _MIB} MiB, which no file of a session is")
                            digest.update(chunk)
                            out.write(chunk)
                except BaseException:
                    dest.unlink(missing_ok=True)        # half a file would be in the way of the next try
                    raise
                return dest, digest.hexdigest()
        except httpx.HTTPError as exc:
            raise self._failed(exc, "download failed") from exc
        except bounded_answer.Over as exc:
            raise HubError(f"download failed: the hub's answer {exc}, and nothing was kept of it") from httpx.ReadError(str(exc))

    def ack_file(self, file_id: str) -> dict[str, Any]:
        return self._request("POST", f"{EXT_PREFIX}/files/{file_id}/ack")

    def delete_file(self, file_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"{EXT_PREFIX}/files/{file_id}")

    def agent_card(self) -> dict[str, Any]:
        """Fetch the hub's A2A agent card.

        NO CALLER IN THIS REPOSITORY, AND THAT IS NOT WHAT MAKES IT DEAD. A
        dead-code sweep removed this on the strength of the reference graph and
        it had to come back: `/.well-known/agent-card.json` is A2A's discovery
        endpoint, this class is collab's A2A client, and the client half of a
        protocol surface is not decided by whether anything in the same
        repository happens to call it. The server publishes the card; something
        has to be able to ask for it, and a third party writing against this
        client should find the method where the specification says it is.

        Read `server/card.py` for what the card carries.
        """
        return self._request("GET", "/.well-known/agent-card.json")


def _last_part(name: str | None) -> str:
    """The last part of a name somebody else chose, by either kind of slash; "" for what is no file's name."""
    last = re.split(r"[/\\]", name or "")[-1].strip()
    return "" if last in ("", ".", "..") or any(ord(c) < 32 or ord(c) == 127 for c in last) else last


def _filename_from(headers: Any) -> str | None:
    disposition = headers.get("content-disposition", "")
    if match := re.search(r'filename="?([^";]+)"?', disposition):
        return Path(match.group(1)).name
    return None
