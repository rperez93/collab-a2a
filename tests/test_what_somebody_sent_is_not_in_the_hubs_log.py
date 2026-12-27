"""The A2A SDK quotes in its log what it could not read, and `collab logs` prints that log to a person who may paste it
anywhere. Shown with 2.5.0: a word in the role of a message that is none was in hub.log. A real hub, and its whole log file."""
from __future__ import annotations

import itertools
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

import collab
from collab.foreign_log import ASKED, SaysNothingOfTheirs, asked

SRC = str(Path(collab.__file__).resolve().parent.parent)
OLD, NEW = "0.3", "1.0"


def _requests(word):
    """(where the word stands, the body, headers): each place that a sender fills, by the old names and by the new."""
    for version, method, role, part in ((OLD, "message/send", "user", {"kind": "text", "text": "x"}), (OLD, "message/stream", "user", {"kind": "text", "text": "x"}),
                                        (NEW, "SendMessage", "ROLE_USER", {"text": "x"}), (NEW, "SendStreamingMessage", "ROLE_USER", {"text": "x"})):
        good = {"messageId": "m", "role": role, "parts": [part]}
        for where, put in (("role", lambda: {"role": word()}), ("a part's text", lambda: {"parts": [{**part, "text": {"a": word()}}]}),
                           ("a part's kind", lambda: {"parts": [{"kind": word()}]}), ("a part that is none", lambda: {"parts": [word()]}),
                           ("parts", lambda: {"parts": word()}), ("a field there is not", lambda: {word(): 1}), ("metadata", lambda: {"metadata": word()}),
                           ("a value in metadata", lambda: {"role": 7, "metadata": {"a": word()}}), ("a key in metadata", lambda: {"role": 7, "metadata": {word(): 1}}),
                           ("the message's id", lambda: {"messageId": {"a": word()}}), ("the message", None),
                           ("too long", lambda: {"parts": [{**part, "text": word() + "x" * 8001}]})):
            message = {**good, **put()} if put else word()
            yield f"{method}: {where}", {"jsonrpc": "2.0", "id": 1, "method": method, "params": {"message": message}}, {"A2A-Version": version}
        yield f"{method}: params", {"jsonrpc": "2.0", "id": 1, "method": method, "params": word()}, {"A2A-Version": version}
        yield f"{method}: the call's id", {"jsonrpc": "2.0", "id": word(), "method": method, "params": {"message": {**good, "role": 7}}}, {"A2A-Version": version}
        yield f"{method}: a version", {"jsonrpc": "2.0", "id": 1, "method": method, "params": {"message": good}}, {"A2A-Version": word()}
        yield f"{method}: an extension", {"jsonrpc": "2.0", "id": 1, "method": method, "params": {"message": {**good, "role": 7}}}, {"A2A-Version": version, "A2A-Extensions": word(), "X-A2A-Extensions": word()}
    for old, new in (("tasks/get", "GetTask"), ("tasks/cancel", "CancelTask"), ("tasks/resubscribe", "SubscribeToTask")):
        for version, method in ((OLD, old), (NEW, new)):
            yield f"{method}: id", {"jsonrpc": "2.0", "id": 1, "method": method, "params": {"id": word()}}, {"A2A-Version": version}
            yield f"{method}: no id", {"jsonrpc": "2.0", "id": 1, "method": method, "params": {"id": [word()]}}, {"A2A-Version": version}
    yield "the method", {"jsonrpc": "2.0", "id": 1, "method": word(), "params": {}}, {"A2A-Version": NEW}
    yield "a method that is no text", {"jsonrpc": "2.0", "id": 1, "method": [word()]}, {"A2A-Version": NEW}
    yield "the protocol", {"jsonrpc": word(), "id": 1, "method": "SendMessage"}, {"A2A-Version": NEW}
    yield "a batch", [word()], {"A2A-Version": NEW}
    yield "no JSON", '{"text": "' + word() + '" oh', {"A2A-Version": NEW}


def test_no_word_of_a_request_is_in_the_hubs_log_wherever_it_stood(tmp_path, monkeypatch):
    from collab.server.session import create_session
    from collab.server.tunnel import free_port
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_NO_TUNNEL", "1")
    cfg = create_session("alice", free_port())
    log, count, planted = Path(cfg.dir) / "hub-under-test.log", itertools.count(), {}
    with open(log, "w") as out:
        hub = subprocess.Popen([sys.executable, "-m", "collab.hub_main", cfg.session_id], stdout=out, stderr=out,
                               env={**os.environ, "PYTHONPATH": SRC}, start_new_session=True)
    try:
        base, until = f"{cfg.local_url}/a2a", time.monotonic() + 20
        while True:
            try:
                if httpx.get(cfg.local_url + "/ext/collab/v1/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                assert time.monotonic() < until and hub.poll() is None
                time.sleep(0.1)
        headers = {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {cfg.host_token}",
                   "Content-Type": "application/json"}
        here = []

        def word():
            here.append(f"zq{next(count):04d}mark")
            return here[-1]
        for where, body, more in _requests(word):
            planted.update(dict.fromkeys(here, where))
            here.clear()
            for path in (base, cfg.local_url + "/rest/message:send"):
                httpx.post(path, headers={**headers, **more}, timeout=10, content=body if isinstance(body, str) else json.dumps(body))
        time.sleep(1.0)
    finally:
        if hub.poll() is None:
            hub.terminate()
            hub.wait(10)
    planted.update(dict.fromkeys(here, "the last"))
    # EVERY FILE BUT THE DATABASE, which is where an accepted message belongs: the records of `diagnostics` are logs too.
    text = "".join(p.read_text(errors="replace") for p in Path(cfg.dir).rglob("*") if p.is_file() and not p.name.startswith("hub.db"))
    seen = {mark: where for mark, where in planted.items() if mark in text}
    assert len(planted) > 60 and not seen, f"{len(seen)} of {len(planted)} are in the log: {sorted(set(seen.values()))}"
    # AND WHAT A PERSON LOOKS FOR IS THERE: the way, the size, the kind of error, the field, and where it was.
    for says in ("ValidationError at params.message.role (", "ParseError at message.role (", "; POST /a2a, ", " bytes", "answered -32602", "jsonrpc_adapter.py:"):
        assert says in text, f"{says!r} is not said:\n" + text[-3000:]


def _record(name, error=None, msg="quotes %s and %s", args=("zqAmark", -32603)):
    try:
        raise error or ValueError("zqBmark")
    except Exception as exc:                            # noqa: BLE001
        return logging.LogRecord(name, logging.ERROR, "/x/new.py", 12, msg, args, (type(exc), exc, exc.__traceback__), "does")


@pytest.mark.parametrize("name", ["a2a", "a2a.server.a_logger_of_the_next_version"])
def test_a_logger_of_the_sdk_that_nobody_has_seen_yet_quotes_nothing_either(name):
    """The next version brings new ones. By the first word of the name, and by default nothing of the text."""
    record = _record(name, msg="zqCmark put together already", args=None)
    assert SaysNothingOfTheirs().filter(record)
    said = logging.Formatter("%(message)s").format(record)
    assert "mark" not in said and "ValueError" in said and "a2a" in said and ":12 does" in said, said
    ours = _record("collab.hub")
    assert SaysNothingOfTheirs().filter(ours) and "zqAmark" in logging.Formatter("%(message)s").format(ours), "collab's own are as they were"


def test_it_is_bound_where_every_logger_passes(tmp_path):
    """In a process of its own, as the hub sets its log up: a logger nobody named, and the file."""
    code = ("import logging, sys\nfrom collab import foreign_log\nfrom collab.client.daemon_files import setup_logging\nsetup_logging()\nforeign_log.bind()\n"
            "log = logging.getLogger('a2a.brought.by.a.later.version')\n"
            "try: raise ValueError('zqDmark')\nexcept ValueError: log.exception('zqEmark %s', 'zqFmark')\n"
            "logging.getLogger('collab.hub').warning('ours')\n")
    done = subprocess.run([sys.executable, "-c", code], env={**os.environ, "PYTHONPATH": SRC, "HOME": str(tmp_path)}, capture_output=True, text=True, timeout=30)
    assert "mark" not in done.stderr and "a2a.brought.by.a.later.version" in done.stderr and "ours" in done.stderr, done.stderr


def test_of_a_request_only_its_way_and_its_size_are_kept():
    for path, says in (("/a2a", "/a2a"), ("/rest/message:send", "/rest/…"), ("/zqGmark/rest/x", "/…/…"), ("/zqGmark", "/…")):
        asked({"path": path, "method": "zqHmark", "headers": [(b"content-length", b"zqImark")]})
        assert ASKED.get() == ("?", says, "?")
