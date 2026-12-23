"""«Answers to you are still under way» is said for a moment, and our client waits that moment.

The hub refuses a large read with 429 and `Retry-After: 2` while earlier answers to the same member are not
taken yet (`server/paced.py`). The client called it a failure: of four pages read side by side, two were an
error for a person to repeat (review R10P-4).
"""

from __future__ import annotations

import json
import time

import httpx
import pytest

from collab.client import hub_client
from collab.client.hub_client import HubClient, HubError
from collab.compatibility import advertisement
from collab.protocol import EXT_PREFIX


@pytest.fixture()
def hub(monkeypatch):
    """A hub that gives `answers` in turn and the last one ever after; `asked` and `waited` say what the client did."""
    waited, clock = [], [1000.0]

    class Clock:
        monotonic, time = staticmethod(lambda: clock[0]), staticmethod(time.time)

        @staticmethod
        def sleep(seconds):
            waited.append(seconds)
            clock[0] += seconds
    monkeypatch.setattr(hub_client, "time", Clock)

    def made(*answers, takes=0.0):
        asked = []

        def says(request):
            if request.url.path.endswith("/compatibility"):
                return httpx.Response(200, stream=httpx.ByteStream(json.dumps(advertisement()).encode()))
            status, headers = answers[min(len(asked), len(answers) - 1)]
            asked.append(request.method)
            clock[0] += takes
            return httpx.Response(status, headers=headers, stream=httpx.ByteStream(b'{"detail": "not now"}'))
        client = HubClient("http://127.0.0.1:40404", "t")
        client._client = httpx.Client(transport=httpx.MockTransport(says))
        return client, asked
    made.waited = waited
    return made


BUSY = (429, {"Retry-After": "2"})
READS = {"whole": lambda c: c._request("GET", f"{EXT_PREFIX}/history"),
         "bounded": lambda c: c._bounded_request("GET", f"{EXT_PREFIX}/history", maximum=1024, label="history")}


@pytest.mark.parametrize("read", READS.values(), ids=READS)
def test_it_waits_as_long_as_it_was_told_and_then_has_its_answer(hub, read):
    client, asked = hub(BUSY, (200, {}))
    assert read(client) == {"detail": "not now"} and len(asked) == 2 and hub.waited == [2]


@pytest.mark.parametrize("read", READS.values(), ids=READS)
def test_a_hub_that_goes_on_refusing_is_asked_three_times_in_all(hub, read):
    client, asked = hub(BUSY)
    with pytest.raises(HubError, match="not now"):
        read(client)
    assert len(asked) == 1 + hub_client.ASKED_AGAIN and sum(hub.waited) == 4


@pytest.mark.parametrize("answer", [(429, {}), (429, {"Retry-After": "60"}), (429, {"Retry-After": "0"}),
                                    (429, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),
                                    (503, {"Retry-After": "2"})],
                         ids=["no wait named", "a minute", "none", "a date", "another refusal"])
@pytest.mark.parametrize("read", READS.values(), ids=READS)
def test_nobody_is_kept_waiting_for_anything_else(hub, read, answer):
    client, asked = hub(answer)
    with pytest.raises(HubError):
        read(client)
    assert len(asked) == 1 and hub.waited == []


@pytest.mark.parametrize("read", READS.values(), ids=READS)
def test_a_hub_slow_to_say_not_now_does_not_hold_a_command(hub, read):
    """Review R10Q-5: 4 s to answer «in 5 s», three times, was 22 s."""
    client, asked = hub((429, {"Retry-After": "5"}), takes=4.0)
    with pytest.raises(HubError, match="not now"):
        read(client)
    assert sum(hub.waited) + 4 * len(asked) <= 15, (hub.waited, asked)


def test_a_write_is_never_sent_again(hub):
    client, asked = hub(BUSY)
    with pytest.raises(HubError):
        client._request("POST", f"{EXT_PREFIX}/messages", json={"text": "x"})
    with pytest.raises(HubError):
        client._bounded_request("POST", f"{EXT_PREFIX}/messages", body={}, maximum=1024, label="message")
    assert asked == ["POST", "POST"] and hub.waited == []
