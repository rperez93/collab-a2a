"""The two public routes every real hub has, in front of a test's own approval handler.

`ApprovalTransport` asks a host which session it answers for before its bearer
leaves (review R6-4). A test hub that knew only `/approval/*` would be refused
before its contract was reached; answering here, once, keeps those tests about
their own subject – and holds the other half everywhere they run: neither
question may carry the bearer.
"""
import json

import httpx

from collab.compatibility import advertisement


class _Wire(httpx.AsyncByteStream):
    """An unread body: `httpx.Response(json=…)` is read already, and refuses a raw read."""

    def __init__(self, value):
        self.raw = json.dumps(value).encode()

    async def __aiter__(self):
        yield self.raw


def hub_transport(handler, session):
    async def answer(request):
        route = request.url.path.rsplit("/", 1)[-1]
        if route in ("compatibility", "identity"):
            assert "authorization" not in request.headers, "a public question carried the bearer"
            return httpx.Response(200, headers={"content-type": "application/json"}, stream=_Wire(
                advertisement() if route == "compatibility" else {"session_id": session, "term": 1}))
        return await handler(request)
    return httpx.MockTransport(answer)
