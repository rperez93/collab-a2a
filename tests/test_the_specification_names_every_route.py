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


def _named():
    """The paths it names; in the table of 3.2, after a full one, `/blocks` stands for its sibling."""
    named = {re.sub(r"\{[^}]*\}", "{}", p) for p in re.findall(rf"`(?:[A-Z]+ )?({V1}/[^`? ]*)", SPEC)}
    for line in SPEC[SPEC.index("### 3.2 "):SPEC.index("## 4")].splitlines():
        if line.startswith("|"):
            before = ""
            for path in re.findall(r"`(/[^` ]*)`", line.split("|")[2]):
                before = path if path.startswith(V1) else before.rsplit("/", 1)[0] + path
                named.add(re.sub(r"\{[^}]*\}", "{}", before))
    return named


def test_every_route_of_the_extension_is_named(session):
    named = _named()
    paths = {re.sub(r"\{[^}]*\}", "{}", path) for _, path in _routes(session["app"].routes) if path.startswith(V1 + "/")}
    assert {p for p in paths if p not in named and not p.startswith(f"{V1}/approval/")} == set()
    assert f"{V1}/approval/…" in named and any(p.startswith(f"{V1}/approval/") for p in paths)
    assert {n for n in named if n not in paths and "approval" not in n} == set(), "and none that there is not"


def _call(server, method, params, **headers):
    return httpx.post(f"{server['base']}/a2a", timeout=20, headers={"A2A-Version": "1.0", **headers}, json={
        "jsonrpc": "2.0", "id": 1, "method": method, "params": params})


def test_what_it_says_of_the_task_calls_is_so(live_server):
    mine = request_headers(live_server["host_token"])
    made = httpx.post(f"{live_server['base']}{V1}/tasks", headers=mine, json={"action": "propose", "title": "x"}, timeout=20)
    task = made.json()["task"]["id"]
    for method in ("GetTask", "CancelTask", "SubscribeToTask"):
        assert "not found" in _call(live_server, method, {"id": task}, **mine).text.lower(), method
    assert _call(live_server, "ListTasks", {}, **mine).json()["result"]["tasks"] == []
    assert "does not support" in _call(live_server, "GetExtendedAgentCard", {}, **mine).text


@pytest.mark.parametrize("missing", ["Collab-Protocol-Major", "Collab-Version", "Authorization", ""])
def test_the_three_headers_it_names_are_the_ones_needed(live_server, missing):
    message = {"message": {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": "from a stock client"}]}}
    headers = {"Authorization": f"Bearer {live_server['host_token']}", "Collab-Protocol-Major": "2", "Collab-Version": "2.0.0"}
    headers.pop(missing, None)
    status = _call(live_server, "SendMessage", message, **headers).status_code
    assert status == (200 if not missing else 401 if missing == "Authorization" else 426)
