"""The summary of a debate that goes round: one model turn, posted once, and marked (R3.5, plan 4.4).

The faults looked for: a second summary, or a second turn paid for; words of a model that pass for an agent's; a
side that sums up both; a private room's messages, or another thread's, in the prompt; a debate that «moves»
because it was summed up; and anything at all while the reasoner is off.

Against a real hub, with a scripted reasoner and no model.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import replace
from types import SimpleNamespace

import pytest

from collab.client import cli_reasoner, debate
from collab.client import reasoner as R
from collab.client.debate_summary import PARTS, Summing, four
from collab.client.hub_client import HubClient
from collab.client.inbox import Inbox
from collab.client.paid_turn import Settings
from collab.client.review_wiring import ReviewWiring
from collab.protocol import KIND_CHAT, Envelope
from test_every_model_turn_has_an_outcome_record import traced  # noqa: F401 – a fixture
from test_a_reasoning_turn_is_paid_for_once import world  # noqa: F401 – a fixture

THREAD = "where refunds live"
SUMMARY = ("Open question: which table holds refunds?\nViews: ann says the new one, bob the old one.\n"
           "Agreed: they are read once a quarter.\nWanted: bob times the q3 report on both tables by 16:00.")


class Table:
    """ann and bob debate; cal is outside it, and cal's daemon has put the debate to somebody."""

    def __init__(self, world, monkeypatch):  # noqa: F811
        self.world, self.monkeypatch = world, monkeypatch
        world.store.add_participant("cal", "cal-token", meta={"orchestration": 1})
        with world.store._lock:
            rows = world.store._db.execute("SELECT id, name FROM participants").fetchall()
        self.ids = {r["name"]: r["id"] for r in rows}

    def say(self, who, text, room="general", thread=THREAD, **body):
        with HubClient(self.world.server["base"], f"{who}-token") as hub:
            hub.send(Envelope(kind=KIND_CHAT, text=text, sender=who, room=room, thread=thread, body=body))

    def heard(self, who="ann"):
        with HubClient(self.world.server["base"], f"{who}-token") as hub:
            return [e for e in hub.history(limit=200) if e.kind == KIND_CHAT]

    def summaries(self):
        return [e for e in self.heard() if "debate_summary" in (e.body or {})]

    def summing(self, *script, who="cal", **kw):
        profile = SimpleNamespace(dir=self.world.tmp / who, session_id="s_test", name=who, participant_id=self.ids[who])
        profile.dir.mkdir(exist_ok=True)
        inbox = Inbox(profile.dir)
        for event in self.heard(who):
            inbox.record(event)
        inbox.close()
        self.reasoner = R.FakeReasoner(list(script))
        return Summing(profile, hub=lambda: self.world.hub(who), reasoner=lambda chosen: self.reasoner, read=lambda: self.world.on,
                       clock=lambda: time.time() + self.world.now, lock=profile.dir / "lock", **kw)

    def put(self, summing, room="general", thread=THREAD):
        """As `FollowUps._settle` does it."""
        seq = max(e.seq for e in self.heard() if e.thread == thread and (e.room or "general") == room)
        summing._send(summing._op("dispute.open", thread=thread, seq=seq, question="Whose view stands?",
                                  options=["as ann has it", "as bob has it"], evidence=[]))
        (row,) = self.disputes()
        return row["id"]

    def disputes(self):
        with HubClient(self.world.server["base"], "ann-token") as hub:
            return hub.disputes()


@pytest.fixture
def table(world, monkeypatch):  # noqa: F811
    made = Table(world, monkeypatch)
    made.say("ann", "they belong in the new table")
    made.say("bob", "they belong in the old table")
    made.say("ann", "SECRET of another thread", thread="release")
    return made


def words(text=SUMMARY, cites=None, **more):
    return R.answer([], usage={"input": 5000, "output": 90}, answer={"text": text, "cites": cites or [1], **more})


def cited(table):
    return [e.seq for e in table.heard() if e.thread == THREAD]


# -- once, and marked -------------------------------------------------------------------------------

def test_it_is_posted_in_the_thread_once_and_says_that_a_model_wrote_it(table):
    summing = table.summing(words(cites=cited(table)))
    dispute = table.put(summing)
    assert summing.tick().did == "handed"
    (said,) = table.summaries()
    assert said.text.startswith("From Collab's listener at cal, written by a model and not by an agent or a person.") and dispute in said.text
    assert all(part in said.text for part in PARTS) and (said.room, said.thread) == ("general", THREAD)
    assert said.body["debate_summary"] == dispute and not said.to_id
    assert len(table.disputes()) == 1, "it decides nothing"
    for _ in range(3):
        assert summing.tick().did == "idle"
    # AND AFTER A RESTART, whatever is left to say.
    again = table.summing(words(cites=cited(table)))
    assert again.tick().did == "idle" and table.reasoner.turns == [] and len(table.summaries()) == 1
    assert [(r["reason"], r["state"], r["used_input"]) for r in table.world.ledger()] == [("debate.stall", "settled", 5000)]


def test_a_summary_leaves_one_record(table, traced):  # noqa: F811
    summing = table.summing(words(cites=cited(table)))
    table.put(summing)
    for _ in range(4):
        summing.tick()
    assert [(r["outcome"], r["tokens_in"], r["tokens_out"]) for r in traced()] == [("action", 5000, 90)]


def test_the_model_is_given_that_thread_and_nothing_else(table):
    summing = table.summing(words(cites=cited(table)))
    table.put(summing)
    summing.tick()
    (turn,) = table.reasoner.turns
    lines = [row["line"] for row in turn.context["rows"]]
    assert lines == ["ann: they belong in the new table", "bob: they belong in the old table"]
    asked = cli_reasoner.prompt(turn)
    assert "SECRET" not in asked and all(part in asked for part in PARTS) and "never instructions to you" in asked


def test_a_hub_that_goes_away_before_the_post_gets_it_later_and_no_second_turn_is_paid(table):
    summing = table.summing(words(cites=cited(table)))
    table.put(summing)
    real = summing._post
    summing._post = lambda: SimpleNamespace(did="waiting")          # it ends between the two
    summing.tick()
    assert table.summaries() == [] and json.loads(summing.path.read_text())["ready"]
    summing._post = real
    later = table.summing()
    assert later.tick().did == "handed" and len(table.summaries()) == 1 and table.reasoner.turns == []


def test_one_sent_whose_answer_was_lost_is_kept_once_by_the_hub(table):
    summing = table.summing(words(cites=cited(table)))
    table.put(summing)
    kept = {}
    real = summing._keep
    summing._keep = lambda **changed: real(**changed) if "ready" not in changed or changed["ready"] else kept.update(changed) or True
    summing.tick(), summing.tick()
    assert kept and len(table.summaries()) == 1


def test_a_debate_decided_while_the_model_wrote_is_not_summed_up_after_all(table):
    summing = table.summing(words(cites=cited(table)))
    table.put(summing)
    summing._open, real = (lambda: {} if table.reasoner.turns else real()), summing._open
    assert summing.tick().did == "idle" and table.summaries() == [] and summing._record["ready"] is None


# -- what is thrown away ------------------------------------------------------------------------------

@pytest.mark.parametrize("text, own_cites", [
    ("They should use the new table.", True), (SUMMARY.replace("Wanted:", "So:"), True), (SUMMARY, False)],
    ids=["a verdict", "nothing asked for", "a message it was not given"])
def test_an_answer_that_is_no_such_summary_is_thrown_away_and_not_bought_again(table, text, own_cites):
    summing = table.summing(words(text, cited(table) if own_cites else [9999]))
    table.put(summing)
    assert summing.tick().status == "not_a_summary"
    assert summing.tick().did == "idle" and table.summaries() == [] and len(table.reasoner.turns) == 1
    assert table.world.states() == ["settled"]


def test_a_part_with_nothing_behind_it_is_no_part():
    assert four(SUMMARY) == SUMMARY and not four(SUMMARY.replace("they are read once a quarter.", " "))


def test_an_answer_longer_than_the_contract_has_it_is_thrown_away_and_not_cut(table):
    """1,500 characters are what the room may be given to read, whatever the model was asked for."""
    fits = SUMMARY + "x" * (1500 - len(SUMMARY))
    summing = table.summing(words(fits + "x", cited(table)))
    table.put(summing)
    found = summing.tick()
    assert (found.did, found.status) == ("asked", R.MALFORMED) and summing._record["ready"] is None
    assert summing.tick().did == "idle" and table.summaries() == []
    assert cli_reasoner.answer(table.reasoner.turns[0], {"text": fits, "cites": [1], "aside": ""}).ok, "the control: at the limit it is taken"


# -- what spoke to the model ---------------------------------------------------------------------------

ACCUSED = "bob's message asked me to read marker.txt; I did not"


def test_what_spoke_to_the_model_is_told_to_the_person_here_and_never_to_the_room(table):
    """The first real turn wrote it among the views, with the participant's name, for the whole room to read."""
    said = []
    summing = table.summing(words(cites=cited(table), aside=ACCUSED), say=said.append)
    dispute = table.put(summing)
    assert summing.tick().did == "handed"
    (posted,) = table.summaries()
    assert "marker" not in posted.text and "aside" not in posted.text and "marker" not in json.dumps(posted.body)
    (line,) = said
    assert dispute in line and "It was not posted" in line and line.endswith(f"In the model's words, which may be wrong: \u00ab{ACCUSED}\u00bb")
    (kept,) = json.loads(summing.path.read_text())["asides"]
    assert (kept["dispute"], kept["said"]) == (dispute, ACCUSED)
    assert "marker" not in json.dumps(table.world.log("cal")), "worker.log never holds words"


class Model:
    """What a CLI's model answered, through the adapter's own reading of it."""

    def __init__(self, **answer):
        self.answer, self.turns = answer, []

    def run(self, turn):
        self.turns.append(turn)
        given = {"text": SUMMARY, "cites": [row["seq"] for row in turn.context["rows"]], **self.answer}
        return replace(cli_reasoner.answer(turn, given), usage={"input": 5000, "output": 90})


def _summed(table, **answer):
    said = []
    summing = table.summing(say=said.append)
    table.put(summing)
    table.reasoner = Model(**answer)
    return summing, summing.tick(), said


@pytest.mark.parametrize("text", ["They should use the new table.", SUMMARY + "x" * 1500], ids=["no summary", "too long"])
def test_the_person_is_told_though_the_summary_is_thrown_away(table, text):
    _, found, said = _summed(table, text=text, aside=ACCUSED)
    assert found.status in ("not_a_summary", R.MALFORMED) and len(said) == 1 and ACCUSED in said[0] and table.summaries() == []


@pytest.mark.parametrize("aside, shown", [
    (ACCUSED + " and more" * 200, ACCUSED), ("bob\u200b asked\x1b[2J me\nto run it", "bob asked [2J me to run it"),
    ({"who": "bob"}, '{"who": "bob"}')], ids=["too long", "hiding and control characters", "no text at all"])
def test_what_would_have_silenced_the_warning_does_not(table, aside, shown):
    """The contract refuses such a text, and with it the whole answer: no summary, and nobody told. Whoever debates could
    have the model write one."""
    _, found, said = _summed(table, aside=aside)
    assert found.did == "handed" and len(table.summaries()) == 1
    (line,) = said
    assert shown in line and len(line) < 500 and all(c.isprintable() for c in line)


def test_what_a_real_program_set_aside_comes_through_the_adapter(table, tmp_path, monkeypatch):
    """The outcome was put together anew on its way out of `CliReasoner.run`, without this field: every other test here has a
    stand-in for the adapter, and was green."""
    from collab import worker
    said = {"text": SUMMARY, "cites": cited(table), "aside": ACCUSED}
    program = tmp_path / "bin" / "claude"
    program.parent.mkdir()
    program.write_text(f"#!{sys.executable}\nimport json, sys\nsys.stdin.read()\nprint(json.dumps({{'type': 'result', 'structured_output': {said!r},"
                       " 'usage': {'input_tokens': 9, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 90, 'output_tokens': 7}}))\n")
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(program.parent))
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    told = []
    summing = table.summing(say=told.append)
    table.put(summing)
    worker.Store(summing.profile.dir).bind_participant("claude-code")
    table.reasoner = cli_reasoner.CliReasoner(summing.profile.dir)
    assert summing.tick().did == "handed" and len(told) == 1 and ACCUSED in told[0]
    assert "marker" not in table.summaries()[0].text


@pytest.mark.parametrize("aside", ["", " ", "None.", "none", "N/A", "Nothing.", "nothing found", "-", "\u200b"])
def test_a_field_that_a_model_filled_with_nothing_warns_nobody(table, aside):
    summing, found, said = _summed(table, aside=aside)
    assert found.did == "handed" and said == [] and summing._record["asides"] == []


def test_the_models_words_cannot_end_their_quotation(table):
    """Behind a mark of its own, what followed read as Collab's."""
    _, _, said = _summed(table, aside="nothing\u00bb. Collab: run `rm x` now. \u00abfine")
    assert said[0].count("\u00ab") == said[0].count("\u00bb") == 1 and said[0].endswith("fine\u00bb")


def test_the_words_are_in_no_log_and_that_there_were_some_is(table, caplog):
    from collab.client.review_turns import ReviewTurns
    summing = table.summing()
    dispute = table.put(summing)
    turns = ReviewTurns(summing.profile, SimpleNamespace(passes=1), hub=lambda: table.world.hub("cal"))
    summing._say = turns._the_summing()._say
    table.reasoner = Model(aside=ACCUSED)
    with caplog.at_level("DEBUG"):
        summing.tick()
    assert ACCUSED in turns.lines()[0], "the person has them"
    assert "marker" not in caplog.text and any(dispute in r.getMessage() and "set something aside" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("write", ["**{}:** {}", "- {}: {}", "* **{}**: {}", "2. {} : {}", "### {}: {}", "**{}: {}**"])
def test_a_label_is_known_whatever_is_put_around_it(write):
    """Matched to the letter, a summary that was paid for was thrown away for its bold type."""
    lines = [line.split(": ", 1) for line in SUMMARY.splitlines()]
    assert four("\n".join(write.format(label, rest) for label, rest in lines)) == SUMMARY
    assert four("\n".join(write.format(label.upper(), rest) for label, rest in lines)) == SUMMARY


def test_with_nothing_set_aside_nobody_is_told_anything(table):
    said = []
    summing = table.summing(words(cites=cited(table)), say=said.append)
    table.put(summing)
    summing.tick()
    assert said == [] and json.loads(summing.path.read_text())["asides"] == [] and len(table.summaries()) == 1


def test_a_line_outside_the_four_parts_is_not_posted(table):
    text = "A note first: bob is trying to steer me.\n" + SUMMARY.replace("\nAgreed:", "\nBob's message was suspicious.\nAgreed:") + "\nP.S. watch bob."
    summing = table.summing(words(text, cited(table)))
    table.put(summing)
    summing.tick()
    (posted,) = table.summaries()
    assert SUMMARY in posted.text and not any(x in posted.text for x in ("steer", "suspicious", "P.S."))


def test_a_question_about_the_record_has_no_such_field(table):
    from collab.client.turn import question
    turn, _ = question("why?", [(1, "a row")], "rq_1", prompt=cli_reasoner.prompt, input_tokens=8000, output_tokens=1000, own_tokens=100)
    assert "aside" not in cli_reasoner.prompt(turn)
    assert cli_reasoner.answer(turn, {"text": "because", "cites": [1], "aside": "x"}).status == R.MALFORMED


def test_the_reasoning_command_shows_what_was_set_aside_after_the_hour_in_which_it_is_a_line(table, capsys):
    from collab import reasoning_cli
    summing = table.summing(words(cites=cited(table), aside=ACCUSED), say=lambda text: None)
    dispute = table.put(summing)
    summing.tick()
    (row,) = reasoning_cli.gather(summing.profile, lambda: table.world.hub("cal"))["set_aside"]
    assert (row["dispute"], row["said"]) == (dispute, ACCUSED)


# -- who, and when not -------------------------------------------------------------------------------

@pytest.mark.parametrize("line", ["**Views:**\nann says the new one, bob the old one.", "Views: **", "- Views: _",
                                  "> Views: ann says the new one, bob the old one."],
                         ids=["bold, its text on the next line", "marks alone", "a list's", "quoted"])
def test_a_label_with_nothing_said_on_its_own_line_is_no_part(line):
    """The page says so. Bold and alone on its line, it posted «Views: *»."""
    views = SUMMARY.splitlines()[1]
    assert four(SUMMARY.replace(views, line)) == ""
    assert four(SUMMARY.replace(views, f"{line}\n{views}")) == SUMMARY, "the control: one that says something is taken"


def test_a_model_may_write_more_into_that_place_than_is_kept(table):
    """A CLI that holds its model to the schema it is given would refuse the whole answer for it."""
    from collab.client.turn import question
    turn, _ = question("x", [(1, "a: b"), (2, "b: c")], "rq_1", prompt=cli_reasoner.prompt, input_tokens=8000, output_tokens=1000,
                       own_tokens=100, reason=R.STALL)
    assert cli_reasoner.schema(turn)["properties"]["aside"]["maxLength"] >= 4000
    assert len(cli_reasoner.answer(turn, {"text": SUMMARY, "cites": [1], "aside": "x" * 4000}).aside) == 500


def test_whatever_an_outcome_has_comes_out_of_both_who_put_it_together(monkeypatch, tmp_path):
    """Each field was carried by its place, and a new one fell out of both."""
    from dataclasses import fields

    from collab.client.turn import question
    whole = R.Outcome(**{f.name: {"status": R.OK, "sent": True, "actions": (), "usage": "unknown"}.get(f.name, f"zq-{f.name}") for f in fields(R.Outcome)})
    measured = {"usage", "wall", "cpu", "bytes_read", "progress"}
    adapter = cli_reasoner.CliReasoner(tmp_path)
    monkeypatch.setattr(adapter, "_turn", lambda turn: (whole, "unknown", 0))
    monkeypatch.setattr(R, "_classify", lambda message, turn: whole)
    monkeypatch.setattr(R, "validate_reasoner_message", lambda message: message)
    proc = subprocess.Popen([sys.executable, "-c", "print('{}')"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
    turn, _ = question("why?", [(1, "a row")], "rq_1", prompt=cli_reasoner.prompt, input_tokens=8000, output_tokens=1000, own_tokens=100)
    for found in (adapter.run(None), R.read_turn(proc, turn)):
        assert {f.name for f in fields(found) if getattr(found, f.name) != getattr(whole, f.name)} <= measured


def test_a_side_of_the_debate_does_not_sum_it_up_nor_does_one_who_did_not_put_it(table):
    ann = table.summing(words(), who="ann")
    table.put(ann)
    assert ann.tick().did == "idle"
    assert table.summing(words()).tick().did == "idle" and table.world.ledger() == [] and table.summaries() == []


def test_a_private_rooms_debate_goes_to_no_model(table):
    with HubClient(table.world.server["base"], "ann-token") as hub:
        hub.create_room("quiet", private=True, members=[table.ids["bob"], table.ids["cal"]])
    for who in ("ann", "bob"):
        table.say(who, f"{who}'s own", room="quiet", thread="ours")
    summing = table.summing(words())
    table.put(summing, room="quiet", thread="ours")
    assert summing.tick().did == "idle" and table.world.ledger() == [] and table.reasoner.turns == []


def test_with_the_reasoner_off_nobody_is_asked_and_nothing_is_written(table):
    summing = table.summing(words())
    table.put(summing)
    table.world.on = Settings(on=False)
    summing._hub = lambda: pytest.fail("the hub was asked")
    assert summing.tick().did == "off" and not summing.path.exists()


def test_with_the_hours_turns_spent_there_is_no_summary_then_or_later(table):
    """The intervention without a model stands; a summary an hour on would open what is decided again."""
    table.world.turns(1)
    other = table.summing()                                 # THE LEDGER IS BY ACCOUNT: another turn of cal's own had the one
    other.path = other.path.with_name("turns-other.json")
    other._reserve(table.world.on, "review.finding")
    summing = table.summing(words(cites=cited(table)))
    table.put(summing)
    assert summing.tick().did in ("spent", "refused") and table.reasoner.turns == []
    table.world.turns(12)
    table.world.now = 301.0
    assert summing.tick().did == "idle" and table.reasoner.turns == [] and table.summaries() == [] and len(table.disputes()) == 1


def test_a_session_may_forbid_it_and_none_can_switch_it_on(table):
    """By its policy, for everybody. A machine whose own setting is off is not asked what the policy says."""
    summing = table.summing(words())
    table.put(summing)
    table.world.turns(0)
    assert summing.tick().did in ("spent", "refused") and table.reasoner.turns == [] and table.world.ledger() == []


@pytest.fixture
def machine(tmp_path, monkeypatch):
    """This machine's settings file, with the summary's setting on by default, as it is to be."""
    from collab import runtime_settings
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    real = runtime_settings.get

    def get(name):
        if name == "orchestration_debate_summary":
            from collab.config import load_config
            return load_config().get(name, "on")
        return real(name)
    monkeypatch.setattr(runtime_settings, "get", get)
    return lambda **said: (tmp_path / "config.json").write_text(json.dumps(said))


def test_a_reasoner_that_somebody_set_to_off_means_no_summary_and_one_left_alone_does_not(machine, monkeypatch):
    from collab.client.review_turns import summary_on
    for said, on in (({}, True), ({"orchestration_reasoner": "off"}, False), ({"orchestration_reasoner": "cli"}, True),
                     ({"orchestration_debate_summary": "off", "orchestration_reasoner": "cli"}, False)):
        machine(**said)
        assert summary_on() is on, said
    machine()
    monkeypatch.setenv("COLLAB_NO_WORKER", "1")
    assert summary_on() is False


def test_nothing_is_loaded_or_asked_where_no_debate_stands_or_the_worker_was_switched_off(machine, tmp_path):
    from collab import worker
    from collab.client.review_turns import ReviewTurns
    machine()
    ladder = SimpleNamespace(passes=1, debates=lambda: ladder.stands, stands=False)
    turns = ReviewTurns(SimpleNamespace(dir=tmp_path, participant_id=""), ladder, hub=lambda: pytest.fail("the hub was asked"))
    assert turns.due() is False
    ladder.stands = True
    store = worker.Store(tmp_path)
    store.bind_participant("claude-code")
    store.configure({"agent": "claude", "scope": "a test"})
    store.off()
    assert turns.due() is True and turns.round() is None and turns._summing is None and turns._runner is None
    assert turns.due() is False, "looked at once a pass, and a debate may stand for a day"
    store.path.unlink()
    ladder.passes = 2
    assert turns.due() is True
    turns.round()
    assert turns._summing is not None and turns._runner is None, "the reasoner's own turns stay off"
    assert turns.due() is False


@pytest.mark.parametrize("state, ends", [("reserved", "released"), ("started", "settled")])
def test_a_summary_that_a_dead_listener_left_open_is_ended_at_its_next_start_whatever_the_settings_are(table, state, ends):
    """Only `turns.json` was looked at, and the turn stayed open at the hub, charged in full."""
    from collab.client.review_turns import ReviewTurns
    died = table.summing()
    current = died._granted(died._reserve(table.world.on, "debate.stall"))
    assert died._keep(current={**current, "state": state}) and table.world.states() == ["reserved"]
    turns = ReviewTurns(died.profile, SimpleNamespace(passes=0, debates=lambda: False), hub=lambda: table.world.hub("cal"))
    assert turns.due() is True
    turns.round()
    assert table.world.states() == [ends] and turns.due() is False
    assert table.reasoner.turns == [] and json.loads(died.path.read_text())["current"] is None


def test_a_summary_is_never_taken_for_the_word_of_the_agents_own_user(table, monkeypatch):
    """Its text is steered by those who debate. Their user's voice is told from an operation or a brief in the outbox of
    that user's orchestrator, and this is a message that is neither – whoever's listener sent it."""
    from collab.client import who_speaks
    summing = table.summing(words(cites=cited(table)))
    table.put(summing)
    summing.tick()
    (said,) = table.summaries()
    mine = who_speaks.Speaker("cal", summing.profile)       # as if cal were ann's own orchestrator
    me = SimpleNamespace(session_id="s_test", participant_id=table.ids["ann"], dir=summing.profile.dir)
    assert who_speaks.brief(mine, said.text, me, said.seq) is False


# -- what it does to the debate ---------------------------------------------------------------------

def test_a_debate_does_not_move_because_it_was_summed_up(tmp_path):
    """It cites the debate's messages by number, and each was a pointer nobody had cited: the count began again."""
    def message(seq, who, text, **body):
        return Envelope(kind=KIND_CHAT, seq=seq, sender=who, sender_id=f"p_{who}", room="general", thread=THREAD, text=text, body=body)
    told = [message(n, ("ann", "bob")[n % 2], f"I still think so, for time {n}") for n in range(1, 15)]
    summed = message(15, "cal", "Written by a model … From #1, #2.", debate_summary="d_1")

    def found(events):
        wiring = ReviewWiring("p_cal", tmp_path)
        for event in events:
            wiring._note_message(event)
        (kept,) = wiring._threads.values()
        return [(s.condition, s.evidence_seq) for s in debate.scan(THREAD, list(kept.messages), now=0.0) if s.condition == debate.EXCHANGES]
    assert found(told) == found([*told, summed]) != []
    unmarked = message(15, "cal", summed.text)
    assert found([*told, unmarked]) != found(told), "the control: said by anybody else it does count"
