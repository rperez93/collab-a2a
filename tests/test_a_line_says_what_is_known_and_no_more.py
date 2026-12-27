"""Small lines that said more than was known, or something that was not so. Each was read in a session of its own, on 2026-12-27."""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from collab import cli
from collab.client.daemon_files import DaemonPaths
from collab.config import SessionProfile


@pytest.fixture
def ann(live_server, tmp_path, monkeypatch):
    """A member with a profile of her own, as `collab join` leaves it; no listener runs. `bob` is there too."""
    store = live_server["store"]
    for name in ("ann", "bob"):
        store.add_participant(name, f"{name}-token", meta={"orchestration": 1})
    me = next(p for p in store.participants() if p.name == "ann")
    profile = SessionProfile(session_id="s_test", url=live_server["base"], name="ann", host_name="alice", token="ann-token",
                             home=str(tmp_path / "ann"), participant_id=me.id)
    profile.save(make_current=False)
    for asks in ("_require_profile", "_require_own_profile"):
        monkeypatch.setattr(cli, asks, lambda args, _p=profile: _p)
    monkeypatch.setattr(cli, "_to_here", lambda *a: None)
    return profile


def _runs(capsys, *words):
    args = cli.build_parser().parse_args(list(words))
    status = args.func(args)
    out = capsys.readouterr()
    return status, out.out, out.err


# -- who is there -----------------------------------------------------------------------------------------------

#: Those that ask the hub who has the name, up to the name.
NAMING = {"intake": ("intake", "new", "x", "--to"), "bring": ("bring", "x", "--to"), "inquire": ("inquire", "presence", "--to")}


@pytest.mark.parametrize("which", sorted(NAMING))
def test_with_the_host_away_nobody_says_that_a_name_is_not_there(ann, capsys, which):
    """«nobody here is called bob» OF SOMEBODY WHO WAS: the roster had not been read. With the host there it is so, and says what to type."""
    words = NAMING[which]
    status, *said = _runs(capsys, *words, "zoe")
    assert status == 1 and "nobody here is called zoe: `collab who` names those who are; nothing was sent or queued" in "".join(said)
    ann.url = "http://127.0.0.1:9"
    status, *said = _runs(capsys, *words, "bob")
    assert status == 1 and "cannot look up bob (" in "".join(said) and "nobody here is called" not in "".join(said)


# -- a listener that is stopped ----------------------------------------------------------------------------------

@pytest.mark.parametrize("words", [("recv", "--notice"), ("recv",), ("recv", "--json")])
def test_reading_with_the_listener_stopped_says_so_and_ends_well(ann, capsys, monkeypatch, words):
    """IT PRINTED NOTHING, as in a quiet conversation, and nobody looked for the listener. Not on the output, which a program reads, and with status 0: a
    hook or a loop on it does not end over this."""
    assert _runs(capsys, *words) == (0, "", "the listener is not running, and nothing arrives here until it does: `collab daemon start`\n")
    monkeypatch.setattr(cli, "is_running", lambda profile: 4711)
    assert _runs(capsys, *words) == (0, "", "")


# -- how long ----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("since, says", [(60, "time left        9m\n"), (599, "time left        1s\n"), (601, "time left        expired\n")])
def test_what_is_left_of_a_proposal_is_not_ago(ann, capsys, monkeypatch, since, says):
    """«time left  9m ago» of one that had nine minutes left."""
    now = time.time()
    monkeypatch.setattr(cli, "time", SimpleNamespace(**{**vars(time), "time": lambda: now}))
    monkeypatch.setattr(cli, "config_new_consensus_minutes", lambda: 10)
    monkeypatch.setattr(cli, "_roster_now", lambda profile: [{"id": "p_bob", "name": "bob"}])
    monkeypatch.setattr(cli, "_open_proposal", lambda profile: {"id": "fs_1", "by": "ann", "by_id": "p_ann", "reason": "", "at": now - since, "votes": {}})
    assert says in _runs(capsys, "new", "--status")[1]


def test_no_line_says_ago_twice_or_of_what_has_lasted():
    """The three others that were made of the same words: «last delivered 5m ago ago», «declined for 3m ago» and «up 5m ago»."""
    from pathlib import Path
    source = Path(cli.__file__).read_text(encoding="utf-8")
    assert cli._span(300) == "5m" and cli._ago_seconds(300) == "5m ago"
    assert "_ago_seconds(time.time() - delivered)} ago" not in source and "declined for {_ago_seconds" not in source and "up {_ago_seconds" not in source


# -- a task that changes hands -----------------------------------------------------------------------------------

@pytest.mark.parametrize("change, text, line", [("handoff", "T_1 was offered to you", "T_1 was offered on"), ("release", "T_1 is no longer yours", "T_1 was let go"),
                                                ("accept", "T_1 is no longer yours", "T_1 was taken over")])
def test_a_task_that_changes_hands_is_told_without_empty_brackets(change, text, line):
    """«bob ownership: T_1 was offered to you []»: a state stood in the brackets, and this message has none."""
    from collab.protocol import KIND_TASK, Envelope, task_line
    body = {"action": "ownership", "id": "T_1", "change": change, "previous_owner_id": "p_1", "handoff_to_id": "", "by_host": False}
    assert Envelope(kind=KIND_TASK, sender="bob", sender_id="p_bob", text=text, body=body).render_line() == f"[task T_1] bob: {text}"
    assert task_line(body) == line, "and in no word of the protocol's"


# -- a board on which everything is done --------------------------------------------------------------------------

def test_a_board_with_everything_done_is_not_an_empty_one(ann, capsys):
    """«no tasks yet» of a board with every task finished. CLOSED, and not «finished or cancelled»: one that failed is neither."""
    assert "no tasks yet" in _runs(capsys, "task", "list", "--open")[1]
    _runs(capsys, "task", "propose", "tidy up")
    _runs(capsys, "task", "propose", "tidy down")
    rows = cli._client(ann).__enter__().tasks()
    assert "tidy up" in _runs(capsys, "task", "list", "--open")[1]
    for row, ends in zip(rows, ("cancel", "fail")):
        _runs(capsys, "task", "claim", "--id", row["id"])
        assert _runs(capsys, "task", ends, "--id", row["id"])[0] == 0
    assert "no open tasks; 2 closed — `collab task list` has them" in _runs(capsys, "task", "list", "--open")[1]
    assert "tidy up" in _runs(capsys, "task", "list")[1]


# -- the worker's own sending --------------------------------------------------------------------------------------

def test_a_message_through_the_worker_to_a_name_that_is_not_there_is_refused_in_words(ann, capsys, monkeypatch):
    """`collab worker send --to zoe` ENDED IN A TRACEBACK. It is the one subcommand of the worker's that asks the hub and did not take its refusal
    (`off` asks too, and does). Status 1, as its other refusals, and nothing waits in the outbox."""
    from collab import worker
    monkeypatch.setattr(worker.Store, "enabled", lambda self: True)
    status, *said = _runs(capsys, "worker", "send", "--to", "zoe", "x")
    assert status == 1 and "nobody here is called zoe: `collab who` names those who are; nothing was sent or queued" in "".join(said)
    ann.url = "http://127.0.0.1:9"
    status, *said = _runs(capsys, "worker", "send", "--to", "bob", "x")
    assert status == 1 and "cannot look up bob (" in "".join(said)
    assert worker.Store(ann.dir).outbox() == []
