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


class _NotThere:
    """A hub that does not know the request; `meanwhile` is what happens while it is asked."""

    def __init__(self, meanwhile=lambda: None):
        self.meanwhile = meanwhile

    def intake(self, intake_id):
        from collab.client.hub_client import OpRefused
        self.meanwhile()
        raise OpRefused(404, "unknown_intake", "no intake of yours")


@pytest.mark.parametrize("meanwhile, now, then", [
    ("nothing", "queued", "queued"), ("landed", "queued", "gone"), ("its answer came", "received", "received"), ("refused", "queued", "gone")])
def test_a_request_that_is_on_its_way_is_not_given_up(profile, meanwhile, now, then):
    """`now`: after the look during which that happened; `then`: after the next one, if the hub still does not know it."""
    from collab.client.operations import Outbox
    op = intake.build(profile, "intake.create", {"id": OPEN, "text": "x"})
    box = Outbox(profile.dir)
    box.enqueue(op)
    intake.remember(profile, OPEN, role="requester", revision=1, state="queued", op_id=op["op_id"], asked="d")
    happens = {"nothing": lambda: None, "landed": lambda: box.settle(op["op_id"], "recorded", {}),
               "its answer came": lambda: intake.remember(profile, OPEN, state="received"),
               "refused": lambda: box.settle(op["op_id"], "refused", {"code": "x"})}[meanwhile]
    intake_notices.pass_once(profile, _NotThere(happens), {})
    assert intake.known(profile)[OPEN]["state"] == now
    if meanwhile != "its answer came":
        intake_notices.pass_once(profile, _NotThere(), {})
    assert intake.known(profile)[OPEN]["state"] == then


def test_a_look_right_after_a_request_is_written_down_finds_it_on_its_way(profile, monkeypatch):
    """It was written down and only then put in the outbox. A look between the two found no operation behind it and gave
    it up; typed again it was a second request."""
    from collab.client import operations
    real, looks = intake.remember, []

    def remember(profile, intake_id, **fields):
        row = real(profile, intake_id, **fields)
        if fields.get("state") == "queued":
            looks.append(1)
            intake_notices.pass_once(profile, _NotThere(), {})
        return row
    monkeypatch.setattr(intake, "remember", remember)
    monkeypatch.setattr(operations, "submit", lambda profile, op: {"state": "queued"})
    for _ in range(2):
        with pytest.raises(intake.IntakeError):
            intake.create(profile, "the q3 report")
    assert looks and len(intake.known(profile)) == 1
