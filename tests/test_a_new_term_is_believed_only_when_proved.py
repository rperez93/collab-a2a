"""A member believes a new host only through the one before it (H6.3, review R7C-16).

`collab.succession` as a member runs it, without a network; the readers that
use it are held by test_a_former_host_is_sent_nothing.py, and the last tests
here ask a real hub.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from collab import succession as s
from collab.succession import Term

A, B, C = (s.new_signing_key() for _ in range(3))
TOKEN = "a member's token"
HASHES = [hashlib.sha256(t.encode()).hexdigest() for t in ("somebody", TOKEN, "else")]
SESSION = "s_1"


def grant(term, by, to, session=SESSION, **changed):
    doc = {"v": 1, "session": session, "term": term, "key": to[1], "machine": "m_1", "at": 1, **changed}
    return {"grant": doc, "signature": s.sign(by[0], "grant", doc)}


def says(known, term, key, links=(), token=TOKEN, session=SESSION, hashes=HASHES, twist=None):
    """What a member that keeps `known` believes of a host answering so."""
    question = s.Question(token)
    asked = dict(p.split("=") for p in question.query[1:].split("&"))
    answer = s.answer(asked, session=session, term=term, key=key, links=links,
                      token_hash=next((h for h in hashes if s.who(h) == asked.get("who")), ""))
    answer = json.loads(json.dumps(answer))
    if twist:
        twist(answer)
    return question.believed(answer, SESSION, term, known)


def test_a_first_contact_is_proved_by_the_members_own_token():
    for term in (1, 4):
        got = says(0, term, A)
        assert (got, got.key) == (term, A[1])
    assert says(0, 1, A, hashes=HASHES[:1]) is None, "a stranger that knows the session's id"
    assert says(0, 1, A, token="") is None, "nothing to be shown by"
    assert says(0, 1, A, session="s_2") is None
    for twist in (lambda a: a.update(key=B[1]), lambda a: a.pop("first"), lambda a: a.update(first=7),
                  lambda a: a.update(first="\ud800"), lambda a: a.update(key=None)):
        assert says(0, 1, A, twist=twist) is None
    assert says(0, 4, A, twist=lambda a: a.update(signature="x" * 88)) is None, "a later term is signed too"


def test_a_later_term_is_believed_through_every_host_in_between():
    links = [grant(2, A, B), grant(3, B, C)]
    for known, term, key in ((Term(1, A[1]), 3, C), (Term(2, B[1]), 3, C), (Term(1, A[1]), 2, B)):
        got = says(known, term, key, links[:term - 1])
        assert (got, got.key) == (term, key[1])


@pytest.mark.parametrize("why, term, key, links", [
    ("claimed", 2, B, []),
    ("signed by itself", 2, B, [grant(2, B, B)]),
    ("a step left out", 3, C, [grant(3, B, C)]),
    ("two steps at once", 3, C, [grant(3, A, C)]),
    ("another session's", 2, B, [grant(2, A, B, session="s_2")]),
    ("the key of another", 2, C, [grant(2, A, B)]),
    ("further than its grants", 9, B, [grant(2, A, B)]),
    ("the old key goes on", 2, A, [grant(2, A, B)]),
    ("not a list", 2, B, {"grant": 1}),
    ("nonsense", 2, B, [None, 7, {"grant": []}]),
    ("too many", 2, B, [grant(2, A, B)] * (s.MAX_LINKS + 1)),
])
def test_what_is_not_a_chain_from_the_known_host_moves_nothing(why, term, key, links):
    def put(answer):
        answer["links"] = links
    assert says(Term(1, A[1]), term, key, twist=put) is None, why


def test_a_grant_changed_after_it_was_signed_is_none():
    for field, value in (("key", C[1]), ("term", 3), ("machine", "m_2"), ("more", "[" * 50)):
        link = grant(2, A, B)
        link["grant"][field] = value
        assert says(Term(1, A[1]), 2, B, [link]) is None, field


def test_a_copied_chain_is_nothing_without_the_last_key():
    """The grants are public. Whoever repeats them must also sign the member's own nonce."""
    links = [grant(2, A, B)]
    assert says(Term(1, A[1]), 2, (C[0], B[1]), links) is None
    heard = {}
    says(Term(1, A[1]), 2, B, links, twist=heard.update)
    assert says(Term(1, A[1]), 2, B, links, twist=lambda a: a.update(signature=heard["signature"])) is None


def test_a_holder_of_the_copy_cannot_replace_a_host_already_known():
    """A standby has every member's token hash. That proves a first contact and nothing after it."""
    assert says(Term(1, A[1]), 2, B) is None
    assert says(Term(1, A[1]), 1, B) is None
    assert says(Term(2, B[1]), 2, C) is None


def test_one_purpose_is_never_signed_for_another():
    doc = {"session": SESSION, "term": 2, "key": B[1], "nonce": "0" * 32}
    link = {"grant": doc, "signature": s.sign(A[0], "identity", doc)}
    assert s.follow(SESSION, Term(1, A[1]), [link]) == 1


# --- a real hub ---------------------------------------------------------------------------

def _identity(hub, token):
    question = s.Question(token)
    said = httpx.get(f"{hub['base']}/ext/collab/v1/identity{question.query}", timeout=10).json()
    return question, said


def test_a_hub_proves_itself_to_its_members_and_answers_a_stranger_the_same(live_server):
    store, here = live_server["store"], Path(live_server["store"].path).parent
    bob = store.add_participant("bob", "bob-token")
    question, said = _identity(live_server, "bob-token")
    got = question.believed(said, "s_test", 1, 0)
    assert (got, got.key) == (1, s.host_key(here)[1])
    stranger, other = _identity(live_server, "no such token")
    assert set(other) == set(said) and stranger.believed(other, "s_test", 1, 0) is None
    store.revoke(bob.id)
    question, said = _identity(live_server, "bob-token")
    assert question.believed(said, "s_test", 1, 0) is None, "a removed member is a stranger"
    for asked in ("", "?nonce=", "?nonce=short", "?who=" + "0" * 64):
        plain = httpx.get(f"{live_server['base']}/ext/collab/v1/identity{asked}", timeout=10).json()
        assert plain == {"session_id": "s_test", "term": 1}


def test_two_first_questions_at_once_are_answered_with_one_key(live_server):
    live_server["store"].add_participant("bob", "bob-token")
    keys, begin = [], threading.Barrier(8)

    def ask():
        begin.wait()
        keys.append(_identity(live_server, "bob-token")[1]["key"])
    threads = [threading.Thread(target=ask) for _ in range(8)]
    [t.start() for t in threads]
    [t.join(20) for t in threads]
    assert len(keys) == 8 and len(set(keys)) == 1


def test_the_proof_waits_for_no_writer(live_server):
    """`/identity` once waited 3.2 s behind a slow commit, and every client asks it first."""
    store = live_server["store"]
    store.add_participant("bob", "bob-token")
    _identity(live_server, "bob-token")
    other = sqlite3.connect(store.path)
    with store._lock:
        other.execute("BEGIN IMMEDIATE")
        began = time.monotonic()
        question, said = _identity(live_server, "bob-token")
        took = time.monotonic() - began
        other.rollback()
    other.close()
    assert question.believed(said, "s_test", 1, 0) == 1 and took < 1.0


def test_a_hub_whose_key_cannot_be_read_still_says_which_session_it_is(live_server):
    path = Path(live_server["store"].path).parent / s.FILE
    path.write_text("{half")
    _, said = _identity(live_server, "x")
    assert said == {"session_id": "s_test", "term": 1} and path.read_text() == "{half"


def test_a_proof_costs_a_hub_little(live_server):
    """Two hundred members. The question is public; its answer must stay cheap."""
    store = live_server["store"]
    for n in range(200):
        store.add_participant(f"m{n}", f"token {n}")
    key, asked = s.new_signing_key(), dict(p.split("=") for p in s.Question("token 199").query[1:].split("&"))
    live_server["app"].state.can_check_a_host.clear()
    began = time.thread_time()
    for _ in range(50):
        members, links = store.who_knows()
        whose = next(h for _, h in members if s.who(h) == asked["who"])
        s.answer(asked, session="s", term=1, key=key, token_hash=whose, links=links)
    each = (time.thread_time() - began) / 50
    print(f"\na proof among 200 members: {each * 1000:.2f} ms CPU")
    assert each < 0.02


def test_a_session_that_never_moved_costs_a_dashboard_no_cryptography():
    """The idle viewer has 45 MiB for everything."""
    code = ("import sys, hashlib\nfrom collab import succession as s\n"
            "from collab.client import host_term, light_http\n"
            "q = s.Question('t'); key = 'A' * 43 + '='\n"
            "said = {'key': key, 'first': s._first(hashlib.sha256(b't').hexdigest(), q._said('s', 1, key))}\n"
            "got = q.believed(said, 's', 1, 0)\nassert got == 1 and q.believed(said, 's', 1, got) == 1\n"
            "assert not [m for m in sys.modules if m.startswith('cryptography')]\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
