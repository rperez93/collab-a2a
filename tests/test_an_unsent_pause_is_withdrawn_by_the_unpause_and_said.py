"""A pause that never reached the hub does not arrive after the unpause.

Probed in review (C15): `collab pause` got no answer and stayed queued,
`collab unpause` was answered, and the listener then sent the old pause – the
session ended PAUSED and nobody was told. The outbox now withdraws the unsent
opposite when the later one is queued. This holds the whole path from the
command line: the real parser and `cmd_pause`, the real outbox, a live hub that
is unreachable for the first command and reachable for the second – and that
the person who asked for the pause is TOLD it will not happen.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from collab import cli, launch_cli
from collab.client import operations
from collab.client.hub_client import HubClient, HubError


@pytest.fixture()
def cal(live_server, monkeypatch, tmp_path):
    store = live_server["store"]
    person = store.add_participant("cal", "cal-token", meta={"orchestration": 1})
    store.set_policy("shared", set_by="test")
    profile = SimpleNamespace(name="cal", participant_id=person.id, session_id="s_test",
                              dir=tmp_path / "cal", orchestration=None)
    profile.dir.mkdir()
    reachable = {"yes": True}

    def client(profile=None):
        if not reachable["yes"]:
            raise HubError("connection refused")
        return HubClient(live_server["base"], "cal-token")

    monkeypatch.setattr(cli, "_client", client)
    monkeypatch.setattr(launch_cli, "_hub", client)
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)

    def run(*argv):
        args = cli.build_parser().parse_args(list(argv))
        return args.func(args)

    return SimpleNamespace(store=store, profile=profile, reachable=reachable, run=run,
                           box=operations.Outbox(profile.dir), base=live_server["base"])


def _paused(store) -> bool:
    from collab.server import policy
    return bool(policy.pause_state(store))


def _states(box) -> dict[str, str]:
    import json
    with box._db() as db:
        return {json.loads(text)["kind"]: state
                for text, state in db.execute("SELECT op, state FROM ops")}


def test_the_unpause_withdraws_the_pause_that_never_left_and_says_so(cal, capsys):
    cal.reachable["yes"] = False
    assert cal.run("pause", "the deploy is broken") == 1, "no answer: it is queued, not done"
    assert cal.box.figures()["queued"] == 1
    capsys.readouterr()
    cal.reachable["yes"] = True
    assert cal.run("unpause") == 0
    said = capsys.readouterr().out
    assert "the pause asked at" in said and "had not reached the hub; it is withdrawn" in said
    assert _states(cal.box) == {"assignments.pause": "withdrawn", "assignments.resume": "recorded"}
    assert cal.box.figures()["queued"] == 0, "nothing is left for the listener to send"
    assert not _paused(cal.store), "the session must not end paused"


def test_a_pause_after_an_unsent_unpause_withdraws_that_one_instead(cal, capsys):
    """The same rule the other way round: the last thing asked is what happens."""
    cal.reachable["yes"] = False
    assert cal.run("unpause") == 1
    capsys.readouterr()
    cal.reachable["yes"] = True
    assert cal.run("pause", "prod incident") == 0
    assert "the unpause asked at" in capsys.readouterr().out
    assert _states(cal.box) == {"assignments.resume": "withdrawn", "assignments.pause": "recorded"}
    assert _paused(cal.store)


def test_a_pause_that_was_sent_and_never_answered_is_not_called_unsent(cal, capsys, monkeypatch):
    """The other half: the request WAS put on the wire and no answer came. The
    hub may hold it, so the withdrawal must not claim it «had not reached the
    hub» – and a hub that was simply down (the case above) must not be
    described as «sent and never answered»."""
    from collab.client import hub_client

    def lost(self, op):
        raise HubError("no complete answer within 10 s")

    monkeypatch.setattr(hub_client.HubClient, "submit_op", lost)
    assert cal.run("pause", "prod incident") == 1
    capsys.readouterr()
    monkeypatch.undo()
    monkeypatch.setattr(cli, "_client", lambda profile=None: HubClient(cal.base, "cal-token"))
    monkeypatch.setattr(launch_cli, "_hub", lambda profile=None: HubClient(cal.base, "cal-token"))
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: cal.profile)
    cal.run("unpause")
    said = capsys.readouterr().out
    assert "was sent and never answered" in said and "may already have reached the hub" in said
    assert "had not reached the hub" not in said
