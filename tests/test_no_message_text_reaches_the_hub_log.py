"""No message text reaches hub.log, refused or accepted, nor an issue draft.

`collab logs` prints hub.log's tail to a person, who may paste it anywhere,
and `collab issue` assembles a file meant to be posted. The A2A SDK's JSON-RPC
dispatcher logs whole request bodies at DEBUG — measured: one 8,178-character
record for a refused 8,001-character message — so this runs a REAL hub
process, plants a marker in a message refused for each reason and in one that
is accepted, and requires every marker absent from the hub's log files and
from an issue draft built afterwards. Found by a check, not a leak: the hub
runs at INFO and nothing leaked; the SDK's loggers are now pinned at WARNING
(`daemon_files.CONTENT_LOGGERS`) so that a future debug switch cannot change
that.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

import collab

SRC = str(Path(collab.__file__).resolve().parent.parent)
MARKERS = ("zqLONGmark", "zqKINDmark", "zqTARGETmark", "zqRESTmark", "zqOKmark")


def test_no_marker_reaches_hub_log_or_an_issue_draft(tmp_path, monkeypatch):
    from collab.server.session import create_session
    from collab.server.tunnel import free_port
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_NO_TUNNEL", "1")
    cfg = create_session("alice", free_port())
    log = Path(cfg.dir) / "hub-under-test.log"
    env = {**os.environ, "PYTHONPATH": SRC}
    with open(log, "w") as out:
        hub = subprocess.Popen([sys.executable, "-m", "collab.hub_main", cfg.session_id],
                               stdout=out, stderr=out, env=env, start_new_session=True)
    try:
        headers = {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
                   "Authorization": f"Bearer {cfg.host_token}", "A2A-Version": "1.0"}
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                if httpx.get(cfg.local_url + "/ext/collab/v1/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.1)

        def a2a(part):
            return httpx.post(cfg.local_url + "/a2a", headers=headers, timeout=10, json={
                "jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": {
                    "messageId": f"m{time.time_ns()}", "role": "ROLE_USER", "parts": [part]}}})
        a2a({"text": f"{MARKERS[0]} " + "x" * 8001})                       # too long
        a2a({"data": {"collab": "v1", "kind": "system", "text": MARKERS[1]},
             "mediaType": "application/json"})                              # a kind a client may not send
        a2a({"data": {"collab": "v1", "kind": "chat", "text": MARKERS[2], "to": "nobody"},
             "mediaType": "application/json"})                              # an unknown target
        httpx.post(cfg.local_url + "/ext/collab/v1/messages", headers=headers,
                   json={"text": f"{MARKERS[3]} " + "y" * 8001})            # too long, REST door
        assert a2a({"text": f"{MARKERS[4]} hello"}).status_code == 200      # accepted
        time.sleep(1.0)
    finally:
        if hub.poll() is None:
            hub.terminate()
            hub.wait(10)
    logs = "".join(p.read_text(errors="replace") for p in Path(cfg.dir).rglob("*.log"))
    assert logs, "the hub wrote no log at all, so this proves nothing"
    for marker in MARKERS:
        assert marker not in logs, f"{marker} reached a hub log"

    from collab import cli
    from collab.config import SessionProfile
    profile = SessionProfile(session_id=cfg.session_id, url=cfg.local_url, name="alice",
                             host_name="alice", token=cfg.host_token, home=cfg.home)
    draft = cli._issue_body(profile)
    for marker in MARKERS:
        assert marker not in draft, f"{marker} reached the issue draft"


def test_the_sdks_loggers_stay_at_warning_whatever_the_process_level(monkeypatch):
    from collab.client import daemon_files
    root = logging.getLogger()
    before = root.level
    try:
        daemon_files.setup_logging(logging.DEBUG)
        assert logging.getLogger("a2a.server.routes.jsonrpc_dispatcher").getEffectiveLevel() \
            == logging.WARNING
    finally:
        root.setLevel(before)
        logging.getLogger("a2a").setLevel(logging.NOTSET)
