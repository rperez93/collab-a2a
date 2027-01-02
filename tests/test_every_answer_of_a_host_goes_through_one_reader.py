"""A read of a host with no bound is written in one line, `client.post(...)`, and looks like any other.

Of the twenty places that read one, six of the listener's own posts, the upload, a refused download and the feed had none after the round that
was to bound them all: they were not looked for. This looks, in the syntax of every module, and the list below says who may read by itself and why."""

from __future__ import annotations

import ast
from pathlib import Path

import collab

SRC = Path(collab.__file__).resolve().parent
OPENS = {"stream", "aconnect_sse", "connect_sse"}
READS = {"iter_raw", "iter_bytes", "iter_text", "iter_lines", "iter_sse", "aiter_raw", "aiter_bytes", "aiter_text", "aiter_lines", "aiter_sse", "aread"}
WHOLE = {"get", "post", "put", "patch", "delete", "head", "options", "request"}

#: (module, function): why it reads by itself.
ALLOWED = {
    ("client/bounded_answer.py", "request"): "the reader",
    ("client/bounded_answer.py", "taken"): "the reader",
    ("client/bounded_answer.py", "ask"): "the reader",
    ("client/bounded_answer.py", "events"): "the reader, for the feed",
    ("client/hub_client.py", "_bounded_request"): "counts as it reads, under the reader's clock",
    ("client/hub_client.py", "_submit"): "the same, for operations",
    ("client/hub_client.py", "_coded"): "the same, for refusals with a code",
    ("client/hub_client.py", "download_file"): "onto the disk and never into memory, under the clock and `MAX_FILE_BYTES`",
    ("client/approval.py", "_call"): "counts as it reads, under the clock",
    ("client/composer.py", "_post"): "the same",
    ("client/daemon.py", "_stream_once"): "opens the feed; `begun` and `events` read it",
    ("client/daemon.py", "_fetch_skills_once"): "the skill lists: capped as they come, ten seconds for the whole",
    ("client/worker_service.py", "acknowledge"): "reads the head alone, within `wait_for`",
    ("client/worker_service.py", "send"): "capped as it comes, within `wait_for`",
    ("client/worker_service.py", "read"): "the sentence of a refusal: `WHY_MOST` of it as it comes, `WHY_SECONDS` for the whole, and nothing that is packed",
    ("client/passkey_adapter.py", "exchange"): "capped as it comes, five seconds for the whole",
    ("client/asks_first.py", "ask"): "who the host is: capped, five seconds for the whole",
    ("compatibility.py", "fetch"): "who the host is: capped, fifteen seconds for the whole",
    ("routes.py", "read"): "the route check: every byte counted under the socket",
    ("server/route_probe.py", "fetch"): "the hub's own public address: capped, and its caller stops waiting",
    ("proxy.py", "handle"): "passes on what comes and keeps nothing of it",
    ("server/a2a_old_names.py", "_process_streaming_request"): "no host's answer: the hub's own, on its way out",
}


def _reads_by_itself(tree):
    """(function, line, what) for each call that opens or reads an answer. The innermost function that has a name."""
    def walk(node, inside):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Call):
                name = child.func.attr if isinstance(child.func, ast.Attribute) else getattr(child.func, "id", "")
                on = ast.unparse(child.func.value) if isinstance(child.func, ast.Attribute) else ""
                last = on.rsplit(".", 1)[-1].lstrip("_")
                if (name in READS or (name in OPENS and last != "request") or (name in WHOLE and last in ("httpx", "http", "client"))
                        or (name == "send" and any(k.arg == "stream" for k in child.keywords))):
                    yield inside, child.lineno, ast.unparse(child.func)
            yield from walk(child, child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else inside)
    return walk(tree, "")


def _found():
    for file in sorted(SRC.rglob("*.py")):
        for function, line, what in _reads_by_itself(ast.parse(file.read_text(encoding="utf-8"))):
            yield str(file.relative_to(SRC)), function, line, what


def test_nobody_reads_a_host_past_the_reader_without_a_reason():
    new = [f"{file}:{line} {what} in {function}" for file, function, line, what in _found() if (file, function) not in ALLOWED]
    assert not new, "read it through collab.client.bounded_answer, or say here why not:\n" + "\n".join(new)


def test_the_list_names_nobody_who_does_not():
    """A reason that outlives its reader would excuse the next one of that name."""
    assert set(ALLOWED) == {(file, function) for file, function, _, _ in _found()}


def test_it_would_see_one():
    for line in ("client.post(url, json=1)", "self._http.post(u)", "httpx.get(u)", "self._client.request('GET', u)", "r.aiter_bytes()", "c.stream('GET', u)",
                 "aconnect_sse(c, 'GET', u)", "client.send(request, stream=True)"):
        assert list(_reads_by_itself(ast.parse(f"async def f():\n    {line}"))), line
    for line in ("row.get('x')", "client.send(envelope)", "snapshot.get('client')", "request.stream()"):
        assert not list(_reads_by_itself(ast.parse(f"async def f():\n    {line}"))), line
