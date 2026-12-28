"""After a cut the link came back in the middle of a listener's round: the pinned TLS entrance had just had its 750 ms, and the plain address
that the person had joined by answered. The listener stayed there, with its token (seen between hosts, benchmarks/hosts: three of five)."""
from __future__ import annotations


import pytest

from collab import routes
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

    async def healthy(candidate, session_id, *, verify=True, timeout=0.0):
        asked.append((candidate, verify, timeout))
        words = said.get(candidate, [False])
        return words.pop(0) if len(words) > 1 else words[0]
    monkeypatch.setattr(routes, "healthy", healthy)
    return asked


async def test_a_link_that_comes_back_in_between_leaves_the_member_on_the_entrance(profile, monkeypatch):
    _knows(monkeypatch)
    asked = _answers(monkeypatch, (SECURE, [False, True]), (PLAIN, [True]))
    assert await routes.select(profile) == SECURE
    assert [address for address, _, _ in asked] == [SECURE, PLAIN, SECURE]
    assert asked[-1][1:] == ("the pin", routes.ENTRANCE_AGAIN), "asked by its certificate, and given time to connect"


async def test_a_member_that_cannot_reach_the_entrance_keeps_the_address_it_joined_by(profile, monkeypatch):
    """A firewall that lets the plain port alone through: without this they would have lost the session."""
    _knows(monkeypatch)
    _answers(monkeypatch, (SECURE, [False]), (PLAIN, [True]))
    assert await routes.select(profile) == PLAIN


@pytest.mark.parametrize("known, words, wanted, turns", [
    ({}, [(SECURE, [False]), (PLAIN, [False])], "", 2),
    ({"public": PUBLIC}, [(SECURE, [False]), (PUBLIC, [True])], PUBLIC, 2),
    ({"original": "http://127.0.0.1:7700", "secure": "https://127.0.0.1:7701"}, [("http://127.0.0.1:7700", [True])], "http://127.0.0.1:7700", 2),
    ({"secure": ""}, [(PLAIN, [True])], PLAIN, 1),
], ids=["nobody answers", "a public https address", "a host on this machine", "no entrance known"])
async def test_in_every_other_case_nothing_more_is_asked_than_before(profile, monkeypatch, known, words, wanted, turns):
    """The second question costs up to four seconds, so it is put only where a plain address of the network would be used."""
    _knows(monkeypatch, **known)
    asked = _answers(monkeypatch, *words)
    assert await routes.select(profile) == wanted
    assert len(asked) == turns
