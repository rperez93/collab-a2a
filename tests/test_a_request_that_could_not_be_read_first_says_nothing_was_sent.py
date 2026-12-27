"""`collab intake` with the hub out of reach says what is so: nobody was looked up, and nothing was sent.

`new --to ann` said «nobody here is called ann» where the hub had not answered at all. The steps that first read the request
said that they could not, and not that nothing had gone, so nobody could tell whether to type them again. The hub that does not
answer is a port of loopback where nobody listens; the one that answers is a real one.
"""
from __future__ import annotations

import socket
from types import SimpleNamespace

import pytest

from collab import intake_cli
from collab.client.operations import Outbox

ID = "in_" + "a" * 24


@pytest.fixture
def nowhere():
    """Bound and never listening: the connection is refused, and nobody else can take the port meanwhile."""
    port = socket.socket()
    port.bind(("127.0.0.1", 0))
    yield f"http://127.0.0.1:{port.getsockname()[1]}"
    port.close()


def _run(tmp_path, capsys, url, action, token="t", **given):
    profile = SimpleNamespace(dir=tmp_path, url=url, token=token, session_id="", name="bob", participant_id="p_bob", room="general")
    status = intake_cli.run(SimpleNamespace(**{"intake_action": action, "id": ID, "to": None, **given}), profile)
    said = capsys.readouterr()
    box = Outbox(tmp_path)
    return status, said.out + said.err, box.figures()["queued"] if box.path.exists() else 0


def test_a_hub_that_does_not_answer_has_not_said_that_nobody_has_the_name(tmp_path, capsys, nowhere):
    status, said, queued = _run(tmp_path, capsys, nowhere, "new", text="look at the totals", to="ann")
    assert (status, queued) == (1, 0)
    assert "nobody here is called" not in said
    assert "cannot look up ann" in said and said.count("othing was sent") == 1


def test_only_a_hub_that_answered_says_that_nobody_has_the_name(tmp_path, capsys, live_server):
    status, said, queued = _run(tmp_path, capsys, live_server["base"], "new", token=live_server["host_token"],
                                text="look at the totals", to="ann")
    assert (status, queued) == (1, 0) and "nobody here is called ann" in said


@pytest.mark.parametrize("action, given", [
    ("claim", {}), ("ask", {"question": "which?"}), ("answer", {"question_id": "q_1", "text": "all"}),
    ("ready", {"objective": "o", "check": ["c"]}), ("change", {"text": "other words"}), ("cancel", {"reason": "over"})])
def test_a_step_that_could_not_read_the_request_says_that_nothing_was_sent(tmp_path, capsys, nowhere, action, given):
    status, said, queued = _run(tmp_path, capsys, nowhere, action, **given)
    assert (status, queued) == (1, 0) and said.count("othing was sent") == 1, said


@pytest.mark.parametrize("action", ["list", "show"])
def test_a_command_that_only_reads_says_nothing_of_sending(tmp_path, capsys, nowhere, action):
    """It would have been asked what it had meant to send."""
    status, said, _ = _run(tmp_path, capsys, nowhere, action)
    assert status == 1 and "cannot" in said and not said.strip().endswith("nothing was sent")


@pytest.mark.parametrize("reason", ["no answer", "cannot reach this session's host: Nothing was sent to it"])
def test_it_is_said_once(reason):
    from collab.client import intake
    assert intake.unsent(reason).lower().count("nothing was sent") == 1
