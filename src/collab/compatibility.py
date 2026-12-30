"""The Collab session boundary, distinct from A2A transport versions."""
from __future__ import annotations

from typing import Any

# Protocol 2 changed session ownership and recovery semantics, and 3 breaks with it
# altogether: nothing translates between them. A2A 0.3/1.0
# describes the transport only and cannot prove a peer understands those
# semantics. Both the protocol and a stable package version are required:
# a guessed protocol field must not make a pre-v2 package look compatible.
#
# ITS OWN NUMBER, WRITTEN HERE, and compared as a number of the protocol alone. In 2.x the
# package's major was the protocol's too, so a release could not have the one without the
# other. It is raised by whoever changes what goes over the wire, and by no release.
#
# HOW IT IS SPELLED IS NOT FREE. In `/compatibility` it is a JSON integer: every tag from
# v2.0.0 to v2.5.0 has, for an integer above 2, the sentence «this host requires a
# newer Collab protocol (3)», which is true. For «"3"», or 2 beside a package 3.0.0, each says
# instead that 2.x is required on both sides.
PROTOCOL_MAJOR = 3
#: The first package that speaks it as this one does. About the package, and read as that.
MINIMUM_VERSION = '3.0.0'
#: Where the step from 2.x to 3.0 is explained; every refusal between the two names it.
UPGRADING = 'https://github.com/rperez93/collab-a2a/blob/main/docs/upgrading-to-3.md'
PROTOCOL_HEADER = 'Collab-Protocol-Major'
VERSION_HEADER = 'Collab-Version'


def request_headers(token: str | None = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    """Every request proves the running client, not the token's creation date.

    A resumed v1 database contains valid bearer tokens. Checking only /join
    would let its old daemons reconnect indefinitely without upgrading.
    """
    from . import __version__
    headers = {**(extra or {}), PROTOCOL_HEADER: str(PROTOCOL_MAJOR), VERSION_HEADER: __version__,
               'Collab-Remote-Consent': '2'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    return headers


def header_advertisement(headers) -> dict[str, Any]:
    """What a request says of its client.

    ANOTHER MAJOR IS READ AS WHAT IT IS. Up to 2.5.0 anything but «2» became
    None, and a 3.x guest was told that it «does not advertise a supported
    stable version» and that 2.x is required on both sides. One to three plain
    digits, no more: a stranger writes this, and it goes into a sentence.
    """
    import re
    major = headers.get(PROTOCOL_HEADER)
    return {'protocol_major': int(major) if isinstance(major, str) and re.fullmatch('[1-9][0-9]{0,2}', major) else None,
            'version': headers.get(VERSION_HEADER)}


#: Where a host says which session it answers for, asked without credentials,
#: and the most each answer may weigh. `/identity` is the hub's since M5.5;
#: `/health` has named the session on every hub since 1.x. Its proof is under
#: 1 KiB; 64 KiB holds the grants of a session handed over 64 times.
SESSION_ROUTES = (('/identity', 64 * 1024), ('/health', 256 * 1024))

#: Said when neither route gave an answer. Never «another session»: that is not
#: known either.
SESSION_UNPROVEN = ('the saved address did not say which session it answers for; '
                    'no token was sent')


#: Said when the hub named this session and refused `/identity` for being asked too often (429), and a proof was needed. The hub DID answer, and a
#: person who read «did not say which session» looked for a wrong address (2.5.0, after a handoff). WITH THE TIME and not «in a minute»: an agent takes
#: «run it again» for something to do now, and again.
ASKED_TOO_OFTEN = 'the hub is asked too often from here just now, so that its host could not be proved; nothing was sent'

#: Until it is asked again, in seconds, where a hub does not say (up to 2.5.0); and what a person is told then, by when all sixty are free again.
ASK_AGAIN, ALL_FREE_AGAIN = 3, 60


def named_session(status: int, answer: Any) -> str | None:
    """What one of SESSION_ROUTES said: the session's id, `''` for «no session
    named here», or None for «no answer».

    THE LAST TWO ARE NOT THE SAME (review R6-6), and neither lets a token go.
    `''` is a 404, which says the route is not there – `/identity` is not, on a
    hub from before it, whose `/health` then names the session – and a 200
    whose object has no `session_id`. Anything else – a 429 included – has said
    nothing. They differ where a term is remembered (`HostProof.fault`): a host
    that says it knows none is a former one, a silent one is only silent.
    """
    if status == 404:
        return ''
    if status != 200 or not isinstance(answer, dict):
        return None
    if 'session_id' not in answer:
        return ''
    found = answer['session_id']
    return found if isinstance(found, str) and found else None


#: Said when the host answers for this session under an older term (H6.1).
STALE_HOST = ('the saved address is a former host of this session, which has moved – waiting '
              'for the listener to find the current one')


#: Said when a host names this session under a term it does not prove (R7C-16).
UNPROVEN_HOST = ('a host at the saved address says it holds this session now and does not prove it; '
                 'no token was sent – if the session was handed over, ask its host for a fresh link')


#: NOT «this is tried again by itself»: a listener does, and its log says when; nobody tries a command or a join again but the one who typed it.
#: Said when a plain address of the network is answered by somebody who cannot get the key that this session's host has to sign for it now (`HostProof`).
#: NOT «ask for a fresh link» FIRST: the host is off or its link is down, as a rule, and a new link would be a plain one again.
NOT_SHOWN = ('whoever answers at the saved address, a plain one on the network, does not prove to be the host of this session, so nothing '
             'was sent. The host may be off or out of reach, and something else be answering in its place. '
             'If it stays so, ask its person, by another way than this address, whether the session runs there')

#: The way back from it, where the file is known (`not_shown`). A host that lost `host-signing.json` makes a new key, and every member at a plain address
#: refused it for good, was told that the host might be off, and read nowhere of the one file that keeps it so.
#: THE WARNING IS HALF OF THE SENTENCE: whoever has taken the host's address looks the same from here, and would like nothing better than that this file
#: is deleted: the next one to answer is then taken for the host, and is sent the token. So it is said what has to be known first, and from whom.
KEY_KEPT = ('. This machine knows the host by the key in {file}, and a host that has lost its own key and made a new one is never accepted against '
            'it. Delete that file ONLY after the host\'s person has confirmed, by another way than this address, both that the session runs '
            'there and that its key was made anew: whoever answers next is then taken for the host, and somebody in its place would ask you '
            'to do just that')


def not_shown(file: str = '') -> str:
    return NOT_SHOWN + (KEY_KEPT.format(file=file) if file else '')


#: Said at a plain address of the network where a key of the host is kept and cannot be read (`host_term.known`).
KEY_UNREAD = ('the key of this session\'s host is kept in {file}, and that file cannot be used ({why}). Whoever answers at the saved address, a plain '
              'one on the network, cannot be held to it, so nothing was sent. Put the file right; delete it only if you know that '
              'the host is at that address now, since whoever answers next is then taken for it')


#: No key is kept, and one is asked for (`Term.demanded`). NOT «put the file right»: whoever had deleted it, as `KEY_KEPT` says one may, was told of a file that is not there.
NO_KEY = 'none is kept'
KEY_NOT_KEPT = ('the link names another certificate than the one this machine holds for this session, and no key of its host is kept here (host-term.json) by which it could prove '
                'to be the same one. The saved token was not sent. Join by that link under another name; or, once the host\'s person has run `collab kick` for yours, under yours')


#: Said where that address is reached through a proxy (`by_a_proxy`).
BY_A_PROXY = 'the saved address is a plain one on the network and is reached through a proxy'


#: Said at a plain address of the network to a member that holds its host's certificate (`routes.pinned`). NOT «ask for a fresh link» FIRST: whoever can shut the entrance
#: would have the person come back by a plain link, and that is the one way in that nobody can prove.
ENTRANCE_ONLY = ('the saved address is a plain one on the network, and this machine holds the certificate of the host\'s protected entrance, so nothing is sent there any '
                 'more. The entrance did not answer just now: run the command once more. The listener looks for it by itself too, and `collab status` says whether it has it. If it stays shut, a firewall in between may let the plain '
                 'port through and not that one: its port is in the link that `collab url --pinned` prints on the host\'s machine')


#: Said where that address ends each connection after one answer: there is none left then on which the host has proved itself.
ENDS_EACH = ('whoever answers at the saved address, a plain one on the network, proved to be the host and ended the connection at once, so nobody can tell '
             'who answers on the next one, and nothing was sent. As a rule something in front of the host does that, a reverse proxy say: let it keep '
             'its connections open, or ask the host for an https link')


#: Said where the httpx that is installed has no place that collab knows for a question on each connection (`asks_first.install`).
CANNOT_ASK = ('the saved address is a plain one on the network, and this collab cannot ask who answers on each connection')


#: Said of an answer at a plain address of the network that names the session, and has not in it what the host signs of its protected entrance. NOT «ask for a fresh link»: whoever took it out would like that.
NOT_WHOLE = ('whoever answers at the saved address, a plain one on the network, does not say, signed by this session\'s host, whether the host has a protected entrance, as every host from '
             'collab 3.0 on does, so nothing was sent. The host may still run an older collab: ask its person, by another way than this address, for `collab --version` there. If it is 3.0 or newer, something in '
             'between changes its answers: join by the link that `collab url --pinned` prints there')


#: Beside it, where whoever answers there SAYS that it speaks an older protocol: the likelier reason of the two, right after an update. AS ITS WORD AND NO MORE. The protocol's own refusal offers to go
#: back to the older collab for such a host, and a machine in between that says so would have the member do just that, where nothing holds it to a signed word.
SAYS_OLDER = '. It says that it runs Collab {major}.x, which does not work with {ours}.x: '

#: NO WAY BACK IS NAMED ON THE WORD OF WHOEVER ANSWERS. What a host says of its version is signed by nobody, and somebody in between who says «2.x» would have a member put a version with known faults on
#: their machine, by the very command that collab printed. So the command is named only where the answer came over the pinned entrance (`routes.vouched`); no 2.x host signs its version, so there is no
#: other proof of it. What `collab update` and the notice after an update print is of this machine's own installation.
ON_THAT_WORD = ('if its person confirms that, by another way than this address, have it updated. Do not put an older collab on this machine on that word')


def cannot_check_it(otherwise: str) -> str:
    """`otherwise`, or that it is this machine that can check no signature."""
    from .ed25519_check import cannot
    return CANNOT_CHECK.format(why=why) if (why := cannot()) else otherwise


def cannot_ask() -> str:
    import httpcore
    import httpx
    return (f'{CANNOT_ASK}: it does not know httpx {httpx.__version__} with httpcore {getattr(httpcore, "__version__", "?")}, which is installed here. The host may be another one from '
            'one connection to the next, so nothing was sent. Install collab again as it was installed, which brings the versions it knows, or ask the host for an https link')


def by_a_proxy(address: str) -> str:
    """The sentence for it, with the variable that names the proxy and never its value, which may hold a password."""
    from urllib.parse import urlsplit
    from urllib.request import getproxies
    named = getproxies()
    which = next((f'{one.upper()}_PROXY' for one in ('http', 'all') if named.get(one)), 'the environment')
    return (f'{BY_A_PROXY}, which {which} names. Behind one nobody can tell from one request to the next who answers, so nothing was sent. If this '
            f'machine reaches the host directly, add {urlsplit(address).hostname} to NO_PROXY and start the listener again; else ask the host '
            'for an https link')


def in_the_open(address: str) -> bool:
    """Does what is sent to `address` cross a network where anybody can read it, and answer in its place?

    http, and neither loopback nor an address of this machine's own: a hub bound to the network is gone to there by its own host too, and that
    never leaves the machine. WHETHER IT IS OUR OWN is asked of the system: from which address would it send to that one? To one of its own, from that very
    one. A datagram socket is «connected» for it and nothing is sent. NOT «can it be bound»: with `net.ipv4.ip_nonlocal_bind`, which
    machines with a floating address set, any can, and every host on the network was taken for this machine."""
    from .peers import is_loopback
    if address[:7].lower() != 'http://' or is_loopback(address):
        return False
    import ipaddress
    import socket
    from urllib.parse import urlsplit
    try:
        host = ipaddress.ip_address((urlsplit(address).hostname or '').partition('%')[0])
        if host.is_unspecified:
            return True
        with socket.socket(socket.AF_INET6 if host.version == 6 else socket.AF_INET, socket.SOCK_DGRAM) as own:
            own.connect((str(host), 9))
            return ipaddress.ip_address(own.getsockname()[0].partition('%')[0]) != host
    except (OSError, ValueError):           # not ours, or a name, or not known: then it is asked for a proof
        return True


#: Said when it is this machine that could not check the proof.
CANNOT_CHECK = ('a host at the saved address says it holds this session now, and this machine cannot check its signature: '
                '{why}; no token was sent – reinstalling collab brings back what checks it')


def named_term(answer: Any) -> int | None:
    """The host's term in an answer, or None. Bounded like any number a
    stranger sends; terms go up by one a handoff."""
    term = answer.get('term') if isinstance(answer, dict) else None
    return term if type(term) is int and 0 < term < 2**31 else None


class HostProof:
    """What SESSION_ROUTES said, judged once for every reader of them.

    `take` each answer in order until it returns True, then read `fault`:
    `''` (send), `'wrong'` (another session), `'stale'` (this session under a
    lower term than `known`, the one remembered) or `'unproven'` (no answer, or
    none that names a session). A 404 to both routes was «an older hub» and was
    sent the bearer; there is no such hub to be kind to: `/compatibility` asks
    for 2.0.0, whose `/health` names the session, and 2.4.4 refused it.
    A hub that names no TERM is older than those and goes on as
    before – UNTIL A TERM ABOVE 1 IS REMEMBERED. The session has then been
    handed over, which only hosts that speak terms can do, so a host that names
    none is a former one, restarted perhaps on an older build, and was sent
    the bearer (review R7C-3). Where `/identity` did not answer it is not
    known to be that either, only unproven.

    A TERM IS A CLAIM UNTIL PROVED (`collab.succession`, review R7C-16). Ask
    `self.asked(path)`, which adds the question. `proved` is the term this host
    PROVED, with its key, and the only one to remember. The fault is
    `'claimed'` – nothing is sent – for a term above the known one that is not
    proved, and, once a session has moved, for the known one too. Two cases
    go on without proof: term 1, which every session starts at and older hubs
    serve; and a caller with neither a term kept nor a token to be shown, that
    could not tell.

    NOT AT A PLAIN ADDRESS OF THE NETWORK (`base`, `in_the_open`), for whoever keeps the host's key: there it has to be shown under term 1 too.
    A member whose host was gone sent its token sixteen times in 75 seconds, and the words of a message, to another machine that had taken
    the address and knew nothing but the session's id, which every hub tells to anybody (run between hosts, 2.5.0). Every host that
    gave us a key signs this answer, so an honest one loses nothing. NOT ASKED FOR ELSEWHERE: a certificate vouches for the others, and a host of
    2.5.0 answers sixty such questions a minute to one address.

    WHAT IT SHOWS, AND NO MORE: that whoever answers could get the real host to answer for it IN THAT MOMENT. A machine that has taken the host's old address
    and can still reach the host at its new one, for which a changed lease is enough, passes this one question on, is believed, and is sent
    the token and the words (run between networks, 2026-12-27, within 45 seconds); those are shown as delivered here, and the host never has them. The address that was asked is not in what is signed: a host behind a forwarded
    port does not know by which address it is reached, and would refuse its own members. Nor is anybody stopped who READS along on that
    network. Both are the work of TLS: at the https entrance, whose certificate is pinned, neither gets anything.
    """

    def __init__(self, session: str, known: int = 0, token: str = '', before: 'HostProof | None' = None, base: str = '') -> None:
        from .succession import Question
        # A term without its host's key is one that was only ever claimed.
        self.session, self.base = session, base
        self.keep(known)
        self.named, self.term, self.silent, self.unsaid = '', None, False, False
        self.question, self.token, self.said = Question(token), token, {}
        #: The hub refused the question for its number, and in how many seconds it would answer, None where it did not say.
        self.refused_for_number, self.named_wait = False, None
        #: The try before this one, whose refusal is still the reason where this one had no answer at all.
        self.before = before if before is not None and before.too_often else None

    def keep(self, known: Any) -> None:
        """What is kept of the host. TOGETHER WITH WHAT IT ASKS FOR: a join learns the session's name first and puts the term in afterwards, and
        with the demand worked out before that, from 0, it gave the saved token to whoever named the session."""
        self.known = known if getattr(known, 'key', '') else 0
        self.unread, self.file, self.pinned = getattr(known, 'unread', ''), getattr(known, 'file', ''), getattr(known, 'pinned', False)
        self.must_show = bool(self.known or self.unread or self.pinned) and in_the_open(self.base)
        if getattr(known, 'demanded', False):
            # At a certificate that a link vouches for and not the one that is kept: by the key, or not at all.
            self.must_show, self.pinned = True, False
            self.unread = self.unread or ('' if self.known else NO_KEY)

    def asked(self, path: str) -> str:
        return path + self.question.query if path == '/identity' else path

    def take(self, status: int, answer: Any, retry_after: Any = '') -> bool:
        if status == 429:
            named = str(retry_after or '')
            self.refused_for_number = True
            # Somebody else's word: a small number, or nothing.
            self.named_wait = max(1, int(named)) if named.isascii() and named.isdigit() and len(named) < 5 else None
        found = named_session(status, answer)
        if found is None:
            self.silent = True
            return False
        if found:
            self.named, self.term, self.said = found, named_term(answer), answer
            if self.term is None and 'term' in answer:
                self.silent = True              # a term nobody can read is not «no term»
        return bool(found)

    @property
    def proved(self) -> Any:
        if self.term is None or self.named != self.session or self.term < self.known:
            return None
        return self.question.believed(self.said, self.session, self.term, self.known)

    @property
    def too_often(self) -> bool:
        """The proof alone was refused, and for its number. NOT WHERE NO SESSION WAS NAMED: no hub refuses `/health` so, and whatever answers 429 to both, a
        tunnel say, has not said whose address it is."""
        return self.refused_for_number and bool(self.named) and self.named == self.session

    def ask_again_in(self, tried: int, left: float) -> int:
        """Seconds after which all of it is worth asking again, with a new proof; 0 for «this is the answer».

        ONLY WHERE THE REFUSED QUESTION WAS NEEDED: under term 1 `/health` has settled it, and nobody waits. AT MOST THREE TIMES, and never for
        longer than the caller has `left`: a hub that says «in 40 seconds» is not waited for at all, and the caller says why."""
        if not self.too_often or tried >= 2 or self.fault not in ('unproven', 'claimed'):
            return 0
        wait = self.named_wait or ASK_AGAIN
        return wait if wait + 1 < left else 0

    @property
    def why(self) -> str:
        """The sentence for a fault that is neither «wrong» nor «stale»."""
        if self.pinned and self.must_show:
            return ENTRANCE_ONLY
        if self.unsaid:
            return cannot_check_it(NOT_WHOLE)
        if self.unread == NO_KEY and self.must_show:
            return KEY_NOT_KEPT
        if self.unread and self.must_show:
            return KEY_UNREAD.format(file=self.file, why=self.unread)
        if (refused := self if self.too_often else self.before if self.fault == 'unproven' else None) is not None:
            import time
            then = time.strftime('%H:%M:%S', time.localtime(time.time() + (refused.named_wait or ALL_FREE_AGAIN) + 1))
            return f'{ASKED_TOO_OFTEN}. Before {then} the answer is the same; run it once after that'
        if self.fault != 'claimed':
            return SESSION_UNPROVEN
        from .ed25519_check import cannot
        # NOT THE HOST'S FAULT, and a fresh link would not help: said here, since nothing else says it to whoever ran a command.
        return CANNOT_CHECK.format(why=why) if (why := cannot()) else not_shown(self.file) if self.must_show and (self.term or 1) <= max(1, self.known) else UNPROVEN_HOST

    @property
    def fault(self) -> str:
        if self.named and self.named != self.session:
            return 'wrong'
        if (self.unread or self.pinned) and self.must_show:
            return 'unproven'
        if self.silent and (not self.named or (self.term is None and self.known > 1)):
            return 'unproven'
        if self.term is None and self.must_show and self.known == 1:
            return 'claimed'                    # it gave us a key once, and says now that it knows of none
        if self.term is None:
            return 'stale' if self.known > 1 else 'unproven' if self.session and not self.named or self._speaks_of_its_entrance() else ''
        if self.term < self.known:
            return 'stale'
        if self.term > 1 and (self.known or self.token) and self.proved is None:
            return 'claimed'
        if self.must_show and not self.question.shown(self.said, self.session, self.term, self.known):
            return 'claimed'
        if self._speaks_of_its_entrance():
            return 'unproven'
        return ''

    def _speaks_of_its_entrance(self) -> bool:
        """Is there, at a plain address of the network, a reason in what the host says of its protected entrance there to send it nothing? A PROOF HAS TO SAY OF IT, «I have none» or which one,
        signed: an answer without that word is no proof, whoever it came through (`unsaid`). And where it has one, NOTHING GOES TO THE PLAIN ONE, and it is written down, so that no
        later request does either: `ENTRANCE_ONLY` from here on, and `routes` finds the way in. An updated member's listener sent its token to the plain address
        by itself, up to five times, since that was where it asked by which certificate to come.

        HERE, where every reader of the answer is judged, commands, the listener and what it does beside its feed. OF A MEMBER, by its host's key or by its own token where no
        key is kept yet; a newcomer by a plain link has neither, and nobody to hold to anything."""
        from pathlib import Path
        if self.pinned or not self.file or not (self.known or self.token) or not in_the_open(self.base):
            return self.pinned and self.must_show
        found = self.question.entrance(self.said, self.session, self.term, self.known) if self.term is not None else None
        self.unsaid = found is None
        if not found:
            return self.unsaid
        from .client import host_term
        host_term.keep_entrance(Path(self.file).parent, found['port'], found['pin'], joined_by=self.base)
        self.pinned = self.must_show = True
        return True


async def check_host(client, base_url: str, session: str = "", known_term: int = 0,
                     stale_said: str = STALE_HOST, *, token: str = "", shown: Any = None, vouched: bool = False) -> int | None:
    """Bounded public preflight before a daemon exposes its authenticated client.

    No bearer is submitted, and redirects cannot silently move the proof to
    a different endpoint. An overall deadline also bounds dribbling responses.

    With `session`, the host must also answer for that session (review L8):
    a listener reconnecting to its saved address, after its hub moved port and
    another session's hub took that one, would otherwise hand its bearer to
    that hub on the first snapshot read. The cases are `HubClient`'s:
    `/identity`, else `/health`; one that names no session is refused, like one
    that did not answer (`HostProof.fault`).

    `known_term` is the term remembered for the session (`host_term.known`): a
    host answering under a lower one has been replaced and is refused (H6.1),
    in the words of `stale_said` (`host_term.said`, which names the file).
    Returns the term the host PROVED, with its key, for the caller to hand to
    `host_term.remember`, or None. `token` never leaves this machine: without
    it a first contact cannot be proved, and nothing is learnt from one.
    """
    import asyncio
    import json
    import time
    import httpx
    from .protocol import EXT_PREFIX

    async def fetch(path, maximum):
        async with client.stream('GET', base_url.rstrip('/') + EXT_PREFIX + path,
                headers=request_headers(extra={'Accept-Encoding': 'identity'}),
                timeout=5, follow_redirects=False) as response:
            if response.status_code != 200:
                return response.headers.get('retry-after', ''), response.status_code
            if response.headers.get('content-encoding', 'identity') != 'identity':
                raise RuntimeError(f'host sent compressed {path[1:]} data')
            data = bytearray()
            async for chunk in response.aiter_raw():
                if len(data) + len(chunk) > maximum:
                    raise RuntimeError(f'host {path[1:]} response exceeds {maximum // 1024} KiB')
                data.extend(chunk)
            try:
                return json.loads(data), 200
            except (ValueError, UnicodeError, RecursionError) as exc:
                raise RuntimeError(f'host returned invalid {path[1:]} data') from exc

    async def read():
        peer, status = await fetch('/compatibility', 65536)
        if status != 200:
            raise RuntimeError('host compatibility check failed; upgrade host and guest to stable Collab '
                               f'{MINIMUM_VERSION} or newer and restart the hub')
        if reason := incompatibility(peer, role='host', vouched=vouched):
            raise OtherMajor(reason, other_major(peer), vouched) if other_major(peer) else RuntimeError(reason)
        if not session:
            return None
        # PROVED ALREADY on the connection that this was asked on, at a plain address of the network (`asks_first`): not asked for again.
        if shown is not None and (term := shown(base_url)):
            return term
        nonlocal proof
        for tried in range(3):
            proof = HostProof(session, known_term, token, proof, base_url)
            for path, maximum in SESSION_ROUTES:
                try:
                    answer, status = await fetch(proof.asked(path), maximum)
                except (RuntimeError, httpx.HTTPError):    # too large, compressed, not JSON, no answer
                    answer, status = None, 0
                if proof.take(status, answer, answer if status == 429 else ''):
                    break
            if not (wait := proof.ask_again_in(tried, until - time.monotonic())):
                break
            await asyncio.sleep(wait)
        if proof.fault:
            from .client.hub_client import WRONG_SESSION
            raise RuntimeError({'wrong': WRONG_SESSION, 'stale': stale_said}.get(proof.fault, proof.why))
        return proof.proved
    until, proof = time.monotonic() + 15, None
    try:
        return await asyncio.wait_for(read(), timeout=15)
    except asyncio.TimeoutError:
        # ITS TEXT IS EMPTY, and what the hub said before the time ran out is the reason.
        if proof is not None and (proof.too_often or proof.before is not None):
            raise RuntimeError(proof.why) from None
        raise


def advertisement() -> dict[str, Any]:
    from . import __version__
    return {'protocol_major': PROTOCOL_MAJOR, 'version': __version__,
            'minimum_version': MINIMUM_VERSION}


def other_major(peer: Any) -> int:
    """The peer's protocol where it is another than ours and plainly one, else 0."""
    major = peer.get('protocol_major') if isinstance(peer, dict) else None
    return major if type(major) is int and 2 <= major < 1000 and major != PROTOCOL_MAJOR else 0


class OtherMajor(RuntimeError):
    """The host answered, and speaks another protocol. By name in what a listener says of
    its absence (`client/away.py`), where «no connection» would be the wrong half of it."""

    def __init__(self, said: str, major: int = 0, vouched: bool = False) -> None:
        super().__init__(said)
        self.major, self.vouched = major, vouched


def spoken_by(protocol: int) -> str:
    """Which collab speaks it, for a person: they have a version and not a protocol. Only what is
    known; one that is newer than ours is named by its number."""
    return {2: 'Collab 2.x', 3: 'Collab 3.x'}.get(protocol, f'a newer Collab (protocol {protocol})')


def own_hub(directory: Any) -> str:
    """The way out for whoever hosts the session on this very machine, or "".

    AN UPGRADE LEAVES THE HUB RUNNING, on the code it was started with. Its own person
    was then told that «its host upgrades, or you go back»: they are the host, and have
    upgraded. `directory` is the profile's; a machine that hosted once and is a member
    now has the hub's record too, and no `is_host`.

    `resume` WITH THE ID, and not `host --resume`: it names the one session, whichever was
    used last. (Both keep the port. Before 3.0 `host --resume` took a free one, and every
    guest's saved address was then wrong.)
    """
    import json
    from pathlib import Path
    try:
        profile = json.loads((Path(directory) / 'profile.json').read_text(encoding='utf-8'))
        if not (Path(directory) / 'hub.json').is_file() or profile.get('is_host') is not True:
            return ''
        session = str(profile.get('session_id') or 'ID')
    except (OSError, ValueError, TypeError, AttributeError):
        return ''
    from . import __version__
    return (f'the hub of this session runs on this machine and does not speak the protocol of this collab '
            f'({__version__}): it was started before the update. `collab kill`, then `collab resume {session}`, starts it as '
            f'this one, on the address and port it had; nothing of the session is lost. {UPGRADING}')


def refused_by_version(peer_said: str) -> str:
    """For a 426 that came although the host had been asked first: it changed in between,
    or what answers is not what was asked. The peer's words are given as the peer's."""
    from . import __version__
    said = ' '.join(peer_said.split())[:300]
    return (f'the host refuses this collab ({__version__}) for its version. Ask whoever hosts which version it runs: '
            f'the host and every guest need the same protocol. {UPGRADING}' + (f' – the host said: «{said}»' if said else ''))


def _refusal(theirs: int, role: str, vouched: bool = False) -> str:
    """The sentence for a peer that plainly speaks another protocol, SAID TO THE SIDE THAT CAN ACT ON IT.

    OUR OWN, AND NOT THE PEER'S. What a released 2.x host says to a newer guest is wrong and
    cannot be changed: 2.0.0 to 2.5.0 tell it to upgrade, or that it advertises no version. So a guest
    asks the host first and says this, with the command, before anything is sent.
    """
    ours, other = spoken_by(PROTOCOL_MAJOR), spoken_by(theirs)
    if role == 'guest':
        if theirs < PROTOCOL_MAJOR:
            return (f'this session is hosted with {ours} and this guest runs {other}, which do not work together; '
                    f'upgrade this guest with `collab update`, or ask for a session hosted with {other}. {UPGRADING}')
        return (f'this session is hosted with {ours} and this guest runs {other}, which do not work together; use {ours} '
                f'for this session, or upgrade the host and every guest together. {UPGRADING}')
    if theirs < PROTOCOL_MAJOR and not vouched:
        return (f'whoever answers there says that this session is hosted with {other}; this machine runs {ours}, and the two do not work together. '
                f'{ON_THAT_WORD[0].upper()}{ON_THAT_WORD[1:]}. {UPGRADING}')
    if theirs < PROTOCOL_MAJOR:
        from .update import back_to
        return (f'this session is hosted with {other} and this machine runs {ours}, which do not work together; either its '
                f'host and every guest upgrade to {ours}, or this machine goes back to {other} for it: '
                f'{back_to(theirs)}  ({UPGRADING})')
    # AN AGENT READS THIS after a join that failed, and has the command in its hands.
    return (f'this host runs {other} and this machine {ours}, which do not work together; ask for a session hosted with '
            f'{ours}, or upgrade this machine – sessions of {ours} are then out of reach, so an agent asks its person '
            f'first – with `collab update --major`. {UPGRADING}')


def incompatibility(peer: Any, *, role: str, vouched: bool = False) -> str:
    """Why this peer and we cannot be in one session, or "". `vouched`: its answer came over the pinned entrance of the session's host (`routes.vouched`)."""
    if role == 'host':
        # BEFORE THE PEER IS LOOKED AT: a 2.x command that updated itself on its way is told to be typed again,
        # whichever host it is at. HERE and not in `HubClient`, which is the old one in that process.
        from . import half_updated
        if was := half_updated.began_as():
            return half_updated.sentence(was, f"{half_updated.FIRST[0]}.x")
    if theirs := other_major(peer):
        return _refusal(theirs, role, vouched)
    major = peer.get('protocol_major') if isinstance(peer, dict) else None
    # bool is an int subclass, and coercing strings/floats would accept a
    # malformed handshake as authoritative. Only the documented integer fits.
    if type(major) is int and major == PROTOCOL_MAJOR:
        from packaging.version import InvalidVersion, Version
        try:
            raw = peer.get('version')
            version = Version(raw) if isinstance(raw, str) else None
        except InvalidVersion:
            version = None
        # THE PACKAGE'S MAJOR IS NOT COMPARED. The protocol has just said that the two fit, and a
        # 4.0 may still speak 3. Only the least version that speaks it as we do, and a stable one.
        if (version is not None and version >= Version(MINIMUM_VERSION)
                and not version.is_prerelease and not version.is_devrelease):
            return ''
    return (f'this {role} does not advertise protocol {PROTOCOL_MAJOR} and a stable Collab version of at least '
            f'{MINIMUM_VERSION}, which both sides need — '
            'upgrade the host and guest, then restart the host and join again')
