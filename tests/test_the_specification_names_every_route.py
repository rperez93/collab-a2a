"""SPEC.md names every route a participant can call, so that a new one is not found by reading the code.

An inventory of the public contract found eight that it did not name, and two sentences about A2A that were
not true: that the task queries work on the shared board, and nothing about the headers a stock client needs.
"""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest

from collab.compatibility import request_headers
from test_a_stranger_can_say_nothing import V1, _routes

SPEC = (Path(__file__).resolve().parents[1] / "SPEC.md").read_text(encoding="utf-8")


DOCS = Path(__file__).resolve().parents[1] / "docs"

#: The bindings of A2A (3.1) and the framework's own description of the routes: nothing else is outside the extension.
OUTSIDE = re.compile(r"/a2a|/\.well-known/agent-card\.json|(/\{\})?/rest/.+|/docs(/oauth2-redirect)?|/redoc|/openapi\.json")


def _plain(path):
    return re.sub(r"\{[^}]*\}", "{}", path)


def _named(text):
    """(method, path) of each it names: «`GET /path`» anywhere, and a row of a table whose first cell has the methods.
    There, after a full path, `/blocks` stands for its sibling."""
    named = set()
    for line in text.splitlines():
        named |= {(method, _plain(path)) for method, path in re.findall(r"`([A-Z]+) (/[^`? ]*)", line)}
        cells, before = line.split("|"), ""
        if line.startswith("|") and len(cells) > 3:
            for path in re.findall(r"`(/[^` ?]*)", cells[2]):
                before = path if path.startswith(V1) or not before else before.rsplit("/", 1)[0] + path
                named |= {(method, _plain(before)) for method in re.findall(r"\b(GET|POST|PUT|PATCH|DELETE)\b", cells[1])}
    return named


def test_every_route_of_the_extension_is_named(session):
    """By its method too: a new one on a path it names, a new route under /approval/ and one outside the extension
    were not missed (R15-4)."""
    approval = f"{V1}/approval/"
    there = {(method, _plain(path)) for method, path in _routes(session["app"].routes)}
    named = {one for one in _named(SPEC) if one[1].startswith(V1) and not one[1].startswith(approval)}
    ours = {one for one in there if one[1].startswith(V1 + "/")}
    assert {one for one in ours if not one[1].startswith(approval)} == named, "all there is, and none that there is not"
    assert {path for _, path in there - ours if not OUTSIDE.fullmatch(path)} == set()

    pages = _named((DOCS / "strong-approval-api-v1.md").read_text(encoding="utf-8"))
    pages = {(method, approval + path[1:]) for method, path in pages}
    assert {one for one in ours if one[1].startswith(approval)} - pages == set(), "nor on the approval's own page"
    assert f"{V1}/approval/…" in SPEC


def test_the_card_offers_what_there_is_and_names_what_is_needed(live_server):
    """And to whoever asks: a token without the two headers beside it was refused the card that names them."""
    where = f"{live_server['base']}/.well-known/agent-card.json"
    cards = [httpx.get(where, timeout=20, headers=h).json() for h in (
        {}, {"Authorization": f"Bearer {live_server['host_token']}"}, {"Authorization": "Bearer nobody"})]
    assert cards[0] == cards[1] == cards[2]
    card = cards[0]
    assert not card["capabilities"].get("streaming") and [i["protocolBinding"] for i in card["supportedInterfaces"]] == ["JSONRPC"]
    (extension,) = card["capabilities"]["extensions"]
    assert extension["required"] is True
    needed = extension["params"]["headers"]
    assert needed == {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0"} and all(f"`{h}: {v}`" in SPEC for h, v in needed.items())
    message = {"message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "by the card alone"}]}}
    assert _call(live_server, "SendMessage", message, Authorization=f"Bearer {live_server['host_token']}", **needed).status_code == 200
    assert extension["params"]["path"] == V1 and extension["params"]["join"] == f"{V1}/join"


def test_who_uses_what_is_going_away_is_written_down_once(live_server, caplog):
    mine = {**request_headers(live_server["host_token"]), "A2A-Version": "1.0"}
    live_server["store"].add_participant("bob", "bob-token")
    theirs = {**request_headers("bob-token"), "A2A-Version": "1.0"}
    words = "nobody else's business"
    body = {"message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": words}]}}
    with caplog.at_level("WARNING", logger="collab.server.app"):
        for headers in (mine, mine, theirs, {"A2A-Version": "1.0"}):
            for path in ("/rest/message:send", "/any/rest/message:send"):
                httpx.post(live_server["base"] + path, json=body, headers=headers, timeout=20)
        _call(live_server, "SendMessage", body, **mine)
    said = [r.getMessage() for r in caplog.records if "deprecated" in r.getMessage()]
    ids = [p.id for p in live_server["store"].participants()]
    assert len(said) == 2 and all(any(i in line for line in said) for i in ids) and not any(words in line for line in said)
    row = next(line for line in SPEC.splitlines() if line.startswith("| `/rest/...`"))
    assert "**Deprecated**" in row


def _call(server, method, params, **headers):
    return httpx.post(f"{server['base']}/a2a", timeout=20, headers={"A2A-Version": "1.0", **headers}, json={
        "jsonrpc": "2.0", "id": 1, "method": method, "params": params})


def test_what_it_says_of_the_task_calls_is_so(live_server):
    mine = request_headers(live_server["host_token"])
    made = httpx.post(f"{live_server['base']}{V1}/tasks", headers=mine, json={"action": "propose", "title": "x"}, timeout=20)
    task = made.json()["task"]["id"]
    for method in ("GetTask", "ListTasks", "CancelTask", "SubscribeToTask", "tasks/get", "tasks/cancel", "tasks/resubscribe"):
        older = {"A2A-Version": "0.3"} if method[0].islower() else {}
        said = _call(live_server, method, {} if method == "ListTasks" else {"id": task}, **mine, **older).text
        assert f"{V1}/tasks" in said and '"result"' not in said, (method, said)
        assert older or "UNSUPPORTED_OPERATION" in said, said
    assert "does not support" in _call(live_server, "GetExtendedAgentCard", {}, **mine).text


@pytest.mark.parametrize("missing", ["Collab-Protocol-Major", "Collab-Version", "Authorization", ""])
def test_the_three_headers_it_names_are_the_ones_needed(live_server, missing):
    message = {"message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "from a stock client"}]}}
    headers = {"Authorization": f"Bearer {live_server['host_token']}", "Collab-Protocol-Major": "2", "Collab-Version": "2.0.0"}
    headers.pop(missing, None)
    status = _call(live_server, "SendMessage", message, **headers).status_code
    assert status == (200 if not missing else 401 if missing == "Authorization" else 426)
