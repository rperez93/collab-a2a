"""Keep route hints separate from the authority that permits credentials.

A remote host's loopback address names this machine when pasted here. A nonce
proof can be relayed from the real hub, so it cannot authorize a plaintext
connection to that address. Automatic LAN routes require an exclusive TLS
certificate; local HTTP is selected only from this user's private registry.

ONCE A MEMBER HAS THE PINNED ENTRANCE OF ITS HOST ON THE NETWORK (`pinned`), nothing of it goes to a plain address of the network again: not what a listener chooses here, and
not what a command is about to send (`compatibility.HostProof`). A plain address is then asked one public question at the most, by which port the entrance is
reached, and whoever answers falsely sends us to a certificate that does not fit.
"""
from __future__ import annotations

import contextlib
import contextvars
import ipaddress
from itertools import islice
import json
import os
import re
import ssl
import stat
import time
from urllib.parse import parse_qs, urlsplit, urlunsplit

from .atomic import discard, scratch
from .protocol import EXT_PREFIX
from .private_dirs import private_folder, private_text

# A route document contains three URLs and one small Ed25519 certificate.
# This bound also applies to corrupt local files and hostile health responses.
MAX_ROUTE_BYTES = 16 * 1024
#: What may come before that body: twice what common proxies let a header block weigh. NOT MORE: «103» sent a line at
#: a time costs a read for each, and with 64 KiB a listener paid 2.1 % of a core for a hub that did so.
HEAD_BYTES = 16 * 1024
LOCAL_DEADLINE = 0.75
#: For the pinned entrance, asked a second time where a plain address has just answered (`select`): three tries of the system's to connect.
#: Spent at that moment alone, and never while the host is away.
ENTRANCE_AGAIN = 4.0
PUBLIC_DEADLINE = 5.0
MAX_REGISTRY_ENTRIES = 1024


def secure_local(value):
    """Authenticated metadata may name numeric loopback, private LAN or ULA TLS.

    DNS and arbitrary public addresses are not automatic local candidates.
    Keeping this numeric also avoids DNS rebinding changing the meaning of a
    local hint between its health probe and the credential-bearing connection.
    """
    candidate = url(value)
    if not candidate.startswith("https://"):
        return ""
    try:
        address = ipaddress.ip_address(urlsplit(candidate).hostname)
        address = getattr(address, "ipv4_mapped", None) or address
        networks = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
        if address.is_loopback or any(address in ipaddress.ip_network(network) for network in networks):
            return candidate
    except ValueError:
        pass
    return ""


def pin_of(pem):
    """How a link names a certificate: the SHA-256 of it whole, 43 characters that no shell and no address bar takes for anything else."""
    import base64
    import hashlib
    try:
        return base64.urlsafe_b64encode(hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).digest()).rstrip(b"=").decode()
    except (ValueError, TypeError, AttributeError):
        return ""


def fetch_pinned(address, pin, *, timeout=PUBLIC_DEADLINE):
    """The certificate that `address` shows, if it is the one that the link names; else ValueError. NOTHING OF OURS IS SENT but the handshake, and what is
    given back is then the only certificate trusted there: every later connection has to hold its key (`tls_context`)."""
    import socket
    parsed = urlsplit(address)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE             # judged below, by the pin and by nothing else
    until = time.monotonic() + timeout
    try:
        with socket.create_connection((parsed.hostname, parsed.port or 443), timeout=timeout) as raw:
            raw.settimeout(max(0.1, until - time.monotonic()))
            with context.wrap_socket(raw, server_hostname=None) as secure:
                shown = secure.getpeercert(binary_form=True) or b""
    except (OSError, ValueError) as exc:
        raise ValueError(f"the host's protected entrance at {address} cannot be reached ({type(exc).__name__}); nothing was sent. Its machine may be off, or a "
                         "firewall in between may not let that port through") from exc
    pem = ssl.DER_cert_to_PEM_cert(shown)
    if pin_of(pem) != pin:
        raise ValueError(f"whoever answers at {address} is not the host that this link names: its certificate is another one. Nothing was sent. Ask the "
                         "host's person, by another way than that address, for the link as it is now (`collab url --pinned` there)")
    tls_context(pem)
    return pem


def holds_a_pin(directory):
    """`pinned`, of whoever has a membership's folder and not its profile: asked for each connection (`client/host_term.known`)."""
    from pathlib import Path
    return bool(directory) and pinned(load(_Folder(Path(directory))))


def certificate_kept(directory):
    """The one that is held for the membership in that folder, "" for none."""
    from pathlib import Path
    return load(_Folder(Path(directory))).get("local_certificate", "")


def _host_port(address, port):
    host = urlsplit(address).hostname or ""
    return url(f"https://{'[' + host + ']' if ':' in host else host}:{port}")


def pinned(state):
    """Does this member hold the certificate of an entrance ON THE NETWORK? Not where its hub listens on its own machine alone, whose entrance is loopback there and is
    nobody's here: such a host is reached by a tunnel, or by somebody's own forwarded port, and that member goes on as it did."""
    from .peers import is_loopback
    secure = state.get("secure_local_url")
    return bool((state.get("local_certificate") or state.get("entrance_pin")) and (state.get("entrance_url") or state.get("entrance_open") or secure and not is_loopback(secure)))


def entrances(state, *addresses):
    """Where that entrance may be, the likeliest first: where it was last, where the host says it is, and at its port beside each address of the host's we know.
    WRONG ONES COST A TRY AND NO MORE, since each is asked with the one certificate."""
    from .peers import is_loopback
    secure = state.get("secure_local_url") or ""
    ports = [one for one in (state.get("entrance_port"), *((urlsplit(at).port or 443) for at in (state.get("entrance_url"), secure) if at)) if one]
    found = [state.get("entrance_url"), *([secure] if secure and not is_loopback(secure) else [])]
    for address in (*addresses, state.get("original_user_url")):
        if address and address.startswith("http://") and not is_loopback(address):
            found += [_host_port(address, port) for port in ports]
    return [one for one in dict.fromkeys(found) if one]


def url(value):
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) <= 32 for c in value):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.hostname \
                or parsed.username is not None or parsed.password is not None \
                or parsed.query or parsed.fragment:
            return ""
        port = parsed.port
        if port is not None and not 0 < port < 65536:
            return ""
        host = parsed.hostname.lower()
        if ":" in host:
            host = f"[{host}]"
        if port is not None and (parsed.scheme, port) not in (("http", 80), ("https", 443)):
            host += f":{port}"
        return urlunsplit((parsed.scheme, host, parsed.path.rstrip("/"), "", ""))
    except ValueError:
        return ""


def _one_certificate(pem):
    return isinstance(pem, str) and len(pem) <= 8192 and re.fullmatch(
        r"-----BEGIN CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]+\r?\n-----END CERTIFICATE-----\s*", pem) is not None


def tls_context(pem):
    """Trust one supplied certificate, without importing the system CA roots."""
    if not _one_certificate(pem):
        raise ValueError("the local route needs exactly one certificate")
    # A CA bundle would silently widen authority to unrelated servers. The
    # full-match above accepts one PEM object, and this context starts empty.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cadata=pem)
    return context


#: The public CA roots as httpx loads them, once a process.
_PUBLIC_TRUST = []


def shared_trust(verify=True):
    """`verify` for a client this process makes: the one public trust store for
    the default, and anything else – a pinned certificate – as it is.

    httpx loads every CA root anew for each client: 0.66 MiB and 3.6 ms of CPU
    measured, on a plain `http://` address too. The daemon makes one for each
    capability round, feed pass and outbox send, and the pieces they leave
    behind were most of what its memory grew by in its first minutes. A
    context may be shared between clients and threads; it is only read.
    """
    if verify is not True:
        return verify
    if not _PUBLIC_TRUST:
        import httpx
        _PUBLIC_TRUST.append(httpx.create_ssl_context())
    return _PUBLIC_TRUST[0]


def hints(raw):
    """Read an expected session id, never destination/certificate authority.

    Query parameters are outside the visible URL authority. Pairing an
    attacker-chosen destination with its own certificate only authenticates
    the attacker. The first join must use the original visible URL or the
    private same-machine registry; only its authenticated response supplies
    local TLS metadata for subsequent traffic.
    """
    if len(raw) > MAX_ROUTE_BYTES:
        raise ValueError("join link is too long")
    try:
        parsed = urlsplit(raw if "://" in raw else "https://" + raw)
        query = parse_qs(parsed.query, max_num_fields=16)
        sid = query.get("collab_session", [""])[0]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", sid):
            return {}
        return {"session_id": sid}
    except ValueError:
        return {}


def load(profile):
    """What is kept of the ways to this session's hub, `routes.json`, PUT RIGHT BY WHAT IS KEPT A SECOND TIME of the host's protected entrance (`host_term.entrance`). That file
    deleted, cut off or without its certificate read as «never had an entrance», and the member's token and words went to the plain address. `entrance_pin`
    then stands for the certificate, which is fetched by it (`_entrance`, `options`)."""
    state, directory = _loaded(profile), getattr(profile, "dir", None)
    from .client import host_term
    if directory is None or not (kept := host_term.entrance(directory)):
        return state
    pem = state.get("local_certificate", "")
    if _one_certificate(pem) and pinned(state):
        return state
    if _one_certificate(pem) and pin_of(pem) == kept["pin"]:
        return {**state, "entrance_open": True, "entrance_port": kept["port"]}       # held, and not known of what: a member from before, whose host has said it by now
    original = state.get("original_user_url") or url(kept["joined_by"]) or url(getattr(profile, "url", ""))
    secure = [one for one in (state.get("entrance_url"), url(kept["at"])) if one and one.startswith("https://")]
    return {**dict.fromkeys(("public_url", "local_url", "secure_local_url", "entrance_url"), ""), "session_id": getattr(profile, "session_id", ""), **state,
            "original_user_url": original, "local_certificate": "", "entrance_url": secure[0] if secure else "",
            "entrance_open": True, "entrance_port": kept["port"], "entrance_pin": kept["pin"]}


def _loaded(profile):
    # Partial profiles used by local callers have no private route namespace.
    # Do not invent one from cwd or another agent's selected global state.
    directory = getattr(profile, "dir", None)
    if directory is None:
        return {}
    try:
        fd = os.open(directory / "routes.json", os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return {}
            raw = stream.read(MAX_ROUTE_BYTES + 1)
        data = json.loads(raw) if len(raw) <= MAX_ROUTE_BYTES else {}
        if not isinstance(data, dict) or data.get("session_id") != profile.session_id:
            return {}
        normalized = {"session_id": profile.session_id}
        for name in ("original_user_url", "public_url", "local_url", "secure_local_url"):
            normalized[name] = url(data.get(name))
        normalized["secure_local_url"] = secure_local(data.get("secure_local_url"))
        pem = data.get("local_certificate")
        normalized["local_certificate"] = pem if isinstance(pem, str) and len(pem) <= 8192 else ""
        entrance = url(data.get("entrance_url"))
        normalized["entrance_url"] = entrance if entrance.startswith("https://") else ""
        normalized["entrance_open"] = data.get("entrance_open") is True
        port = data.get("entrance_port")
        normalized["entrance_port"] = port if type(port) is int and 0 < port < 65536 else 0
        normalized.update(_standby(data))
        return normalized if normalized["original_user_url"] else {}
    except (OSError, ValueError, RecursionError, AttributeError, TypeError):
        return {}


def _standby(metadata):
    """Where the hub said the session would go in a handoff, and until when that
    holds; {} for neither. Absent from the hub's answer, it is forgotten."""
    where, until = url(metadata.get("standby_url")), metadata.get("standby_until")
    if not where or type(until) is not int or not 0 < until < 2 ** 40:
        return {}
    return {"standby_url": where, "standby_until": until}


def remember(profile, metadata, *, original_url=None, expected=None, entrance=None):
    """Adopt only a current response; preserve the original user's authority. `entrance`: (address, certificate) where one was reached and fits, which is our own
    word and none of the host's.

    A PIN IS NEVER LET GO BY AN ANSWER WITHOUT ONE: a host whose entrance does not come up says none, and its member would be back at the plain address."""
    if expected is not None and expected != (profile.url, profile.token):
        return False
    if not isinstance(metadata, dict) or metadata.get("session_id") != profile.session_id:
        return False
    prior = load(profile)
    original = url(prior.get("original_user_url") or original_url or "")
    if not original:
        return False
    saved = {"session_id": profile.session_id, "original_user_url": original}
    for name in ("local_url", "secure_local_url", "public_url"):
        saved[name] = url(metadata.get(name))
    saved.update(_standby(metadata))
    pem = metadata.get("local_certificate", "")
    try:
        tls_context(pem)
        saved["secure_local_url"] = secure_local(saved["secure_local_url"])
        if not saved["secure_local_url"]:
            raise ValueError("not a TLS route")
        saved["local_certificate"] = pem
    except (ValueError, ssl.SSLError):
        saved["secure_local_url"], saved["local_certificate"] = "", ""
    port = metadata.get("entrance_port")
    saved["entrance_open"] = metadata.get("entrance_open") is True and type(port) is int and 0 < port < 65536
    saved["entrance_port"] = port if saved["entrance_open"] else 0
    if saved["entrance_open"] and not saved["local_certificate"]:
        # AT AN ADDRESS THAT IS NO PRIVATE RANGE'S, a public one or that of an overlay network (100.64.0.0/10): not followed on the host's word, but the entrance beside the
        # address that our own person joined by is no address of the host's choosing. Its certificate was thrown away, and such a member stayed in the clear.
        with contextlib.suppress(ValueError, ssl.SSLError):
            tls_context(pem)
            saved["local_certificate"] = pem
        saved["entrance_open"] = bool(saved["local_certificate"])
    if not saved["local_certificate"] and (url(profile.url) == prior.get("secure_local_url") or pinned(prior)):
        for name in ("secure_local_url", "local_certificate", "entrance_open", "entrance_port"):
            saved[name] = prior[name]
    saved["entrance_url"] = prior.get("entrance_url", "") if saved["local_certificate"] else ""
    if entrance is not None:
        saved["entrance_url"], saved["local_certificate"] = url(entrance[0]), entrance[1]
    _keep_twice(profile, saved)
    if saved == prior:
        return False
    private_folder(profile.dir)
    destination = profile.dir / "routes.json"
    temporary = scratch(destination)
    try:
        private_text(temporary, json.dumps(saved))
        temporary.replace(destination)
    finally:
        discard(temporary)
    return True


def _keep_twice(profile, saved):
    """The entrance on the network beside the host's key too (`load`)."""
    if pinned(saved) and (pin := pin_of(saved["local_certificate"])):
        from .client import host_term
        port = saved["entrance_port"] or next(((urlsplit(one).port or 443) for one in (saved["entrance_url"], saved["secure_local_url"]) if one), 0)
        host_term.keep_entrance(profile.dir, port, pin, at=saved["entrance_url"], joined_by=saved["original_user_url"])


def options(profile):
    """CLI and daemon must authenticate the same selected TLS route."""
    state = load(profile)
    if url(profile.url) and (url(profile.url) in (state.get("secure_local_url"), state.get("entrance_url")) or pinned(state) and url(profile.url) in entrances(state)):
        return {"verify": _trust(state, url(profile.url))}
    return {}


def vouched(profile):
    """Is this profile's address the pinned entrance of its host, so that what answers there is the host's word? Of its own certificate, and of no public one: a name can pass to somebody else."""
    return "verify" in options(profile)


def _trust(state, address):
    """The context for the entrance at `address`. NOT AN ERROR WHERE NOTHING IS KEPT TO TRUST: one that trusts nobody, so that the connection fails, nothing is sent, and a person
    reads why; a command ended in a traceback."""
    try:
        return tls_context(state.get("local_certificate") or fetch_pinned(address, state.get("entrance_pin"), timeout=LOCAL_DEADLINE * 2))
    except (ValueError, ssl.SSLError):
        nobody = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        nobody.check_hostname = False
        return nobody


#: The folders of memberships whose listener has begun and not yet chosen by which address it goes. NOTHING CARRIES A TOKEN TO A PLAIN ADDRESS OF THE NETWORK FOR ONE OF THEM: what a listener does
#: beside its feed went to the saved address while the choice was being made, two tokens and three in two starts of four after an update.
CHOOSING = set()
STILL_CHOOSING = "the listener has just begun and is still finding out by which address this session's host is reached; nothing was sent"


def still_choosing(directory, address):
    from .compatibility import in_the_open
    return bool(directory) and str(directory) in CHOOSING and in_the_open(address)


def go_in(directory, told=False):
    """(address, what to trust there) of the pinned entrance of the membership in `directory`, for a request about to go to its plain address; None where it does not answer.
    `told`: as in `_entrance`. KEPT IN THE PROFILE, so that the next command goes there at once and whatever reads for the dashboard too: those only ever read where it says."""
    from .config import SessionProfile
    from .compatibility import in_the_open
    profile = SessionProfile.load_from(directory) or _Folder(directory)
    if not (found := _synchronous(lambda: _entrance(profile, load(profile), ENTRANCE_AGAIN / 2, told=told))):
        return None
    if in_the_open(profile.url):
        profile.url = found
        with contextlib.suppress(OSError, ValueError):
            profile.save(make_current=False)
    return found, _trust(load(profile), found)


def generation(profile):
    """WITH WHETHER THE ENTRANCE IS KNOWN: a member that learnt of it while its feed was open at the plain address kept that feed, and the others' words came in the clear."""
    state = load(profile)
    return (profile.url, profile.token, state.get("secure_local_url"), state.get("local_certificate"), pinned(state))


def private_records(session_id=""):
    """A shared registry can describe peers but cannot authorize plaintext auth.

    Machine/user labels are public and forgeable. The authorization is the
    private directory and record ownership, checked before bounded reads; a
    custom group-writable registry is discovery-only for this feature.
    """
    from . import peers
    if not hasattr(os, "getuid"):
        return []
    directory = peers.peers_dir()
    directory_fd = None
    try:
        directory_fd = os.open(directory, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
            | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
        info = os.fstat(directory_fd)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            return []
        found = []
        # Glob may collect directory entries before filtering, and a cap on
        # matching .json names does nothing against millions of other names.
        # Bound the streaming iterator BEFORE suffix filtering, with no
        # lookahead entry. The checked directory fd also keeps subsequent
        # record opens anchored if the path is substituted during discovery.
        with os.scandir(directory_fd) as entries:
            for entry in islice(entries, MAX_REGISTRY_ENTRIES):
                if not entry.name.endswith(".json"):
                    continue
                try:
                    fd = os.open(entry.name, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0),
                                 dir_fd=directory_fd)
                    with os.fdopen(fd, "rb") as stream:
                        info = os.fstat(stream.fileno())
                        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
                            continue
                        raw = stream.read(MAX_ROUTE_BYTES + 1)
                    if len(raw) > MAX_ROUTE_BYTES:
                        continue
                    data = json.loads(raw)
                    if not isinstance(data, dict) or session_id and data.get("session_id") != session_id:
                        continue
                    peer = peers.Peer(**{k: v for k, v in data.items() if k in peers.Peer.__dataclass_fields__})
                    if peer.alive:
                        found.append(peer)
                except (OSError, ValueError, TypeError, RecursionError, OverflowError):
                    continue
        return found
    except OSError:
        return []
    finally:
        if directory_fd is not None:
            os.close(directory_fd)


def trusted_local(session_id, *, invite=None):
    """Use only an unambiguous host record in the private machine registry."""
    from . import peers
    here, user = peers.machine_id(), peers.current_user()
    matches = [p for p in private_records(session_id)
               if p.role == "host" and p.machine_id == here and p.user == user
               and (invite is None or p.invite == invite) and peers.is_loopback(p.local_url)]
    addresses = {url(p.local_url) for p in matches}
    return addresses.pop() if len(addresses) == 1 else ""


def join_route(raw, original, invite):
    """Select before POST /join; an uncertain POST is never retried elsewhere."""
    from . import peers
    advertised = hints(raw)
    sid = advertised.get("session_id", "")
    here, user = peers.machine_id(), peers.current_user()
    records = [p for p in private_records(sid)
               if p.role == "host" and p.machine_id == here and p.user == user
               and p.invite == invite and peers.is_loopback(p.local_url)
               and (sid or url(p.url) == url(original))]
    choices = {(p.session_id, url(p.local_url)) for p in records}
    local = next(iter(choices)) if len(choices) == 1 else None
    if not local and not advertised:
        return original, advertised
    async def choose():
        if local and await healthy(local[1], local[0]):
            return local[1]
        expected = sid or (local[0] if local else "")
        if expected and not await healthy(original, expected, timeout=PUBLIC_DEADLINE):
            raise ValueError("no reachable route serves the invited session; no invite was submitted")
        return original
    # The CLI is synchronous. If an embedding caller already has an event
    # loop, run the bounded probe in a separate loop rather than nesting it.
    return _synchronous(choose), advertised


def _synchronous(operation):
    import asyncio
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(operation())
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(lambda: asyncio.run(operation())).result()


def after_join(profile):
    """The successful original join response can now authorize a local route. FOR ONE THAT JOINED BY A PLAIN ADDRESS OF THE NETWORK the pinned entrance is looked
    for here: from now on nothing of it goes to that address, and what a join does next carries its token."""
    state = load(profile)

    async def choose():
        return await _preferred_local(profile, state) or (await _entrance(profile, state, ENTRANCE_AGAIN) if pinned(state) else "")
    return _synchronous(choose)


def by_the_entrance(folders, original):
    """(address, certificate) of the pinned entrance by which somebody who was a member before can join, where the link names a plain address of the same host:
    `folders`, those of the memberships it may be for. None where there is none, or where none answers."""
    for folder in folders:
        profile = _Folder(folder)
        state = load(profile)
        if pinned(state) and (found := _synchronous(lambda: _entrance(profile, state, ENTRANCE_AGAIN, original))):
            return found, load(profile)["local_certificate"]
    return None


class _Folder:
    """As much of a profile as the routes read, of a membership whose profile may be gone."""
    url = token = ""

    def __init__(self, where):
        self.dir = where
        self.session_id = (where.parent if where.name.startswith("before-") else where).name


def for_a_newcomer(profile):
    """An address of this session that a participant with nothing saved yet can join by, or "". AT THE PINNED ENTRANCE ON THE NETWORK, where we have one: with
    `newcomers_pin`, which goes into its link, so that its invite does not cross the network in the clear.

    NOT THE ONE WE ARE SERVED AT: a listener on the host's own computer moves to the hub's local address,
    whose certificate is pinned in OUR sidecar. So the
    public address, or the one our own person joined with – each asked first whether it serves this session.
    As in `select`, plain HTTP is trusted only where that person typed it, and the two share one budget."""
    state = load(profile)
    original = state.get("original_user_url") or url(profile.url)
    public = state.get("public_url") or ""
    viable = [one for one in dict.fromkeys((public if public.startswith("https://") else "", original)) if one]

    async def choose():
        if pinned(state):
            if (found := await _entrance(profile, state, PUBLIC_DEADLINE)):
                return found
            viable[:] = [one for one in viable if one.startswith("https://")]
        for candidate in viable:
            if await healthy(candidate, profile.session_id, timeout=PUBLIC_DEADLINE / len(viable)):
                return candidate
        return ""
    return _synchronous(choose)


def newcomers_pin(profile, address):
    """The pin for that address, "" where a public certificate vouches for it."""
    state = load(profile)
    return pin_of(state["local_certificate"]) or state.get("entrance_pin", "") if pinned(state) and url(address) in entrances(state, address) else ""


def for_resume(profile):
    """Resume uses the same pinned route selection as a running listener."""
    return _synchronous(lambda: select(profile))


def _count(client, most):
    """End a client's exchange once it has READ `most` bytes, on whatever connection and through whatever proxy.

    EVERY BYTE, and not the body alone: httpcore reads interim answers for as long as they come, so a peer that sends
    «103» without an end never reaches a body, and kept up to a whole core for the whole deadline, each time it was
    asked. The backend is httpcore's own part with no public way to it from httpx: where it is not found, the
    deadline alone bounds the check, as before."""
    import httpcore
    left = [most]

    class Counted(httpcore.AsyncNetworkStream):
        def __init__(self, stream):
            self.stream = stream

        async def read(self, max_bytes, timeout=None):
            data = await self.stream.read(max_bytes, timeout)
            left[0] -= len(data)
            if left[0] < 0:
                raise httpcore.ReadError("the route check was answered at too great a length")
            return data

        async def write(self, buffer, timeout=None):
            await self.stream.write(buffer, timeout)

        async def aclose(self):
            await self.stream.aclose()

        async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
            return Counted(await self.stream.start_tls(ssl_context, server_hostname, timeout))

        def get_extra_info(self, info):
            return self.stream.get_extra_info(info)

    class Backend(httpcore.AsyncNetworkBackend):
        def __init__(self, inner):
            self.inner = inner

        async def connect_tcp(self, *args, **kwargs):
            return Counted(await self.inner.connect_tcp(*args, **kwargs))

        async def connect_unix_socket(self, *args, **kwargs):
            return Counted(await self.inner.connect_unix_socket(*args, **kwargs))

        async def sleep(self, seconds):
            await self.inner.sleep(seconds)

    for transport in (getattr(client, "_transport", None), *getattr(client, "_mounts", {}).values()):
        pool = getattr(transport, "_pool", None)
        if (inner := getattr(pool, "_network_backend", None)) is not None:
            pool._network_backend = Backend(inner)


#: What each address came to that was NOT chosen, "" for silence, for whoever put a list here before it asked `select`.
#: A choice says only that none was the session's hub, and a person was told «no connection» of an address where
#: another session's hub answers. It changes nothing in the choice.
HEARD: contextvars.ContextVar[list | None] = contextvars.ContextVar("collab_routes_heard", default=None)


def _heard(how=""):
    """Note it and say no: `another_session`, `unreadable`, `says_moved`, `too_often`, or "" for one that gave no answer of a host's."""
    if (said := HEARD.get()) is not None:
        said.append(how)
    return False


def worst(heard):
    """What to tell a person of all of them. ONE STALE ADDRESS DOES NOT SPEAK FOR THE REST: another program on an old
    port was taken for the session's fate while its real address had merely not answered in time. So nothing is said
    unless every address answered, and of answers that differ only that they were of no use. But where one SAYS THAT
    THE SESSION HAS MOVED, that is told whoever else is silent, as what it says: this check proves nobody, and any
    program that knows the session's id can say it."""
    if "too_often" in heard:
        # BEFORE THE OTHERS: this one was asked for a proof, named the session, and refused for the number of questions alone. The former host beside
        # it says «moved» all the while, and a person was told to ask for a link that is not needed.
        return "too_often"
    if "says_moved" in heard:
        return "says_moved"
    if "entrance" in heard:
        return "entrance"               # the host is there, and the one way that is left to it is shut
    if not heard or "" in heard:
        return ""
    return "another_session" if set(heard) == {"another_session"} else "unreadable"


async def healthy(candidate, session_id, *, verify=True, timeout=LOCAL_DEADLINE, says=None):
    """Probe without credentials; TLS authenticates the channel before health. `says`: a list that takes the whole answer of one that is healthy."""
    import asyncio
    import httpx
    from . import peers
    from .compatibility import request_headers
    async def read():
        # As whoever then uses it goes there: `HubClient`.
        async with httpx.AsyncClient(verify=shared_trust(verify), timeout=timeout, trust_env=not peers.is_loopback(candidate),
                limits=httpx.Limits(max_connections=8, max_keepalive_connections=2)) as client:
            _count(client, MAX_ROUTE_BYTES + HEAD_BYTES)
            async with client.stream("GET", candidate + EXT_PREFIX + "/health",
                    headers=request_headers(extra={"Accept-Encoding": "identity"}),
                    follow_redirects=False) as response:
                if response.status_code != 200:
                    # A TUNNEL'S OWN «nothing there» is a 404 or a 502, and is no answer of a host's. NEVER «REFUSED»: this
                    # check names nobody, so a 401 turns a stranger away – a sign-in wall, a proxy – and not this
                    # participant. That only the feed can hear, which carries the token (`away.answered`).
                    return _heard("unreadable" if response.status_code in (401, 403, 426) else "")
                if response.headers.get("content-encoding", "identity") != "identity":
                    return _heard("unreadable")
                data = bytearray()
                async for chunk in response.aiter_raw():
                    if len(data) + len(chunk) > MAX_ROUTE_BYTES:
                        return _heard("unreadable")
                    data.extend(chunk)
                try:
                    value = json.loads(data)
                except (ValueError, RecursionError):
                    return _heard("unreadable")         # the page of whatever stands in between, as a rule
                said = value.get("session_id") if isinstance(value, dict) else None
                if not isinstance(value, dict) or said != session_id:
                    return _heard("another_session" if isinstance(said, str) and said else "unreadable")
                # A host that has handed the session over still answers for it,
                # and every read; a daemon that took it for healthy stayed
                # there, reading a session nobody writes any more (H6.6).
                if value.get("authority") == "relinquished":
                    return _heard("says_moved")
                if says is not None:
                    says.append(value)
                return True
    try:
        return await asyncio.wait_for(read(), timeout)
    except (httpx.HTTPError, asyncio.TimeoutError, ValueError, RecursionError, ssl.SSLError):
        return _heard()


def _own_hub(profile):
    """Where the hub that this participant hosts itself listens now, or "".

    BY ITS OWN RECORD, in the session's folder beside the token. The registry's is believed for a loopback address alone, and a
    hub bound to an address of the network has none: started again without `--port` it was on another port, and its host's own
    listener said «reconnecting» for as long as that hub ran, while the commands beside it worked. ONLY WHILE THAT PROCESS RUNS, by
    number, start and boot: a folder copied to another machine names no hub there, and its token goes nowhere by it."""
    if not getattr(profile, "is_host", False):
        return ""
    from .server.session import HubConfig, hub_listens
    cfg = HubConfig.load(profile.session_id, profile.home)
    try:
        # NOT WHILE IT STARTS, as in `Daemon._announce_locally`: the port on record is then anybody's to take.
        if cfg is None or not cfg.hub_stamp().alive() or cfg.ready_stamp and not hub_listens(cfg):
            return ""
        return url(cfg.local_url)
    except (TypeError, ValueError, AttributeError):         # a damaged record names no hub
        return ""


async def _preferred_local(profile, state):
    # One 750ms budget for ALL local candidates, not 750ms per address.
    import asyncio
    deadline = asyncio.get_running_loop().time() + LOCAL_DEADLINE
    local = trusted_local(profile.session_id) or _own_hub(profile)
    remaining = deadline - asyncio.get_running_loop().time()
    if local and remaining > 0 and await healthy(local, profile.session_id, timeout=remaining):
        return local
    secure = state.get("entrance_url") or state.get("secure_local_url")
    remaining = deadline - asyncio.get_running_loop().time()
    if secure and remaining > 0:
        try:
            context = tls_context(state.get("local_certificate"))
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                _heard()
            elif await healthy(secure, profile.session_id, verify=context, timeout=remaining):
                return secure
        except (ValueError, ssl.SSLError):
            _heard()                            # not asked at all
    elif secure:
        _heard()
    return ""


async def select(profile):
    """Spend at most 750 ms on local probes, then 5 s on all public fallbacks; and up to some 5 s more to find the pinned entrance, where the host is there. A member
    that holds one is never given a plain address of the network, whatever else fails."""
    import asyncio

    from .peers import is_loopback
    state = load(profile)
    if not state:
        # A legacy profile still knows its session id. A reused port must not
        # receive its bearer merely because there is no newer route sidecar.
        candidate = url(profile.url)
        if candidate and await healthy(candidate, profile.session_id, timeout=PUBLIC_DEADLINE):
            if await _signs_an_entrance(profile, candidate):
                return await _entrance(profile, load(profile), ENTRANCE_AGAIN, told=True)
            return profile.url
        return ""
    fixed = pinned(state)
    local = await _preferred_local(profile, state)
    if local:
        return local
    # A discovered plaintext URL never inherits the original user's trust.
    # The public fallback can be changed by the authenticated hub only when it
    # remains HTTPS; the original explicit URL retains legacy HTTP behavior.
    candidates = [state.get("public_url"), state.get("original_user_url")]
    seen = set()
    viable = []
    for candidate in candidates:
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        if candidate != state.get("original_user_url") and not candidate.startswith("https://"):
            continue
        if fixed and (candidate.startswith("http://") and not is_loopback(candidate) or candidate in entrances(state)):
            continue                            # asked below, and for one thing: by which port the entrance is reached
        viable.append(candidate)
    deadline = asyncio.get_running_loop().time() + PUBLIC_DEADLINE
    for index, candidate in enumerate(viable):
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            _heard()                            # no time left to ask this one
            break
        # Share the finite public budget so a silent new address cannot use
        # it all before the original explicit URL gets a chance to recover.
        timeout = remaining / (len(viable) - index)
        if await healthy(candidate, profile.session_id, timeout=timeout):
            if await _signs_an_entrance(profile, candidate):
                return await _entrance(profile, load(profile), ENTRANCE_AGAIN, told=True)
            return candidate
    if fixed and (found := await _entrance(profile, state, ENTRANCE_AGAIN)):
        return found
    return await _successor(profile, state, tried=seen)


async def _signs_an_entrance(profile, address):
    """Does the host at this plain address of the network SIGN that it has a protected entrance? It is written down then (`HostProof`), before our token goes to the plain address
    once more. A MEMBER FROM BEFORE did not know of what the certificate was that it held, or held none. BY THE SIGNATURE AND NOT BY `/health`: whoever answered there once
    and named any port had the member hold a plain address for one it must not go to, and it was out for good when the true host was back."""
    import asyncio
    import httpx

    from .client import host_term
    from .compatibility import check_host, in_the_open
    directory = getattr(profile, "dir", None)
    if directory is None or not in_the_open(address):
        return False
    with contextlib.suppress(httpx.HTTPError, asyncio.TimeoutError, OSError, RuntimeError, ValueError):
        async with httpx.AsyncClient(timeout=LOCAL_DEADLINE * 4, verify=shared_trust(), limits=httpx.Limits(max_connections=2, max_keepalive_connections=1)) as client:
            _count(client, MAX_ROUTE_BYTES * 4 + HEAD_BYTES)
            await asyncio.wait_for(check_host(client, address, profile.session_id, host_term.known(directory), token=profile.token or ""), LOCAL_DEADLINE * 4)
    return holds_a_pin(directory)


async def _opens(address, seconds):
    """Does anybody take a connection there within `seconds`? Not a word is said on it."""
    import asyncio
    parsed = urlsplit(address)
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(parsed.hostname, parsed.port or 443), seconds)
    except (OSError, asyncio.TimeoutError, ValueError):
        return False
    writer.close()
    return True


async def _entrance(profile, state, seconds, *addresses, told=False):
    """Where the pinned entrance answers for this session now, "" for nowhere; kept, so that the commands go there too.

    A PLAIN ADDRESS IS ASKED FIRST, AND ONLY FOR THE PORT: that it answers says that the network is there, and what it says of the port is tried with our one
    certificate. A host that was started again after an update had its entrance on another port, and its members had nowhere to go; and after a cut the link
    came back while the entrance had just had its 750 ms. Where no plain address answers the host is away, and `seconds` are not spent.

    BUT NOT WHERE THE ENTRANCE THAT IS KNOWN TAKES A CONNECTION: then somebody is there, and it is asked for the rest of the time. It is knocked at beside the plain
    question and for as long, so that a host that is off costs what it did. A dashboard's reader hears of the entrance too, and from then on each command of a member
    whose host took 0.6 s to answer was refused.

    `told`: THE HOST HAS THIS MOMENT ANSWERED AT ITS PLAIN ADDRESS, and as a rule signed by which port to come. Nothing is asked there again: a second answer that took
    longer than half a second was «the host is away», and a member's first command after an update was refused beside an entrance that nobody had tried."""
    import asyncio

    from .peers import is_loopback
    pem, pin, context = state.get("local_certificate"), state.get("entrance_pin"), None
    try:
        context = tls_context(pem) if pem or not pin else None
    except (ValueError, ssl.SSLError):
        return ""
    plain = [one for one in dict.fromkeys((*addresses, state.get("original_user_url"))) if one and one.startswith("http://") and not is_loopback(one)]
    until, wanted, there, seen = asyncio.get_running_loop().time() + seconds, [], told or not plain, told
    knocks = [] if there else [asyncio.create_task(_opens(one, seconds / 4)) for one in entrances(state, *addresses)]
    for address in () if told else plain:
        says = []
        if await healthy(address, profile.session_id, timeout=seconds / 4, says=says):
            there, seen, port = True, True, says[0].get("entrance")
            if type(port) is int and 0 < port < 65536:
                wanted.append(_host_port(address, port))
    there = there or any(await asyncio.gather(*knocks))
    for knock in knocks:
        knock.cancel()                          # none, where nobody had answered at the plain address
    wanted = list(dict.fromkeys((*wanted, *entrances(state, *addresses))))
    while there and wanted and (left := until - asyncio.get_running_loop().time()) > 0:
        for one in wanted:
            # ALL THAT IS LEFT, where there is one to ask and not another to keep it for: an entrance that took 2 s to answer let the commands in and never the listener.
            most = max(0.1, min(left, seconds / 2) if len(wanted) > 1 else left)
            if pin and not pem:
                with contextlib.suppress(ValueError, ssl.SSLError):
                    pem = await asyncio.to_thread(fetch_pinned, one, pin, timeout=most)
                    context = tls_context(pem)
            if context is not None and await healthy(one, profile.session_id, verify=context, timeout=most):
                if one != state.get("entrance_url") or not state.get("local_certificate"):
                    remember(profile, {**state, "session_id": profile.session_id}, original_url=state.get("original_user_url"), entrance=(one, pem))
                return one
        await asyncio.sleep(0.25)
    # «THE HOST'S MACHINE IS THERE» is known where its plain port answered. A member of the pinned link has no plain address to ask, and was told so of a machine that was off.
    _heard("entrance" if seen else "")
    return ""


async def _successor(profile, state, tried=()):
    """The standby's address, or the one the profile names, if the session is
    served there NOW; else "".

    THE PROFILE'S TOO: on the machine that handed the session over it is where
    its hub saw the new host (`host_role.retire`), and nothing else here says
    it. routes.json there is still the former hub's own, so a daemon started
    after the standby's day was over asked every address but the right one.

    THE LAST RESORT, and never on being reachable alone (H6.4). A standby that
    has not taken the session over answers 503. One that says it has must prove
    a term the host known here handed on (`collab.succession`), and the token
    leaves only after that. A profile with no host's key kept has nothing to
    check it by, and needs a fresh link."""
    from .client import host_term
    known, wanted = host_term.known(getattr(profile, "dir", None)), []
    if state.get("standby_url") and state["standby_until"] > time.time():
        wanted.append(state["standby_url"])
    if url(profile.url) not in ("", *tried, *wanted):
        wanted.append(url(profile.url))
    for where in wanted:
        proved, how = await _asked_at(where, profile.session_id, known, profile.token or "", PUBLIC_DEADLINE)
        # ABOVE 1, not above the one known: a command may have kept the new term
        # before the daemon that asks here has been served at the new address.
        if proved is not None and proved > 1:
            return where
        _heard(how)                             # a standby that does not hold the session, as a rule
    return ""


def proved_at(where, session_id, known, *, timeout):
    """The term, with its key, that a host at `where` proves to somebody who
    keeps `known`; None for no answer, no proof or nothing to check it by. No
    credential is sent."""
    return _synchronous(lambda: _proved_at(where, session_id, known, "", timeout))


async def _proved_at(where, session_id, known, token, timeout):
    return (await _asked_at(where, session_id, known, token, timeout))[0]


async def _asked_at(where, session_id, known, token, timeout):
    """(the term that a host at `where` proves or None, what to say of it where it proves none: `_heard`)."""
    import asyncio
    import httpx
    from .compatibility import ASKED_TOO_OFTEN, check_host
    from .peers import is_loopback
    if not known or not (where.startswith("https://") or is_loopback(where)):
        return None, ""
    try:
        async with httpx.AsyncClient(timeout=timeout, verify=shared_trust(), limits=httpx.Limits(
                max_connections=2, max_keepalive_connections=1)) as client:
            return await asyncio.wait_for(check_host(client, where, session_id, known, token=token), timeout), ""
    except (httpx.HTTPError, asyncio.TimeoutError, OSError, RuntimeError, ValueError) as exc:
        return None, "too_often" if str(exc).startswith(ASKED_TOO_OFTEN) else ""
