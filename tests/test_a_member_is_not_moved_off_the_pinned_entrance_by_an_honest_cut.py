"""After a cut the link came back in the middle of a listener's round: the pinned TLS entrance had just had its 750 ms, and the plain address
that the person had joined by answered. The listener stayed there, with its token (seen between hosts, benchmarks/hosts: three of five).

THREE OF THESE HELD THE WAY BACK TO THE PLAIN ADDRESS until 3.0, which now has none: once a member has the pinned entrance no token of its goes to a plain address of the network
again (question 18, A). Each says what it held before. What else that rule asks for is in test_nothing_goes_in_the_clear_once_the_pinned_entrance_is_known.py."""
from __future__ import annotations


import httpx
import pytest

from collab import compatibility, routes
from collab.config import SessionProfile

PLAIN, SECURE, PUBLIC = "http://192.168.1.50:7700", "https://192.168.1.50:7701", "https://public.example"


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    made = SessionProfile(session_id="s_test", url=SECURE, name="bob", host_name="ann", token="t", home=str(tmp_path))
    monkeypatch.setattr(routes, "tls_context", lambda pem: "the pin")
    return made


def _knows(monkeypatch, original=PLAIN, secure=SECURE, public=""):
    monkeypatch.setattr(routes, "load", lambda profile: {
        "session_id": "s_test", "original_user_url": original, "secure_local_url": secure, "local_certificate": "pem", "public_url": public})


def _answers(monkeypatch, *by_turns):
    """`healthy`, by what each address says each time it is asked: the last word of a list stands."""
    said, asked = {address: list(words) for address, words in by_turns}, []

    async def healthy(candidate, session_id, *, verify=True, timeout=0.0, says=None):
        asked.append((candidate, verify, timeout))
        words = said.get(candidate, [False])
        word = words.pop(0) if len(words) > 1 else words[0]
        if word and says is not None:
            says.append(word if isinstance(word, dict) else {})
        return bool(word)
    async def opens(address, seconds):
        return False
    monkeypatch.setattr(routes, "healthy", healthy)
    monkeypatch.setattr(routes, "_opens", opens)
    return asked


def _signs_nothing(monkeypatch):
    """The host at the plain address is off when it is asked for its signature, and is not really asked: the address may be somebody's, on the network of whoever runs
    this. THE STEP BELOW `_signs_an_entrance` and not that one itself, which is what the tests that use this are about."""
    async def off(*args, **more):
        raise httpx.ConnectError("nobody is there")
    monkeypatch.setattr(compatibility, "check_host", off)


async def test_a_link_that_comes_back_in_between_leaves_the_member_on_the_entrance(profile, monkeypatch):
    """Held before: the entrance is asked once more BEFORE a member is moved to the plain address that had answered. Now nobody is moved there: that it answers says
    that the host is there, and by which port its entrance is reached."""
    _knows(monkeypatch)
    asked = _answers(monkeypatch, (SECURE, [False, True]), (PLAIN, [True]))
    assert await routes.select(profile) == SECURE
    assert [address for address, _, _ in asked] == [SECURE, PLAIN, SECURE]
    assert asked[-1][1] == "the pin" and asked[-1][2] > 1, "asked by its certificate, and given time to connect"


async def test_a_member_that_cannot_reach_the_entrance_is_refused_the_address_it_joined_by_and_told_why(profile, monkeypatch):
    """Held before, as «keeps the address it joined by»: a firewall that lets the plain port alone through, and without the way back they would have lost the session. FORBIDDEN NOW:
    whoever can shut the entrance had the member back in the clear by it, and from here the two look the same. So such a member has no connection, and reads what
    to have opened."""
    from collab.client import away
    monkeypatch.setattr(routes, "ENTRANCE_AGAIN", 0.6)
    _knows(monkeypatch)
    _answers(monkeypatch, (SECURE, [False]), (PLAIN, [True]))
    heard = []
    listening = routes.HEARD.set(heard)
    try:
        assert await routes.select(profile) == ""
    finally:
        routes.HEARD.reset(listening)
    why, what_to_do = away.ANSWERS[routes.worst(heard)]
    assert "its protected entrance cannot be reached from here; nothing is sent to its plain port" in why
    assert "whether a firewall lets the entrance's port through" in what_to_do and "fresh link" not in what_to_do


@pytest.mark.parametrize("known, words, wanted, turns", [
    ({}, [(SECURE, [False]), (PLAIN, [False])], "", 2),
    ({"public": PUBLIC}, [(SECURE, [False]), (PLAIN, [False]), (PUBLIC, [False])], "", 3),
    ({"public": PUBLIC}, [(SECURE, [False]), (PUBLIC, [True])], PUBLIC, 2),
    ({"original": "http://127.0.0.1:7700", "secure": "https://127.0.0.1:7701"}, [("http://127.0.0.1:7700", [True])], "http://127.0.0.1:7700", 2),
    ({"secure": ""}, [(PLAIN, [True])], PLAIN, 1),
], ids=["nobody answers", "nobody answers, a public one neither", "a public https address", "a host on this machine", "no entrance known"])
async def test_in_every_other_case_nothing_more_is_asked_than_before(profile, monkeypatch, known, words, wanted, turns):
    """The second question costs up to four seconds, so it is put only where a plain address of the network says that the host is there.
    Held before: only where a plain address was about to be USED. It is the same moment, and nothing is used there now."""
    _knows(monkeypatch, **known)
    _signs_nothing(monkeypatch)
    asked = _answers(monkeypatch, *words)
    assert await routes.select(profile) == wanted
    assert len(asked) == turns
