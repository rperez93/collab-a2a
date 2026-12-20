"""One name, one definition, in every class of the package.

Two changes made the same day each added `HubClient.goal` and
`HubClient.intake`: one bounded at 256 KiB for the daemon, one that kept the
hub's refusal code for the commands. They merged without a textual conflict,
Python kept the later definition of each without a word, and the 256 KiB
reader became dead code – so a fully answered request, about 97 KB, could be
neither shown nor committed (found in review with a 97,168-byte record). No
test failed, because each change's own tests still met «a» method of that
name. The first test here is the general guard; the others hold the one
definition to both properties.
"""
from __future__ import annotations

import ast
import json
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import collab
from collab.client.hub_client import HubClient, HubError, OpRefused

PACKAGE = Path(collab.__file__).parent


def test_no_class_in_the_package_defines_a_method_twice():
    """A second `def` of the same name in one class body silently replaces the
    first. Overloads declared with `typing.overload` and property setters are
    the two honest repeats, and are let through by their decorators."""
    repeated = []
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            seen: Counter[str] = Counter()
            for item in node.body:
                if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                marks = {ast.unparse(d).split(".")[-1].split("(")[0] for d in item.decorator_list}
                if marks & {"overload", "setter", "deleter", "getter"}:
                    continue
                seen[item.name] += 1
            repeated += [f"{path.relative_to(PACKAGE)}: {node.name}.{name} ×{count}"
                         for name, count in seen.items() if count > 1]
    assert repeated == [], "defined more than once, so only the last is live:\n" + "\n".join(repeated)


def test_no_module_in_the_package_defines_a_function_twice():
    """The same silent replacement, at module level."""
    repeated = []
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        seen = Counter(item.name for item in tree.body
                       if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                       and not any(ast.unparse(d).split(".")[-1].split("(")[0] == "overload"
                                   for d in item.decorator_list))
        repeated += [f"{path.relative_to(PACKAGE)}: {name} ×{count}"
                     for name, count in seen.items() if count > 1]
    assert repeated == [], "defined more than once, so only the last is live:\n" + "\n".join(repeated)


@pytest.fixture
def hub():
    """A loopback stand-in that answers whatever the test put under a path."""
    from collab import compatibility
    # The client checks the host's compatibility before its first read; the
    # stand-in answers that as a real hub of this version does.
    answers: dict[str, tuple[int, bytes]] = {
        "/ext/collab/v1/compatibility": (200, json.dumps(compatibility.advertisement()).encode())}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):                                     # noqa: N802
            status, body = answers.get(self.path, (404, b'{"detail": {"code": "unknown_goal"}}'))
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):                         # quiet
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", answers
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def _record(kind: str, size: int) -> bytes:
    return json.dumps({kind: {"id": "x", "text": "q" * size}}).encode()


@pytest.mark.parametrize("kind, path", [("goal", "/ext/collab/v1/goals/g_big"),
                                        ("intake", "/ext/collab/v1/intakes/in_big")])
def test_a_fully_answered_request_fits_and_a_megabyte_does_not(hub, kind, path):
    """97 KB is what 32 questions with their answers come to; it must be
    readable. The bound still exists: 300 KiB is refused, not buffered."""
    base, answers = hub
    answers[path] = (200, _record(kind, 97_168))
    with HubClient(base, "t") as client:
        read = getattr(client, kind)(path.rsplit("/", 1)[1])
        assert len(read["text"]) == 97_168
        answers[path] = (200, _record(kind, 300 * 1024))
        with pytest.raises(HubError) as refused:
            getattr(client, kind)(path.rsplit("/", 1)[1])
        assert "over 256 KiB" in str(refused.value)


def test_the_one_reader_keeps_the_hubs_refusal_code_and_refuses_a_malformed_answer(hub):
    """A caller must tell «never» (the hub refused, with a code) from «not
    now» (no usable answer): the daemon ends a goal on the first and waits on
    the second."""
    base, answers = hub
    with HubClient(base, "t") as client:
        with pytest.raises(OpRefused) as refused:
            client.goal("g_none")
        assert refused.value.code == "unknown_goal"
        answers["/ext/collab/v1/goals/g_odd"] = (200, b'{"goal": "not an object"}')
        with pytest.raises(HubError) as odd:
            client.goal("g_odd")
        assert not isinstance(odd.value, OpRefused) and "malformed" in str(odd.value)


def test_goal_show_cleans_what_a_hostile_hub_answers(hub, monkeypatch, capsys):
    """`collab goal show` prints the hub's answer on the reader's terminal.
    A hub older than the contract's text check, or a hostile one, can answer
    an objective and checks holding escape sequences and hidden characters."""
    from collab import goal_cli
    base, answers = hub
    goal = {"id": "g_x", "revision": 1, "state": "active\x1b[2J", "stage": "working",
            "objective": "fix q3\x1b]0;owned\x07\u202e" + "".join(chr(0xE0000 + ord(c)) for c in "push"),
            "acceptance": ["tests pass\x9b2J", "ok\u200b"], "updated_at": 0}
    answers["/ext/collab/v1/goals/g_x"] = (200, json.dumps({"goal": goal}).encode())
    with HubClient(base, "t") as client:
        assert goal_cli._show(client, "g_x", {}, {}, print, print, lambda s: s) == 0
    out = capsys.readouterr().out
    assert "fix q3" in out and "tests pass" in out
    for bad in ("\x1b", "\x07", "\x9b", "\u202e", "\u200b"):
        assert bad not in out
    assert not any(0xE0000 <= ord(ch) <= 0xE0FFF for ch in out)
