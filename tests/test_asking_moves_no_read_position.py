"""`collab ask` is a read: it answers from timeline rows and moves nothing (M5.2).

Plan 4.10: «Asking is read-only … Inbox read positions and work are
untouched.» These tests drive `collab ask` against a real hub and hold:

* every file in the profile directory — the inbox and its read position, the
  feed's position, the «since you left» visit mark — is byte-for-byte the
  same after an ask; only `--since-last` moves the visit mark, and only it;
* the first line says which intent was picked, and a question no rule
  matches says so instead of answering something adjacent;
* a hostile objective or name reaches the terminal cleaned, as data;
* `--json` prints the rows used and the coverage seq;
* a long record is read within its bounds and the answer says where it
  stopped; a dead hub, a silent one and a flooding one each end in one plain
  line and exit 1. Measured on this machine (2026-12-19, two runs): a
  refused port 0.006–0.007 s wall and CPU; a silent server 5.01 s wall —
  the client's 5 s read timeout — for 0.014–0.016 s CPU and 640 KiB of
  peak memory; a flooding server, which passes the compatibility check and
  then never stops, 0.011–0.014 s wall, ended at the 1 MiB page cap, peak
  memory grown 2.4–2.8 MiB.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import resource
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import cli, memory_cli
from collab import orchestration_schema as schema
from collab.client.hub_client import HubClient
from collab.client.inbox import Inbox
from collab.protocol import Envelope, KIND_CHAT


def _parse(*argv):
    parser = argparse.ArgumentParser()
    memory_cli.add_parser(parser.add_subparsers(), lambda p: None, func=None)
    return parser.parse_args(["ask", *argv])


@pytest.fixture()
def world(live_server, monkeypatch, tmp_path):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    store = live_server["store"]
    store.set_policy("shared", set_by="test")
    people = {n: store.add_participant(n, f"{n}-token", meta={"orchestration": 1})
              for n in ("ann", "bob", "cal")}
    monkeypatch.setattr(cli, "_client",
                        lambda profile: HubClient(live_server["base"], "ann-token"))

    def op(who, kind, body, **extra):
        with HubClient(live_server["base"], f"{who}-token") as hub:
            return hub.submit_op({"op_id": schema.new_op_id(), "kind": kind,
                                  "session": "s_test", "body": body, **extra})["operation"]

    goal = op("ann", "goal.set", {"objective": "ship the q3 report"},
              target={"participant": people["bob"].id})["goal_id"]
    op("cal", "goal.revise", {"goal_id": goal, "objective": "ship q3 and q4",
                              "reason": "q4 is due too"}, expected_revision=1)
    op("bob", "goal.progress", {"goal_id": goal, "revision": 2, "stage": "blocked",
                                "note": "need the ledger access"})
    op("cal", "assignments.pause", {"reason": "prod incident"})

    profile = SimpleNamespace(dir=tmp_path / "ann", session_id="s_test", name="ann",
                              participant_id=people["ann"].id)
    profile.dir.mkdir()
    inbox = Inbox(profile.dir)
    inbox.record(Envelope(kind=KIND_CHAT, sender="bob", text="hello", seq=1))
    inbox.close()
    memory_cli.mark_visit(profile, 1)
    return SimpleNamespace(store=store, people=people, goal=goal, profile=profile, op=op)


def _ask(world, *argv) -> int:
    return memory_cli.run(_parse(*argv), world.profile)


def _files(directory: Path) -> dict[str, str]:
    return {str(p.relative_to(directory)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(directory.rglob("*")) if p.is_file()}


def test_asking_moves_no_read_position(world, capsys):
    before = _files(world.profile.dir)
    for question in ("why did the plan change?", "what is blocked?", "pizza"):
        assert _ask(world, question) == 0
    assert _ask(world, "who holds what?", "--json") == 0
    assert _files(world.profile.dir) == before, "inbox, feed position and visit mark untouched"
    capsys.readouterr()
    assert _ask(world, "what is blocked?", "--since-last") == 0
    after = _files(world.profile.dir)
    changed = {k for k in after if after[k] != before.get(k)}
    assert changed == {memory_cli.VISIT_FILE}, "only --since-last moves only the mark"
    assert memory_cli.visit_mark(world.profile) > 1
    assert _ask(world, "what is blocked?", "--since-last") == 0
    assert "since you last asked: nothing new" in capsys.readouterr().out


def test_the_first_line_says_the_intent_and_cites_its_rows(world, capsys):
    assert _ask(world, "why did the plan change?") == 0
    out = capsys.readouterr().out
    assert "reading this as: why the plan changed" in out
    assert "goal.revise" in out and "reason: q4 is due too" in out and "[seq " in out
    # WHOSE CLOCK: the dashboard shows these rows beside its own, which have the local time.
    import re
    assert re.search(r"\d{4}-\d\d-\d\dT\d\d:\d\d UTC ", out), out
    assert "cal" in out and world.people["cal"].id not in out, "today's names, not ids"
    assert "Coverage through seq" in out and "not in the timeline" in out
    assert _ask(world, "what is blocked?") == 0
    out = capsys.readouterr().out
    assert "need the ledger access" in out and "prod incident" in out


@pytest.fixture()
def decided(world):
    """The change put back without evidence, disputed, decided over somebody's dissent, and reopened."""
    world.op("cal", "assignments.resume", {})
    back = world.op("ann", "goal.revise", {"goal_id": world.goal, "objective": "ship the q3 report", "reason": "q4 can wait"},
                    target={"participant": world.people["bob"].id}, expected_revision=2)
    assert back["result"] == "dispute", back
    dispute = back["proposal_id"]
    for name in world.people:
        try:
            world.op(name, "decision.record", {"dispute": dispute, "revision": 1, "chosen": "keep q3 and q4", "rationale":
                     "the board asked for both", "dissent": [world.people["ann"].id], "evidence": [{"id": "run_93", "kind": "test"}]})
            break
        except Exception:                                   # noqa: BLE001 - not the one who decides it
            continue
    else:
        pytest.fail("nobody could decide it")
    world.op("ann", "decision.reopen", {"dispute": dispute, "revision": 1, "reason": "the ledger is late",
                                        "evidence": [{"id": "run_94", "kind": "test"}]})
    world.dispute = dispute
    return world


def test_why_the_plan_changed_includes_what_was_decided_and_who_disagreed(decided, capsys):
    """It said that decisions and dissent are not in the record, long after they were, and left
    them out of the one question they answer (plan 4.10's own example is mostly decisions)."""
    assert _ask(decided, "why did the plan change?") == 0
    out = capsys.readouterr().out
    lines = [x for x in out.splitlines() if "decision.record" in x or "decision.reopen" in x]
    assert len(lines) == 2, out
    for part in ("chosen: keep q3 and q4", "reason: the board asked for both", "dissent ann", "evidence run_93", "[seq "):
        assert part in lines[0], lines[0]
    assert "the ledger is late" in lines[1] and "evidence run_94" in lines[1]
    assert "goal.revise" in out and "decisions and dissent" not in out
    assert "test runs" in out and "chat" in out, "what is still not there is still said"
    # Kept under its goal, so its history has it.
    assert _ask(decided, "why did the plan change?", "--goal", decided.goal) == 0
    assert "decision.record" in capsys.readouterr().out


@pytest.mark.parametrize("question", ["who decided to keep q4?", "what was the decision", "was there any dissent", "is anything disputed?"])
def test_a_question_about_a_decision_is_read_as_one(decided, capsys, question):
    assert _ask(decided, question) == 0
    out = capsys.readouterr().out
    assert "reading this as: what was decided" in out and "keep q3 and q4" in out and "goal.progress" not in out


def test_a_question_no_rule_matches_says_so(world, capsys):
    assert _ask(world, "pizza toppings?") == 0
    out = capsys.readouterr().out
    assert "no rule matched – showing rows that mention: pizza, toppings" in out
    assert "nothing in the record answers that" in out


def test_hostile_text_reaches_the_terminal_cleaned(world, capsys):
    from collab.server import memory
    memory.catch_up(world.store)
    with world.store._lock:
        world.store._db.execute("UPDATE participants SET name=? WHERE id=?",
                                ("b\x1b[2Job\u202e", world.people["bob"].id))
        row = world.store._db.execute(
            "SELECT seq, detail FROM timeline WHERE kind='goal.progress'").fetchone()
        detail = json.loads(row["detail"]) | {"note": "x\x1b]0;owned\x07y\u2066z\rforged"}
        world.store._db.execute("UPDATE timeline SET detail=? WHERE seq=?",
                                (json.dumps(detail), row["seq"]))
        world.store._db.commit()
    assert _ask(world, "what is blocked?") == 0
    out = capsys.readouterr().out
    assert not any(c in out for c in "\x1b\x07\u202e\u2066\r")
    assert "b[2Job" in out and "x]0;ownedyzforged" in out


def test_json_prints_the_rows_used_and_the_coverage(world, capsys):
    assert _ask(world, "why did the plan change?", "--json") == 0
    said = json.loads(capsys.readouterr().out)
    assert said["intent"] == "changes" and said["complete_to_seq"] > 0
    assert [r["kind"] for r in said["rows"]] == ["goal.revise"]
    assert said["names"][world.people["cal"].id] == "cal"


def test_a_long_record_is_read_within_bounds_and_says_where_it_stopped(world, capsys, monkeypatch):
    monkeypatch.setattr(memory_cli, "PAGE", 1)
    monkeypatch.setattr(memory_cli, "MAX_PAGES", 2)
    assert _ask(world, "what is blocked?") == 0
    assert "stopped reading at seq " in capsys.readouterr().out


# --- a hub that is down, silent, or flooding ----------------------------------

def _serve(behaviour):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    stop = threading.Event()

    def loop():
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except OSError:
                continue
            threading.Thread(target=behaviour, args=(conn, stop), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    return server, stop


def _silent(conn, stop):
    conn.recv(65536)
    stop.wait(30)
    conn.close()


def _flooding(compatibility: bytes):
    """A hub that passes the client's compatibility check — so the flood
    reaches the timeline read, not the handshake — and then never stops."""
    def behaviour(conn, stop):
        request = conn.recv(65536)
        if b"/compatibility" in request.split(b"\r\n", 1)[0]:
            conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: "
                         + str(len(compatibility)).encode() + b"\r\nconnection: close\r\n\r\n"
                         + compatibility)
            conn.close()
            return
        _flood(conn, stop)
    return behaviour


def _flood(conn, stop):
    conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n\r\n")
    chunk = b"[" * 65536
    try:
        while not stop.is_set():
            conn.sendall(chunk)
    except OSError:
        pass
    conn.close()


def _measure(world, base, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_client", lambda profile: HubClient(base, "ann-token"))
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    cpu = time.process_time()
    began = time.monotonic()
    status = _ask(world, "what is blocked?")
    wall = time.monotonic() - began
    out = capsys.readouterr()
    grown_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - rss
    return status, wall, time.process_time() - cpu, grown_kib, out


def test_a_dead_hub_is_one_line_and_exit_1(world, monkeypatch, capsys):
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    status, wall, _, _, out = _measure(world, f"http://127.0.0.1:{port}", monkeypatch, capsys)
    assert status == 1 and wall < 2
    assert out.out == "" and len(out.err.strip().splitlines()) == 1


def test_a_silent_hub_ends_at_the_read_timeout(world, monkeypatch, capsys):
    server, stop = _serve(_silent)
    try:
        status, wall, cpu, _, out = _measure(
            world, f"http://127.0.0.1:{server.getsockname()[1]}", monkeypatch, capsys)
    finally:
        stop.set()
        server.close()
    assert status == 1 and wall < 8 and cpu < 0.5, (wall, cpu)
    assert len(out.err.strip().splitlines()) == 1


def test_a_flooding_hub_ends_at_the_page_cap(world, live_server, monkeypatch, capsys):
    import httpx
    real = httpx.get(live_server["base"] + "/ext/collab/v1/compatibility").content
    server, stop = _serve(_flooding(real))
    try:
        status, wall, cpu, grown_kib, out = _measure(
            world, f"http://127.0.0.1:{server.getsockname()[1]}", monkeypatch, capsys)
    finally:
        stop.set()
        server.close()
    assert status == 1 and wall < 5 and grown_kib < 64 * 1024, (wall, cpu, grown_kib)
    assert "KiB response limit" in out.err
