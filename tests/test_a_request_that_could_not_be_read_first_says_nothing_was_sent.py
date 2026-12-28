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
from collab.client import intake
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


def _endings(said):
    """However the client's own reason puts it (`client/unreached.py`)."""
    return sum(said.lower().count(ending) for ending in intake.UNSENT)


def _of_the_host(said):
    """THE TRUE REASON. Nobody answered there, which says nothing about versions, and this told people to upgrade the host."""
    return "nothing listens there" in said and "required on both sides" not in said and "2.0.0" not in said


def test_a_hub_that_does_not_answer_has_not_said_that_nobody_has_the_name(tmp_path, capsys, nowhere):
    status, said, queued = _run(tmp_path, capsys, nowhere, "new", text="look at the totals", to="ann")
    assert (status, queued) == (1, 0)
    assert "nobody here is called" not in said
    assert "cannot look up ann" in said and _endings(said) == 1 and _of_the_host(said)


def test_only_a_hub_that_answered_says_that_nobody_has_the_name(tmp_path, capsys, live_server):
    status, said, queued = _run(tmp_path, capsys, live_server["base"], "new", token=live_server["host_token"],
                                text="look at the totals", to="ann")
    assert (status, queued) == (1, 0) and "nobody here is called ann" in said


@pytest.mark.parametrize("action, given", [
    ("claim", {}), ("ask", {"question": "which?"}), ("answer", {"question_id": "q_1", "text": "all"}),
    ("ready", {"objective": "o", "check": ["c"]}), ("change", {"text": "other words"}), ("cancel", {"reason": "over"})])
def test_a_step_that_could_not_read_the_request_says_that_nothing_was_sent(tmp_path, capsys, nowhere, action, given):
    status, said, queued = _run(tmp_path, capsys, nowhere, action, **given)
    assert (status, queued) == (1, 0) and _endings(said) == 1 and _of_the_host(said), said


@pytest.mark.parametrize("action", ["list", "show"])
def test_a_command_that_only_reads_says_nothing_of_sending(tmp_path, capsys, nowhere, action):
    """It would have been asked what it had meant to send."""
    status, said, _ = _run(tmp_path, capsys, nowhere, action)
    assert status == 1 and "cannot" in said and not said.strip().endswith("nothing was sent") and _of_the_host(said)


@pytest.mark.parametrize("reason", ["no answer", "cannot reach this session's host: Nothing was sent to it",
                                    "cannot reach this session's host at http://h: nothing listens there. Nothing of yours was sent",
                                    "cannot reach this session's host at http://h: nothing listens there. This request was not sent"])
def test_it_is_said_once(reason):
    assert _endings(intake.unsent(reason)) == 1


# -- the same lookup, in the commands beside it ------------------------------------------------------------------------------

@pytest.mark.parametrize("argv", [["worker", "send", "--to", "ann", "go on"], ["remote", "targets", "--to", "ann"]])
def test_a_command_that_looks_a_name_up_ends_in_a_sentence_and_not_in_a_traceback(tmp_path, capsys, monkeypatch, nowhere, argv):
    """What the client raises for a hub out of reach is no `OSError`, and nothing here caught it."""
    from collab import cli
    profile = SimpleNamespace(dir=tmp_path, url=nowhere, token="t", session_id="", name="bob", participant_id="p_bob", room="general")
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)
    assert cli.main(argv) == 1
    said = capsys.readouterr()
    assert "[fail]" in said.out + said.err and _of_the_host(said.out + said.err) and _endings(said.out + said.err) == 1


def test_bring_gives_the_whole_reason(monkeypatch, tmp_path):
    """It was cut at 200 characters, and with it the end: that nothing was sent."""
    from collab import cli, launch_cli
    from collab.client.hub_client import HubError
    reason = "cannot reach this session's host at http://127.0.0.1:40910: " + "a reason of some length " * 8 + "This request was not sent"

    class Hub:
        def __enter__(self):
            raise HubError(reason)

        def __exit__(self, *_):
            return False
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: SimpleNamespace(dir=tmp_path, session_id="s_1"))
    monkeypatch.setattr(launch_cli, "_hub", lambda profile: Hub())
    monkeypatch.setattr(launch_cli, "_terminal_or_none", lambda *a: (None, None, None))
    told = []
    assert launch_cli.cmd_bring(SimpleNamespace(text=["look"], to="ann"), out=told.append) == 1
    assert told[-1].endswith("This request was not sent")


@pytest.mark.parametrize("argv", [["goal", "cancel", "g_1"], ["decide", "d_1", "--choose", "yes", "--reason", "r"]])
def test_the_commands_beside_it_say_it_once_too(tmp_path, capsys, monkeypatch, nowhere, argv):
    """Each put «nothing was sent» behind whatever the client had said, and the client says it itself by now."""
    from collab import cli
    profile = SimpleNamespace(dir=tmp_path, url=nowhere, token="t", session_id="", name="bob", participant_id="p_bob", room="general")
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)
    assert cli.main(argv) == 1
    said = capsys.readouterr()
    assert _endings(said.out + said.err) == 1 and _of_the_host(said.out + said.err), said


def test_the_composer_says_it_once_too(tmp_path, nowhere):
    from collab.client.composer import send_chat
    receipt = send_chat(SimpleNamespace(dir=tmp_path, url=nowhere, token="t", session_id="", name="bob", participant_id="p_bob", room="general"),
                        "are you there?", room="general")
    assert not receipt.ok and _endings(receipt.detail) == 1 and _of_the_host(receipt.detail)
