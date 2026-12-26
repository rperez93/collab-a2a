"""A room list that is not one costs a bounded read and stops no send.

`collab send --room NAME` asks the hub which rooms there are, so that a typo
is refused at the prompt instead of being stored where nobody listens. That
question went through the client's plain request: a hub that answered a page
of HTML, or `{}`, ended the command in a traceback with nothing sent or
queued, and a flooding one had 1.6 GB of its answer read into memory in 12 s
before the same traceback (review R10C-11).
"""
from __future__ import annotations

import json
import resource
import time

import httpx
import pytest

from collab.client import hub_client
from collab.client.hub_client import HubClient, HubError
from collab.compatibility import advertisement


def _says(body, kind="application/json"):
    """An answer as a stream, which is how the client reads one: by the chunk,
    so that it can stop."""
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    return lambda request: httpx.Response(200, stream=httpx.ByteStream(data), headers={"content-type": kind})


def _hub(rooms_answer):
    def says(request):
        if request.url.path.endswith("/compatibility"):
            return _says(advertisement())(request)
        return rooms_answer(request)
    hub = HubClient("http://127.0.0.1:40404", "t")
    hub._client = httpx.Client(transport=httpx.MockTransport(says))
    return hub


@pytest.mark.parametrize("answer", [
    _says(b"<html>a captive portal</html>", "text/html"),
    _says({}),
    _says({"rooms": "general"}),
    _says({"rooms": ["general", 7]}),
    _says(["general"]),
], ids=["html", "empty", "a string", "a number among them", "a bare list"])
def test_an_answer_that_is_not_a_room_list_is_a_hub_error_and_never_a_traceback(answer):
    with pytest.raises(HubError):
        _hub(answer).rooms()


def test_a_real_list_is_read_as_before():
    assert _hub(_says({"rooms": ["general", "design"]})).rooms() == ["general", "design"]


def test_a_flooding_room_list_is_dropped_at_its_ceiling():
    """Measured before the ceiling: 12.4 s and 1.6 GB read. With it the read
    ends one megabyte in."""
    sent = []

    class Flood(httpx.SyncByteStream):
        def __iter__(self):
            while len(sent) < 4096:             # 4 GiB if anybody read it all
                sent.append(1)
                yield b"x" * (1024 * 1024)

    before = resource.getrusage(resource.RUSAGE_SELF)
    began = time.monotonic()
    with pytest.raises(HubError, match="response limit"):
        _hub(lambda r: httpx.Response(200, stream=Flood())).rooms()
    after = resource.getrusage(resource.RUSAGE_SELF)
    assert len(sent) <= 2 + hub_client.ROOMS_MAX_BYTES // (1024 * 1024), len(sent)
    assert time.monotonic() - began < 5.0
    assert (after.ru_maxrss - before.ru_maxrss) / 1024 < 64, "MiB"
    assert (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime) < 2.0


def test_a_send_goes_on_when_the_hub_does_not_say_which_rooms_there_are(tmp_path, monkeypatch, capsys):
    """The room check decides nothing when the list cannot be had: the send
    itself says what is wrong with the hub, or goes through."""
    from collab import cli
    from collab.config import SessionProfile

    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    SessionProfile(session_id="s_r", url="http://127.0.0.1:1", name="ann", host_name="h", token="t",
                   home=str(tmp_path / "home"), participant_id="p_ann").save(make_current=True)
    sent = []

    class Hub:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def rooms(self):
            raise HubError("the hub returned something that is not a room list")

        def send(self, env):
            sent.append((env.room, env.text))

    monkeypatch.setattr(cli, "_client", lambda profile: Hub())
    monkeypatch.setattr(cli, "_current_stats", lambda profile: None)
    assert cli.main(["send", "--room", "design", "hello"]) == 0, capsys.readouterr()
    assert sent == [("design", "hello")]
