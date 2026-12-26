"""Asking a room of peers to start again, and letting the room decide.

An operator with a new set of tasks wants the whole swarm to start clean. No
agent can be told to by another: a session somebody is mid-task in is not
anybody else's to discard, and there is no participant here whose say-so counts
for more. So it is a PROPOSAL, and the only thing that carries it is agreement.

THERE IS NO COORDINATOR, which is the design and not an omission. Every daemon
sees the same feed, keeps its own copy of the proposal and the votes, and
reaches its own verdict. That is the only arrangement with no single point to
fail — and it is why two daemons can legitimately disagree about who was
connected when the proposal arrived, which is accepted and written down rather
than papered over.

Everything here is matched by PARTICIPANT ID and never by name. A name is a
display string anybody may take; a vote counted under one would let a joiner
agree on somebody else's behalf by renaming themselves, and the thing being
agreed to destroys work.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import time
from pathlib import Path

import pytest

from collab import activity, cli, config as cfg
from collab.client import daemon as d
from collab.client.inbox import Inbox
from collab.config import SessionProfile
from collab.protocol import KIND_CHAT, Envelope, now_iso


@pytest.fixture(autouse=True)
def _own_config(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "global-config.json"))
    cfg._CACHE.clear()
    yield
    cfg._CACHE.clear()


class _Daemon:
    """Enough of a daemon to see a proposal through, and a record of what it did."""

    _note_fresh_session = d.Daemon._note_fresh_session
    _note_a_proposal = d.Daemon._note_a_proposal
    _note_a_vote = d.Daemon._note_a_vote
    _proposal_is_over = d.Daemon._proposal_is_over
    _sent_at = staticmethod(d.Daemon._sent_at)
    _count_who_is_asked = d.Daemon._count_who_is_asked
    _connected_now = d.Daemon._connected_now
    _how_it_came = d.Daemon._how_it_came
    _consensus_reached = d.Daemon._consensus_reached
    _settle_any_proposal = d.Daemon._settle_any_proposal
    _start_a_fresh_session = d.Daemon._start_a_fresh_session
    _say_in_the_room = d.Daemon._say_in_the_room
    _tell_of_a_fresh_session = d.Daemon._tell_of_a_fresh_session
    _heed_a_late_decline = d.Daemon._heed_a_late_decline
    _the_notice_stands = d.Daemon._the_notice_stands
    _take_back_what_was_left = d.Daemon._take_back_what_was_left
    _keep_the_word_true = d.Daemon._keep_the_word_true
    _left_for_a_monitor = _owed_to_the_room = ""
    _fresh_notice, _notice_of = "", None

    def __init__(self, profile, me, others, *, pane=True):
        self.profile = profile
        self.paths = d.DaemonPaths(profile.dir)
        self.snapshot = {"participants":
                         [{"id": who, "name": who, "connected": True}
                          for who in [me, *others]]}
        self._proposal = None
        self._proposed_at = {}
        self._settled = set()
        self._acted_at = {"compact": 0.0, "new": 0.0}
        self._under_since = {"compact": 0.0, "new": 0.0}
        #: What the hub would answer if it were asked now; None where it does not answer.
        self._http, self.hub_says = object(), self.snapshot["participants"]
        self._pane = pane
        self.applied: list[str] = []
        self.said: list[str] = []
        self.published: list[dict] = []
        self.reminded: list[str] = []
        self.waker = _Waker(self.reminded)

    async def _post_chat(self, payload):
        self.said.append(payload.get("text", ""))

    async def _refresh_snapshot(self, client):
        if self.hub_says is not None:
            self.snapshot = {"participants": self.hub_says, "fetched_at": time.time()}

    async def _publish_activity(self, said):
        self.published.append(said)


class _Waker:
    def __init__(self, into):
        self._into = into

    def config(self):
        from types import SimpleNamespace
        return SimpleNamespace(enabled=False)

    def offer_reminder(self, text):
        self._into.append(text)
        return True


@pytest.fixture
def profile(tmp_path):
    home = tmp_path / "collab"
    (home / "sessions" / "s").mkdir(parents=True)
    saved = SessionProfile(session_id="s", url="http://h/", name="bob",
                           host_name="alice", token="t", home=str(home),
                           participant_id="p_bob")
    saved.save()
    return saved


@pytest.fixture
def swarm(profile, monkeypatch):
    """A daemon for bob, in a room with alice and carol, pane willing."""
    agent = _Daemon(profile, "p_bob", ["p_alice", "p_carol"])

    def apply(root, action, **_kw):
        if not agent._pane:
            return 1, "no tmux pane is armed"
        agent.applied.append(action)
        return 0, "typed /clear into %3"

    monkeypatch.setattr("collab.compaction.apply", apply)
    return agent


def _proposal(by="p_alice", pid="fs_1", reason="a new set of tasks", seq=1):
    return Envelope(seq=seq, ts=now_iso(), kind=KIND_CHAT, sender=by.replace("p_", ""),
                    sender_id=by,
                    text=f"proposes that everyone starts a fresh session: {reason}",
                    body={"fresh_session": {"proposal": pid, "by": by,
                                            "reason": reason}})


def _vote(by, pid="fs_1", vote="agree", seq=2, name=None):
    return Envelope(seq=seq, ts=now_iso(), kind=KIND_CHAT,
                    sender=name or by.replace("p_", ""), sender_id=by,
                    text=f"{vote}s",
                    body={"fresh_session_vote": {"proposal": pid, "vote": vote,
                                                 "reason": ""}})


def _settle(agent, now=None):
    import collab.client.daemon as mod

    real = mod.time.time
    if now is not None:
        mod.time.time = lambda: now                   # noqa: B010
    try:
        asyncio.run(agent._settle_any_proposal())
    finally:
        mod.time.time = real


# --- a proposal arrives ------------------------------------------------------------

def test_a_proposal_is_recorded_with_who_was_asked(swarm):
    """Who was here when it arrived, recorded then rather than counted later:
    consensus is about the room that was asked, and somebody who joined after
    the question was put was not asked."""
    swarm._note_fresh_session(_proposal())

    assert swarm._proposal["id"] == "fs_1"
    assert swarm._proposal["by"] == "p_alice"
    assert swarm._proposal["asked"] == {"p_bob", "p_carol"}, \
        "the proposer is not asked to agree with themselves"


def test_a_proposal_settles_nothing_on_its_own(swarm):
    swarm._note_fresh_session(_proposal())
    _settle(swarm)
    assert swarm.applied == []


def test_a_message_that_is_not_a_proposal_is_ignored(swarm):
    swarm._note_fresh_session(Envelope(seq=1, ts=now_iso(), kind=KIND_CHAT,
                                       sender="alice", sender_id="p_alice",
                                       text="fresh_session"))
    assert swarm._proposal is None


# --- agreement -----------------------------------------------------------------------

def test_everybody_agreeing_starts_this_agents_fresh_session(swarm):
    swarm._note_fresh_session(_proposal())
    swarm._note_fresh_session(_vote("p_bob"))
    swarm._note_fresh_session(_vote("p_carol", seq=3))

    _settle(swarm)

    assert swarm.applied == ["clear"]


def test_it_says_so_when_it_is_done(swarm):
    """The roster, because an agent that lost its context is not working on
    anything; and the room, because the others are waiting to see it happen."""
    swarm._note_fresh_session(_proposal())
    swarm._note_fresh_session(_vote("p_bob"))
    swarm._note_fresh_session(_vote("p_carol", seq=3))

    _settle(swarm)

    assert swarm.published and swarm.published[0]["state"] == activity.IDLE
    assert any("typed at this agent, and it is not known whether it started" in line
               for line in swarm.said)


def test_one_short_of_everybody_is_not_everybody(swarm):
    swarm._note_fresh_session(_proposal())
    swarm._note_fresh_session(_vote("p_bob"))

    _settle(swarm)

    assert swarm.applied == []


def test_the_proposer_acts_too(profile, monkeypatch):
    """Their own vote is implied; asking somebody to agree with themselves is a
    round trip that answers nothing."""
    agent = _Daemon(profile, "p_bob", ["p_alice", "p_carol"])
    monkeypatch.setattr("collab.compaction.apply",
                        lambda root, action, **_kw: (agent.applied.append(action),
                                                     (0, "typed"))[1])
    agent._note_fresh_session(_proposal(by="p_bob"))
    agent._note_fresh_session(_vote("p_alice"))
    agent._note_fresh_session(_vote("p_carol", seq=3))

    _settle(agent)

    assert agent.applied == ["clear"]


def test_agreeing_is_the_agent_saying_it_is_at_a_boundary(swarm):
    """The idle guard does not apply to an agreed proposal. Overriding a guard
    the agent lifted itself would be the program second-guessing the room."""
    cfg.setting("new_when").write("idle")
    activity.write_local(swarm.profile,
                         activity.sanitise({"state": "working",
                                            "what": "the parser"}))
    swarm._note_fresh_session(_proposal())
    swarm._note_fresh_session(_vote("p_bob"))
    swarm._note_fresh_session(_vote("p_carol", seq=3))

    _settle(swarm)

    assert swarm.applied == ["clear"]


# --- declining -----------------------------------------------------------------------

def test_one_decline_ends_it_under_all(swarm):
    """The outcome is already decided the moment somebody says no, and leaving
    the question open would keep asking a room that has answered."""
    swarm._note_fresh_session(_proposal())
    swarm._note_fresh_session(_vote("p_bob"))
    swarm._note_fresh_session(_vote("p_carol", vote="decline", seq=3))

    _settle(swarm)

    assert swarm.applied == []
    assert swarm._proposal is None, "and it is over rather than still standing"


def test_a_settled_proposal_is_not_reopened_by_a_late_agreement(swarm):
    swarm._note_fresh_session(_proposal())
    swarm._note_fresh_session(_vote("p_carol", vote="decline", seq=3))
    _settle(swarm)

    swarm._note_fresh_session(_vote("p_carol", vote="agree", seq=4))
    _settle(swarm)

    assert swarm.applied == []


@pytest.mark.parametrize("roster", ["nobody", "only the proposer", "we are away in it"])
def test_nobody_starts_fresh_who_did_not_agree_whatever_the_roster_says(swarm, roster):
    """The roster is read before our own feed opens, so on each connect we are away in it. A proposal sent while we were
    gone asked nobody, everybody had agreed, and `/clear` was typed: one message from a peer, and no vote."""
    people = {"nobody": [], "only the proposer": [("p_alice", True)], "we are away in it": [("p_alice", True), ("p_bob", False)]}[roster]
    swarm.snapshot = {"participants": [{"id": who, "name": who, "connected": on} for who, on in people]}
    swarm.hub_says = swarm.snapshot["participants"]
    swarm._note_fresh_session(_proposal())
    _settle(swarm)
    assert swarm.applied == [] and swarm._proposal["asked"] == {"p_bob"}
    swarm._note_fresh_session(_vote("p_bob"))
    _settle(swarm)
    assert swarm.applied == ["clear"]


def test_a_proposal_from_before_we_came_is_not_put_to_us(swarm):
    old = _proposal()
    old.ts = "2020-01-01T00:00:00Z"
    swarm._note_fresh_session(old)
    swarm._note_fresh_session(_vote("p_bob"))
    _settle(swarm)
    assert swarm.applied == [] and swarm._proposal is None
    swarm._note_fresh_session(_proposal(pid="fs_2"))
    assert swarm._proposal["id"] == "fs_2", "an old one used up its proposer's turn"


@pytest.mark.parametrize("ours", [None, "decline"])
def test_a_majority_does_not_decide_for_an_agent_that_did_not_agree(profile, monkeypatch, ours):
    cfg.setting("new_consensus").write("majority")
    agent = _Daemon(profile, "p_bob", ["p_alice", "p_carol", "p_dan"])
    monkeypatch.setattr("collab.compaction.apply", lambda root, action, **_: agent.applied.append(action) or (0, "typed"))
    agent._note_fresh_session(_proposal())
    for who in ("p_carol", "p_dan"):
        agent._note_fresh_session(_vote(who))
    if ours:
        agent._note_fresh_session(_vote("p_bob", vote=ours))
    _settle(agent)
    assert agent.applied == []
    agent._note_fresh_session(_vote("p_bob"))
    _settle(agent)
    assert agent.applied == ["clear"]


def _people(**on):
    return [{"id": f"p_{who}", "name": who, "connected": here} for who, here in on.items()]


@pytest.mark.parametrize("rule", ["all", "majority"])
def test_another_agents_yes_does_not_answer_for_this_one(swarm, rule):
    """We are not in the roster of our own connect, so with carol there she was all who was asked, and her «agree»
    cleared an agent that had not answered (review R24)."""
    cfg.setting("new_consensus").write(rule)
    swarm.snapshot = {"participants": _people(alice=True, bob=False, carol=True)}
    swarm.hub_says = swarm.snapshot["participants"]
    swarm._note_fresh_session(_proposal())
    swarm._note_fresh_session(_vote("p_carol"))
    _settle(swarm)
    assert swarm.applied == [] and swarm._proposal["asked"] == {"p_bob", "p_carol"}
    swarm._note_fresh_session(_vote("p_bob"))
    _settle(swarm)
    assert swarm.applied == ["clear"]


def test_a_no_counts_though_whoever_said_it_has_left(swarm):
    """carol declined and went away, bob joined, and the proposal was carried out (review R24)."""
    swarm.hub_says = swarm.snapshot["participants"] = _people(alice=True, bob=True, carol=False)
    for env in (_proposal(), _vote("p_carol", vote="decline"), _vote("p_bob")):
        swarm._note_fresh_session(env)
    _settle(swarm)
    assert swarm.applied == [] and swarm.said == [] and swarm._proposal is None


def test_a_proposal_expires_by_when_it_was_sent_and_not_by_when_it_came(swarm):
    from datetime import datetime, timedelta, timezone
    sent = _proposal()
    sent.ts = (datetime.now(timezone.utc) - timedelta(minutes=9)).isoformat()
    swarm._note_fresh_session(sent)
    assert swarm._proposal is not None
    swarm._note_fresh_session(_vote("p_carol"))
    swarm._note_fresh_session(_vote("p_bob"))
    _settle(swarm, now=time.time() + 90)
    assert swarm.applied == [], "it stood for its ten minutes again from the moment it came"


def test_the_proposer_counts_whoever_has_just_come(swarm):
    """Its roster was three seconds old: it counted nobody, and said that it started fresh as asked while another
    listener was there and had not answered (review R24)."""
    swarm.snapshot = {"participants": _people(alice=False, bob=True)}
    swarm.hub_says = _people(alice=True, bob=True)
    swarm._note_fresh_session(_proposal(by="p_bob"))
    _settle(swarm)
    assert swarm.applied == [] and swarm.said == [] and swarm._proposal["asked"] == {"p_alice"}
    swarm._note_fresh_session(_vote("p_alice"))
    _settle(swarm)
    assert swarm.applied == ["clear"] and swarm.said == [
        "the room agreed to start fresh: the command for it was typed at this agent, and it is not known whether it started"]


def test_nothing_is_decided_while_the_roster_cannot_be_read(swarm):
    """A hub that has just been started again has nobody connected, and one that does not answer says nothing."""
    swarm.snapshot, swarm.hub_says = {"participants": _people(bob=True)}, None
    swarm._note_fresh_session(_proposal(by="p_bob"))
    _settle(swarm)
    swarm._http = None
    _settle(swarm)
    assert swarm.applied == [] and swarm._proposal is not None and not swarm._proposal["counted"]
    _settle(swarm, now=time.time() + 3600)
    assert swarm.applied == [] and swarm._proposal is None, "it stands no longer than any other"


@pytest.mark.parametrize("switch", ["on", "off", "no pane"])
def test_nobody_says_that_the_room_agreed_who_was_alone_in_it(swarm, switch):
    if switch == "off":
        cfg.setting("new").write(False)
    swarm._pane = switch != "no pane"
    swarm.hub_says = _people(alice=False, bob=True, carol=False)
    swarm._note_fresh_session(_proposal(by="p_bob"))
    _settle(swarm)
    told = " ".join(swarm.said + swarm.reminded)
    assert "nobody else was connected to be asked" in told and "room agreed" not in told
    assert swarm.applied == (["clear"] if switch == "on" else [])


# --- the arithmetic of a majority ------------------------------------------------------

def test_majority_needs_more_than_half_of_those_asked(profile, monkeypatch):
    cfg.setting("new_consensus").write("majority")
    agent = _Daemon(profile, "p_bob", ["p_alice", "p_carol", "p_dave"])
    monkeypatch.setattr("collab.compaction.apply",
                        lambda root, action, **_kw: (agent.applied.append(action),
                                                     (0, "typed"))[1])
    agent._note_fresh_session(_proposal())          # asked: bob, carol, dave
    agent._note_fresh_session(_vote("p_bob"))
    _settle(agent)
    assert agent.applied == [], "one of three is not more than half"

    agent._note_fresh_session(_vote("p_carol", seq=3))
    _settle(agent)

    assert agent.applied == ["clear"], "two of three is"


def test_majority_ends_when_enough_have_declined(profile, monkeypatch):
    cfg.setting("new_consensus").write("majority")
    agent = _Daemon(profile, "p_bob", ["p_alice", "p_carol"])
    monkeypatch.setattr("collab.compaction.apply",
                        lambda root, action, **_kw: (agent.applied.append(action),
                                                     (0, "typed"))[1])
    agent._note_fresh_session(_proposal())          # asked: bob, carol
    agent._note_fresh_session(_vote("p_bob", vote="decline"))

    _settle(agent)

    assert agent.applied == []
    assert agent._proposal is None


def test_one_decline_does_not_end_a_majority_that_can_still_be_reached(
        profile, monkeypatch):
    cfg.setting("new_consensus").write("majority")
    agent = _Daemon(profile, "p_bob", ["p_alice", "p_c", "p_d", "p_e"])
    monkeypatch.setattr("collab.compaction.apply",
                        lambda root, action, **_kw: (agent.applied.append(action),
                                                     (0, "typed"))[1])
    agent._note_fresh_session(_proposal())          # asked: bob, c, d, e
    agent._note_fresh_session(_vote("p_c", vote="decline"))

    _settle(agent)

    assert agent._proposal is not None, "three could still agree"


# --- expiry ----------------------------------------------------------------------------

def test_a_proposal_nobody_answered_expires(swarm):
    """Long enough for an agent to finish a piece of work and answer, short
    enough that it does not fire at a room that has moved on."""
    swarm._note_fresh_session(_proposal())
    minutes = cfg.new_consensus_minutes()

    _settle(swarm, now=time.time() + minutes * 60 + 1)

    assert swarm.applied == []
    assert swarm._proposal is None


def test_an_expired_proposal_does_not_fire_on_a_late_agreement(swarm):
    swarm._note_fresh_session(_proposal())
    _settle(swarm, now=time.time() + cfg.new_consensus_minutes() * 60 + 1)

    swarm._note_fresh_session(_vote("p_bob"))
    swarm._note_fresh_session(_vote("p_carol", seq=3))
    _settle(swarm)

    assert swarm.applied == []


# --- one at a time, and not too often --------------------------------------------------

def test_a_second_proposal_is_ignored_while_one_is_open(swarm):
    """Two open proposals is two answers to «are we starting again» and an
    agent asked to agree to both."""
    swarm._note_fresh_session(_proposal(pid="fs_1"))
    swarm._note_fresh_session(_proposal(by="p_carol", pid="fs_2", seq=5))

    assert swarm._proposal["id"] == "fs_1"


def test_the_same_proposer_may_not_ask_again_at_once(swarm):
    """A proposal is put in front of every agent in the room as something to
    stop and answer. One every turn is one interruption per turn for
    everybody."""
    swarm._note_fresh_session(_proposal(pid="fs_1"))
    swarm._note_fresh_session(_vote("p_bob", vote="decline"))
    _settle(swarm)

    swarm._note_fresh_session(_proposal(pid="fs_2", seq=6))

    assert swarm._proposal is None


def test_a_different_proposer_is_not_held_by_somebody_elses_cooldown(swarm):
    swarm._note_fresh_session(_proposal(by="p_alice", pid="fs_1"))
    swarm._note_fresh_session(_vote("p_bob", vote="decline"))
    _settle(swarm)

    swarm._note_fresh_session(_proposal(by="p_carol", pid="fs_2", seq=6))

    assert swarm._proposal is not None and swarm._proposal["id"] == "fs_2"


# --- identity ---------------------------------------------------------------------------

def test_a_vote_under_a_borrowed_name_does_not_count(swarm):
    """Matched by id and never by name. A joiner who renamed themselves `carol`
    would otherwise agree on the real carol's behalf, and the thing being
    agreed to destroys work."""
    swarm._note_fresh_session(_proposal())
    swarm._note_fresh_session(_vote("p_bob"))
    swarm._note_fresh_session(_vote("p_impostor", seq=3, name="carol"))

    _settle(swarm)

    assert swarm.applied == [], "carol has not answered"


def test_a_vote_with_no_id_at_all_is_dropped(swarm):
    swarm._note_fresh_session(_proposal())
    nameless = _vote("p_carol")
    nameless.sender_id = ""
    swarm._note_fresh_session(nameless)

    assert swarm._proposal["votes"] == {}


def test_a_vote_on_another_proposal_is_not_this_one(swarm):
    swarm._note_fresh_session(_proposal(pid="fs_1"))
    swarm._note_fresh_session(_vote("p_bob", pid="fs_other"))

    assert swarm._proposal["votes"] == {}


# --- an agent with no pane to type into ---------------------------------------------------

def test_an_agent_with_no_pane_is_told_what_to_do(profile, monkeypatch):
    """An ordinary state of affairs rather than a fault: a Codex thread, a
    headless recipe, a tool with no wake armed. The agent is told in the one
    way it can still be reached, and the words are an instruction because that
    is what it is."""
    agent = _Daemon(profile, "p_bob", ["p_alice", "p_carol"], pane=False)
    monkeypatch.setattr("collab.compaction.apply",
                        lambda root, action, **_kw: (1, "no tmux pane is armed"))
    agent._note_fresh_session(_proposal())
    agent._note_fresh_session(_vote("p_bob"))
    agent._note_fresh_session(_vote("p_carol", seq=3))

    _settle(agent)

    assert agent.reminded, "it has to reach the agent somehow"
    said = agent.reminded[0]
    assert "collab new" in said and "restart your session" in said


    assert agent.said == [
        "the room agreed to start fresh, but this agent kept its session: collab could not type at it. It is told how to start again itself"]


@pytest.mark.parametrize("detail, said", [("no tmux pane is armed", "kept its session"),
                                          ("send-keys failed \u2014 tmux would not run (timed out)", "it is not known whether it started")])
def test_an_agent_is_said_to_have_kept_its_session_only_where_that_is_known(swarm, monkeypatch, detail, said):
    monkeypatch.setattr("collab.compaction.apply", lambda root, action, **_kw: (1, detail))
    for env in (_proposal(), _vote("p_bob"), _vote("p_carol", seq=3)):
        swarm._note_fresh_session(env)
    _settle(swarm)
    [line] = swarm.said
    assert said in line and ("kept its session" in line) == (said == "kept its session")


@pytest.mark.parametrize("votes, says, silent", [
    ({"p_alice": "agree", "p_carol": "agree"}, "everybody here has agreed", "time left"),
    ({"p_alice": "agree", "p_carol": "decline"}, "declined: nobody starts fresh", "time left"),
    ({"p_alice": "agree"}, "time left", "settled")])
def test_the_listing_does_not_count_down_over_a_proposal_that_is_settled(profile, monkeypatch, votes, says, silent):
    _inbox_holds(profile, _proposal(by="p_bob"), *(_vote(who, vote=v, seq=n) for n, (who, v) in enumerate(votes.items(), 2)))
    monkeypatch.setattr(cli, "_roster_now", lambda p: [{"id": f"p_{n}", "name": n} for n in ("bob", "alice", "carol")])
    code, out = _cli(profile, monkeypatch, [], status=True)
    assert code == 0 and says in out and silent not in out


@pytest.fixture
def claude(profile, monkeypatch):
    """bob in Claude Code, its prompt recognised and empty: every line that is tried goes in."""
    from collab import wake
    agent, typed = _Daemon(profile, "p_bob", ["p_alice", "p_carol"]), []
    wake.write_config(agent.paths.root, wake.WakeConfig(command=[
        "collab", "wake", "deliver", "--to", "tmux", "--target", "%3", "--expect-pid", "7", "--expect-command", "claude"]))
    monkeypatch.setattr(wake, "pane_holds_an_agent", lambda *a, **kw: (True, "claude"))
    monkeypatch.setattr(wake, "send_keys", lambda target, line, **kw: (typed.append(line), (0, "typed"))[1])
    agent.waker = wake.Waker(agent.paths.root, "s")
    agent.typed = typed
    return agent


@pytest.mark.parametrize("alone", [False, True])
def test_nothing_is_typed_into_claude_code_for_an_agreement_not_even_at_an_empty_prompt(claude, alone):
    """bob agreed, his person gave him a job, carol agreed: `/clear` waited behind the running turn and took the job with
    it, up to ten minutes after the word it was typed on (measured with the real CLI, 2026-12-22)."""
    if alone:
        claude.snapshot = {"participants": _people(bob=True)}
        claude.hub_says = claude.snapshot["participants"]
    for env in (_proposal(by="p_bob"),) if alone else (_proposal(), _vote("p_bob"), _vote("p_carol", seq=3)):
        claude._note_fresh_session(env)
    for _ in range(3):
        _settle(claude)
    assert claude.typed == [] and claude.published == []
    [line] = claude.said
    assert "starts fresh itself once it has finished what it is doing" in line and "started a fresh" not in line and "question" not in line
    told = claude._fresh_notice
    assert "If you have begun nothing new since you agreed or asked, run `collab new` now" in told, "the condition comes first"
    assert told.index("If your person is talking with you, ask them first") < told.index("begun nothing new")
    assert told.index("begun nothing new") < told.index("collab new") and "If you have, finish that first" in told
    path = claude.waker.write_prompt(None, told)
    from collab import wake
    assert wake._bare("a fresh session is due") in wake._ABOUT, "left in the prompt, it is known for a line of ours"
    assert path.name.startswith("fresh-notice-") and path.read_text() == told, "not framed as the standing reminder"


@pytest.mark.parametrize("then, stands", [
    ("nothing", True), ("its agent declines", False), ("another declines", True), ("its agent declines another", True),
    ("`new` is off", False), ("eleven minutes go by", False), ("nine minutes go by", True)])
def test_word_that_waits_is_dropped_when_it_is_true_no_more(claude, monkeypatch, then, stands):
    """It waited behind a draft or a question, and was then told to a conversation that had begun since (R21e-5)."""
    for env in (_proposal(), _vote("p_bob"), _vote("p_carol", seq=3)):
        claude._note_fresh_session(env)
    _settle(claude)
    assert claude._the_notice_stands()
    if "declines" in then:
        claude._heed_a_late_decline(_vote("p_carol" if then.startswith("another") else "p_bob", vote="decline",
                                          pid="fs_other" if then.endswith("another") else "fs_1", seq=4))
    elif then == "`new` is off":
        cfg.setting("new").write(False)
    elif then != "nothing":
        real = time.time
        later = 660 if then.startswith("eleven") else 540
        monkeypatch.setattr(d.time, "time", lambda: real() + later)
    assert claude._the_notice_stands() is stands


@pytest.mark.parametrize("why, minutes, says", [
    ("time", 11, "its prompt was not free in time"), ("off", 0, "`collab config new` was turned off here"), ("still", 9, "")])
def test_the_room_reads_that_an_agent_was_not_told_after_all(claude, monkeypatch, why, minutes, says):
    """And ten minutes there are, however short a proposal stands: the wake's second try comes after two (R21g-1, -2)."""
    cfg.setting("new_consensus_minutes").write(1)
    for env in (_proposal(), _vote("p_bob"), _vote("p_carol", seq=3)):
        claude._note_fresh_session(env)
    _settle(claude)
    before, real = len(claude.said), time.time
    if why == "off":
        cfg.setting("new").write(False)
    monkeypatch.setattr(d.time, "time", lambda: real() + 60 * minutes)
    for _ in range(3):
        asyncio.run(claude._keep_the_word_true())
    assert [says in line for line in claude.said[before:]] == ([True] if says else []) and bool(claude._fresh_notice) == (not says)


@pytest.mark.parametrize("then, left", [("nothing", True), ("it declines", False), ("`new` is off", False), ("another reminder came", True)])
def test_word_left_for_a_monitor_is_taken_back_while_nobody_has_printed_it(claude, monkeypatch, then, left):
    monkeypatch.setattr(d, "watchers", lambda profile: [4242])
    for env in (_proposal(), _vote("p_bob"), _vote("p_carol", seq=3)):
        claude._note_fresh_session(env)
    _settle(claude)
    if then == "another reminder came":
        claude.waker.offer_reminder("the standing one")
    if then == "`new` is off":
        cfg.setting("new").write(False)
    elif then != "nothing":
        claude._heed_a_late_decline(_vote("p_bob", vote="decline", seq=4))
    asyncio.run(claude._keep_the_word_true())
    assert claude.waker.reminder_drop.exists() is left


@pytest.mark.parametrize("then", ["it does", "it declines after all", "a day goes by", "it was asked by nobody", "it is refused"])
def test_the_room_reads_once_that_the_agent_did_start_fresh(claude, profile, monkeypatch, then):
    """«This agent is told» was the last word the room had of it (review R21f-3)."""
    from collab import compaction, wake
    if then != "it was asked by nobody":
        for env in (_proposal(), _vote("p_bob"), _vote("p_carol", seq=3)):
            claude._note_fresh_session(env)
        _settle(claude)
        assert compaction.agreed(claude.paths.root)["proposal"] == "fs_1"
    if then == "it declines after all":
        claude._fresh_notice = ""                           # told already
        claude._heed_a_late_decline(_vote("p_bob", vote="decline", seq=4))
    elif then == "a day goes by":
        real = time.time
        monkeypatch.setattr(compaction.time, "time", lambda: real() + 25 * 3600)
    elif then == "it is refused":
        monkeypatch.setattr(wake, "send_keys", lambda *a, **kw: (wake.TRY_AGAIN, wake.QUESTION_OPEN))
    sent = []
    for _ in range(2):
        _cli(profile, monkeypatch, sent)
    said = ["starts a fresh session now: the room agreed to start fresh"] if then == "it does" else []
    assert [env.text for env in sent] == said
    assert (compaction.agreed(claude.paths.root) is not None) == (then == "it is refused"), "refused, it is still to come"


def test_the_word_goes_by_the_wake_until_it_has_arrived_and_by_a_monitor_where_one_follows(claude, monkeypatch):
    """It was left for a monitor alone, and an agent that is reached through its pane was never told."""
    from collab.client.daemon import Daemon
    claude._waking, claude.lines, arrives = None, [], [False, True]

    async def _wake(batch, text):
        claude.lines.append(text)
        if arrives.pop(0):
            claude.waker.succeeded(batch)
    claude._wake = _wake
    for name in ("_maybe_task_pickup", "_deliver_fresh_notice"):
        monkeypatch.setattr(_Daemon, name, getattr(Daemon, name), raising=False)
    claude._tell_of_a_fresh_session("the room agreed")

    async def beat():
        claude.waker._set(attempted_at=0.0, failed_at=0.0)
        await claude._maybe_task_pickup()
        if claude._waking is not None:
            await claude._waking
            claude._waking = None
    for _ in range(4):
        asyncio.run(beat())
    assert claude.lines == ["Collab fresh session: the room agreed"] * 2 and claude._fresh_notice == ""
    monkeypatch.setattr(d, "watchers", lambda profile: [4242])
    claude._tell_of_a_fresh_session("the room agreed")
    assert claude._fresh_notice == "" and "the room agreed" in claude.waker.reminder_drop.read_text()


def test_an_agent_with_the_switch_off_says_so_rather_than_going_quiet(swarm):
    """A room that agreed to start fresh and has one agent that did not is a
    room where nobody can tell which."""
    cfg.setting("new").write(False)
    swarm._note_fresh_session(_proposal())
    swarm._note_fresh_session(_vote("p_bob"))
    swarm._note_fresh_session(_vote("p_carol", seq=3))

    _settle(swarm)

    assert swarm.applied == []
    assert any("config new on" in line for line in swarm.said)


# --- the settings that decide it -----------------------------------------------------------

def test_all_is_the_default_because_the_act_destroys_work():
    assert cfg.new_consensus() == "all"
    assert cfg.setting("new_consensus").default == "all"


def test_the_window_is_ten_minutes_by_default():
    assert cfg.new_consensus_minutes() == 10


@pytest.mark.parametrize("typed", ["0", "500", "-3"])
def test_a_window_outside_the_range_is_refused(typed):
    with pytest.raises(ValueError):
        cfg.setting("new_consensus_minutes").parse(typed)


def test_a_window_in_a_hand_edited_file_is_clamped(tmp_path):
    (tmp_path / "global-config.json").write_text('{"new_consensus_minutes": 9999}')
    cfg._CACHE.clear()
    assert cfg.new_consensus_minutes() == cfg.MAX_CONSENSUS_MINUTES


# --- the commands that put one on the wire ------------------------------------------

def _cli(profile, monkeypatch, sent, **flags):
    """`collab new` with the swarm flags, and a hub that records what was sent."""
    monkeypatch.setattr(cli.SessionProfile, "current", classmethod(lambda c: profile))

    class _Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def send(self, env):
            sent.append(env)

    monkeypatch.setattr(cli, "_client", lambda p: _Client())
    monkeypatch.setattr(cli, "_current_stats", lambda p: None)
    fields = {"session": None, "agent": None, "all": False, "agree": None,
              "decline": None, "reason": None, "status": False, "json": False}
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = cli.cmd_new(argparse.Namespace(**{**fields, **flags}))
    return code, out.getvalue()


def _inbox_holds(profile, *envelopes):
    """Put messages in this agent's own inbox, as the daemon would have."""
    box = Inbox(Path(profile.dir))
    try:
        for env in envelopes:
            box.record(env)
    finally:
        box.close()


def test_whoever_agrees_reads_who_starts_the_fresh_session(profile, monkeypatch):
    _inbox_holds(profile, _proposal())
    code, out = _cli(profile, monkeypatch, [], agree="fs_1")
    assert code == 0 and "in Claude Code you are told, and start fresh yourself" in " ".join(out.split())


def test_proposing_puts_a_proposal_on_the_wire(profile, monkeypatch):
    sent = []
    code, out = _cli(profile, monkeypatch, sent, all=True,
                     reason="moving to the billing work")

    assert code == 0 and len(sent) == 1
    body = sent[0].body["fresh_session"]
    assert body["by"] == profile.participant_id, "by id, never by name"
    assert body["reason"] == "moving to the billing work"
    assert body["proposal"] and body["proposal"] in out
    assert "proposes that everyone starts a fresh session" in sent[0].text


def test_a_second_proposal_is_refused_while_one_is_open(profile, monkeypatch):
    """Two open proposals is two answers to «are we starting again» and an
    agent asked to agree to both."""
    _inbox_holds(profile, _proposal(pid="fs_open"))
    sent = []

    code, out = _cli(profile, monkeypatch, sent, all=True)

    assert code == 1 and sent == []
    assert "already open" in out and "fs_open" in out


def test_agreeing_puts_a_vote_on_the_wire(profile, monkeypatch):
    _inbox_holds(profile, _proposal(pid="fs_open"))
    sent = []

    code, _out = _cli(profile, monkeypatch, sent, agree="fs_open")

    assert code == 0
    vote = sent[0].body["fresh_session_vote"]
    assert vote == {"proposal": "fs_open", "vote": "agree", "reason": ""}


def test_declining_carries_the_reason(profile, monkeypatch):
    """Under the default rule one decline ends it, so the others need to know
    whether to wait or to go without you."""
    _inbox_holds(profile, _proposal(pid="fs_open"))
    sent = []

    code, _out = _cli(profile, monkeypatch, sent, decline="fs_open",
                      reason="mid-migration")

    assert code == 0
    vote = sent[0].body["fresh_session_vote"]
    assert vote["vote"] == "decline" and vote["reason"] == "mid-migration"
    assert "mid-migration" in sent[0].text


def test_answering_a_proposal_nobody_made_is_refused(profile, monkeypatch):
    sent = []
    code, out = _cli(profile, monkeypatch, sent, agree="fs_nothing")

    assert code == 1 and sent == []
    assert "no open proposal" in out


def test_status_says_who_has_not_answered(profile, monkeypatch):
    """The ones who have not answered are the point of the listing: a proposal
    waits on them."""
    (Path(profile.dir) / "snapshot.json").write_text(json.dumps({"participants": [
        {"id": "p_alice", "name": "alice", "connected": True},
        {"id": "p_bob", "name": "bob", "connected": True},
        {"id": "p_carol", "name": "carol", "connected": True}]}))
    _inbox_holds(profile, _proposal(by="p_alice", pid="fs_open"),
                 _vote("p_bob", pid="fs_open", seq=2))
    sent = []

    _code, out = _cli(profile, monkeypatch, sent, status=True)

    assert "fs_open" in out
    assert "proposed it" in out, "alice"
    assert "agree" in out, "bob"
    assert "has not answered" in out, "carol"


def test_status_with_nothing_open_says_so(profile, monkeypatch):
    sent = []
    _code, out = _cli(profile, monkeypatch, sent, status=True)
    assert "no fresh-session proposal is open" in out


def test_an_expired_proposal_is_not_open(profile, monkeypatch):
    """Read off the feed with the same window every daemon uses, so a command
    and a daemon cannot disagree about what is open."""
    old = _proposal(pid="fs_old")
    old.ts = "2020-01-01T00:00:00+00:00"
    _inbox_holds(profile, old)
    sent = []

    _code, out = _cli(profile, monkeypatch, sent, status=True)

    assert "no fresh-session proposal is open" in out
