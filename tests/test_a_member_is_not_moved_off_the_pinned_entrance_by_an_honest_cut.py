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

    async def healthy(candidate, session_id, *, verify=True, timeout=0.0, says=None):
        asked.append((candidate, verify, timeout))
        words = said.get(candidate, [False])
        word = words.pop(0) if len(words) > 1 else words[0]
        if word and says is not None:
            says.append(word if isinstance(word, dict) else {})
        return bool(word)
    monkeypatch.setattr(routes, "healthy", healthy)
    return asked


async def test_a_link_that_comes_back_in_between_leaves_the_member_on_the_entrance(profile, monkeypatch):
    _knows(monkeypatch)
    asked = _answers(monkeypatch, (SECURE, [False, True]), (PLAIN, [True]))
    assert await routes.select(profile) == SECURE
    assert [address for address, _, _ in asked] == [SECURE, PLAIN, SECURE]
    assert asked[-1][1] == "the pin" and asked[-1][2] > 1, "asked by its certificate, and given time to connect"


@pytest.mark.parametrize("known, words, wanted, turns", [
    ({}, [(SECURE, [False]), (PLAIN, [False])], "", 2),
    ({"public": PUBLIC}, [(SECURE, [False]), (PLAIN, [False]), (PUBLIC, [False])], "", 3),
    ({"public": PUBLIC}, [(SECURE, [False]), (PUBLIC, [True])], PUBLIC, 2),
    ({"original": "http://127.0.0.1:7700", "secure": "https://127.0.0.1:7701"}, [("http://127.0.0.1:7700", [True])], "http://127.0.0.1:7700", 2),
    ({"secure": ""}, [(PLAIN, [True])], PLAIN, 1),
], ids=["nobody answers", "nobody answers, a public one neither", "a public https address", "a host on this machine", "no entrance known"])
async def test_in_every_other_case_nothing_more_is_asked_than_before(profile, monkeypatch, known, words, wanted, turns):
    """The second question costs up to four seconds, so it is put only where a plain address of the network says that the host is there."""
    _knows(monkeypatch, **known)
    asked = _answers(monkeypatch, *words)
    assert await routes.select(profile) == wanted
    assert len(asked) == turns
