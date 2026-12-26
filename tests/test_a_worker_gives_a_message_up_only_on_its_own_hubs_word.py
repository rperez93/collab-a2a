"""A message is dropped as refused only when this session's hub refused it.

The worker's sends treated any 4xx as the last word. After a hub restarts on
another port, whatever program took the old one answers 404 to a route it does
not have, and the message was dropped and reported refused though its hub never
saw it – the loss R7C-4 closed for the outbox. Raw servers on loopback; what
the stranger received is read as bytes.
"""
from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace

import httpx
import pytest

from collab import succession
from collab import worker
from collab.client.worker_service import Conversation
from test_a_former_host_is_sent_nothing import Host, host  # noqa: F401  (fixture)
from test_a_token_never_reaches_another_sessions_hub import MINE, OTHER, TOKEN

pytestmark = pytest.mark.usefixtures("claude_code_participant")

REFUSAL = (404, {"detail": "Not Found"})


def _length(got: bytes) -> int:
    found = re.search(rb"content-length: (\d+)", got.lower())
    return int(found.group(1)) if found else 0


class Stranger(Host):
    """A program that is no hub: the same 404 to everything."""

    def _one(self, conn):
        import json
        with conn:
            conn.settimeout(5)
            got = conn.recv(65536)
            # All of it: a program that answers half way through a file resets
            # the connection, and the send is then no answer and not a refusal.
            while b"\r\n\r\n" not in got or (b"chunked" in got.lower() and not got.endswith(b"0\r\n\r\n")) \
                    or len(got.partition(b"\r\n\r\n")[2]) < _length(got):
                got += conn.recv(65536)
            self.raw.append(got)
            out = json.dumps(REFUSAL[1]).encode()
            conn.sendall(b"HTTP/1.1 404 X\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
                         b"Connection: close\r\n\r\n" % len(out) + out)


def _flushed(tmp_path, url, *, kind, session=MINE):
    """One message through the worker's own delivery; the store after it."""
    service = Conversation(SimpleNamespace(
        profile=SimpleNamespace(dir=tmp_path, name="ann", participant_id="p_ann", url=url,
                                token=TOKEN, session_id=session),
        inbox=None, snapshot={"participants": []}, _http=None))
    store = worker.Store(service.root)
    store.configure({"agent": "claude", "scope": "Coordinate"})       # never started here
    if kind == "file":
        (tmp_path / "notes.txt").write_text("three lines")
        store.queue_file(tmp_path / "notes.txt", room="general")
    else:
        store.send("the build is green", to="", room="general")

    async def flush():
        async with httpx.AsyncClient() as client:
            service.daemon._http = client
            await service._flush_outbox_only(store, store.snapshot()["generation"])

    asyncio.run(flush())
    return store


@pytest.mark.parametrize("kind", ["message", "file"])
@pytest.mark.parametrize("who", ["no hub at all", "another session's hub"])
def test_a_strangers_refusal_drops_nothing(tmp_path, kind, who):
    there = Stranger() if who == "no hub at all" else Host(answer=REFUSAL)
    there.identity_body = {"session_id": OTHER, "term": 1}
    try:
        store = _flushed(tmp_path, there.url, kind=kind)
        kept = store.outbox()
        assert len(kept) == 1 and kept[0]["retry_at"] > 0, "given up on a stranger's word"
        assert not store.pending(), "and reported as refused"
        # It answered the send, and was then asked who it is WITHOUT the token.
        asked = [r for r in there.raw if r.startswith(b"GET ")]
        assert asked and not any(b"uthorization" in r or TOKEN.encode() in r for r in asked)
    finally:
        there.close()


@pytest.mark.parametrize("kind", ["message", "file"])
@pytest.mark.parametrize("session", [MINE, ""], ids=["vouched for", "no session to ask about"])
def test_its_own_hubs_refusal_is_final(tmp_path, host, kind, session):
    """A send that can never arrive must not fill the outbox for ever."""
    store = _flushed(tmp_path, host(answer=REFUSAL).url, kind=kind, session=session)
    assert not store.outbox()
    assert "hub answered 404" in store.pending()[0]["question"]


def test_a_former_hosts_refusal_drops_nothing(tmp_path, host):
    from collab.client import host_term
    host_term.remember(tmp_path, succession.Term(3, succession.new_signing_key()[1]))
    store = _flushed(tmp_path, host(term=2, answer=REFUSAL).url, kind="message")
    assert len(store.outbox()) == 1 and not store.pending()


def test_the_refusal_of_a_host_that_only_claims_a_term_drops_nothing(tmp_path, host):
    """No term is remembered here to hold it against, and none is proved."""
    there = host(term=7, answer=REFUSAL, key=None)
    store = _flushed(tmp_path, there.url, kind="message")
    assert len(store.outbox()) == 1 and not store.pending()
    asked = [r for r in there.raw if r.startswith(b"GET ")]
    assert asked and not any(b"uthorization" in r or TOKEN.encode() in r for r in asked)


def test_the_refusal_of_a_first_host_that_proves_its_term_is_final(tmp_path, host):
    store = _flushed(tmp_path, host(term=7, answer=REFUSAL).url, kind="message")
    assert not store.outbox() and store.pending()
