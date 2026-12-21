"""6g (r4 D1): a request stops being asked about only on the hub's own «unknown_intake».

It was «404 anywhere in the error's text», and the text of «cannot reach the
hub at URL» has the URL in it: on a port such as 40404, one dropped connection
marked every open request gone, for good – no question about it was shown
again, and its answer never came.
"""
from __future__ import annotations

import json

import httpx
import pytest

from collab.client import intake, intake_notices
from collab.client.hub_client import HubClient, HubError, OpDeferred
from collab.compatibility import advertisement

OPEN = "in_1"


def _asked(profile, answer, url="http://127.0.0.1:40404"):
    """One pass with the real client, and what is remembered of the request. The
    hub passes the compatibility check first: it is our hub, met before."""
    def hub_says(request):
        if request.url.path.endswith("/compatibility"):
            return _says(200, advertisement())(request)
        return answer(request)

    intake.remember(profile, OPEN, role="requester", revision=1, state="received")
    hub = HubClient(url, "t")
    hub._client = httpx.Client(transport=httpx.MockTransport(hub_says))
    intake_notices.pass_once(profile, hub, {})
    return intake.known(profile)[OPEN]["state"]


def _unreachable(request):
    raise httpx.ConnectError("connection refused")


def _says(status, body, kind="application/json"):
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    return lambda request: httpx.Response(status, stream=httpx.ByteStream(data),
                                          headers={"content-type": kind})


@pytest.mark.parametrize("answer", [
    _unreachable,
    _says(502, b"<html>404 upstream</html>", "text/html"),
    _says(404, b"<html>404: tunnel not found</html>", "text/html"),
    _says(404, {"detail": "Not Found"}),
    _says(403, {"detail": {"code": "denied", "detail": "see rule 404"}}),
], ids=["unreachable", "a proxy's 502", "a tunnel's 404 page", "another server's 404", "a refusal"])
def test_anything_but_the_hubs_own_word_keeps_the_request(profile, answer):
    assert _asked(profile, answer) == "received"


def test_the_hubs_own_word_ends_the_asking(profile):
    gone = _says(404, {"detail": {"code": "unknown_intake", "detail": "no intake in_1 of yours"}})
    assert _asked(profile, gone) == "gone"


@pytest.mark.parametrize("fault", [HubError("unknown_intake 404"), OpDeferred(404, "unknown_intake")])
def test_the_words_of_an_error_decide_nothing(profile, fault):
    intake.remember(profile, OPEN, role="requester", revision=1, state="received")

    class Hub:
        def intake(self, intake_id):
            raise fault

    intake_notices.pass_once(profile, Hub(), {})
    assert intake.known(profile)[OPEN]["state"] == "received"
