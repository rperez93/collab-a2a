"""R3.8: a participant's conversation worker runs on that participant's own CLI.

A worker speaks in its participant's name. A Claude Code participant answered
by a Codex model is somebody else talking for it, on another account, under
another provider's terms — and until R3.8 three roads led there: the
`worker_agent` setting, `worker start --agent`, and a custom command. These
tests hold the new rule from every side: what is asked for anew and does not
match is refused; what already exists and does not match is HELD — no model
call, the cursor unmoved, one notice — never switched; explicit opt-outs work
exactly as they did; and a configuration that goes stale under a resumed
worker is stopped before any provider process exists.
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from collab import runtime_settings, worker, worker_notices
from collab.client.inbox import Inbox
from collab.client.worker_service import Conversation
from collab.protocol import Envelope

HELD = "worker held: configured for codex, this participant is claude-code"


@pytest.fixture(autouse=True)
def workers_allowed(monkeypatch):
    """conftest sets COLLAB_NO_WORKER and strips every host marker; these
    tests need the worker on and say which CLI is running where it matters."""
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)


@pytest.fixture
def conversation(tmp_path, monkeypatch):
    inbox = Inbox(tmp_path)
    daemon = SimpleNamespace(
        profile=SimpleNamespace(dir=tmp_path, name="alice", participant_id="p_a",
                                url="http://hub", token="test"),
        inbox=inbox, snapshot={"participants": [{"name": "alice", "id": "p_a"},
                                                {"name": "bob", "id": "p_b"}]},
        _http=None)
    calls = []

    async def no_model(*args, **kwargs):
        calls.append(args[0])
        return {"summary": "", "replies": [], "escalations": []}

    monkeypatch.setattr("collab.worker_runtime.run_turn", no_model)
    service = Conversation(daemon)
    service.model_calls = calls
    yield service
    inbox.close()


def _store_as_older_collab(root, config, *, cli="claude-code"):
    """A worker.db an older collab wrote: the configuration was never checked
    against the participant, who has since enrolled from `cli`."""
    store = worker.Store(root)
    store.bind_participant(cli)
    with store._db() as db:
        state = store._state(db)
        state.update(config=config, generation=state["generation"] + 1)
        store._save(db, state)
    return store


LEGACY_CODEX = {"agent": "codex", "scope": "Coordinate", "enabled": True,
                "model": "gpt-5.6-luna", "model_default": True}
LEGACY_COMMAND = {"agent": "command", "scope": "Coordinate", "enabled": True,
                  "command": ["/usr/local/bin/adapter"]}


def _peer(service, seq, text="Question"):
    service.daemon.inbox.record(Envelope(seq=seq, kind="chat", sender="bob",
                                         sender_id="p_b", text=text))


def _held_notices(store):
    return [row for row in store.pending() if row.get("held_notice")]


@pytest.mark.asyncio
async def test_a_stored_cross_provider_worker_is_held_with_one_notice_and_no_model_call(
        conversation):
    """The configuration an older collab chose is held, not switched: nothing
    reaches a model, the cursor stays where it was, and the participant is
    told once in the plan's words — however many ticks and turns follow."""
    store = _store_as_older_collab(conversation.root, LEGACY_CODEX)
    _peer(conversation, 1)
    _peer(conversation, 2)
    for _ in range(3):
        await conversation.tick()
        await conversation.turn()
    assert conversation.model_calls == []
    state = store.status()
    assert state["cursor"] == 0, "a held worker consumed peer messages"
    assert state["config"]["agent"] == "codex", "the hold switched the provider"
    assert state["held"] == HELD
    (notice,) = _held_notices(store)
    assert notice["question"].startswith(HELD)


@pytest.mark.asyncio
async def test_messages_survive_the_hold_and_reach_the_participants_own_worker(
        conversation):
    """Held means kept: once the participant starts its own worker the waiting
    peer messages are its first turn's input, and the notice is gone."""
    store = _store_as_older_collab(conversation.root, LEGACY_CODEX)
    _peer(conversation, 1, "First")
    _peer(conversation, 2, "Second")
    await conversation.turn()
    assert store.check_hold() == HELD
    store.configure({"agent": "claude", "scope": "Coordinate"})
    assert store.check_hold() == "" and _held_notices(store) == []
    seen = []

    async def model(agent, model, payload, *args, **kwargs):
        seen.append((agent, [e["text"] for e in payload["events"]]))
        return {"summary": "", "replies": [], "escalations": []}

    import collab.worker_runtime as runtime
    original = runtime.run_turn
    runtime.run_turn = model
    try:
        await conversation.turn()
    finally:
        runtime.run_turn = original
    assert seen == [("claude", ["First", "Second"])]
    assert store.status()["cursor"] == 2


@pytest.mark.asyncio
async def test_a_custom_command_is_held_when_stored_and_refused_when_asked_for(conversation):
    """A custom command is never the participant's own CLI."""
    store = _store_as_older_collab(conversation.root, LEGACY_COMMAND)
    _peer(conversation, 1)
    await conversation.turn()
    assert conversation.model_calls == []
    assert store.status()["held"] == (
        "worker held: configured for a custom command, this participant is claude-code")
    with pytest.raises(ValueError, match="custom command workers are retired"):
        store.configure({"agent": "command", "command": ["/bin/adapter"], "scope": "x"})
    with pytest.raises(ValueError, match="custom command workers are retired"):
        store.configure({"agent": "claude", "command": ["/bin/adapter"], "scope": "x"})


def test_an_explicit_start_on_another_provider_is_refused_and_changes_nothing(tmp_path):
    """`worker start --agent codex` from a Claude Code participant used to be
    the documented way to cross providers. It is refused before anything is
    written, and the participant's existing worker is untouched."""
    store = worker.Store(tmp_path)
    store.bind_participant("claude-code")
    before = store.configure({"scope": "Coordinate"})
    assert before["agent"] == "claude", "an omitted --agent means the participant's own"
    with pytest.raises(ValueError, match="codex is not this participant's coding agent"):
        store.configure({"agent": "codex", "scope": "Coordinate"})
    assert store.configuration() == before


def test_a_lighter_model_of_the_same_cli_is_still_a_choice(tmp_path):
    """The rule is about the provider, not the model: the per-CLI model
    settings and `--model` keep choosing within the participant's own CLI."""
    store = worker.Store(tmp_path)
    store.bind_participant("claude-code")
    config = store.configure({"agent": "claude", "model": "claude-haiku-5-5", "scope": "x"})
    assert (config["agent"], config["model"]) == ("claude", "claude-haiku-5-5")
    assert store.check_hold() == ""


def test_a_participant_nobody_identified_may_declare_its_provider_once(tmp_path):
    """A human hosting from a plain shell (what a bare `collab` creates) has no
    CLI to detect. An explicit `worker start --agent X` declares it, and from
    then on that declaration is the rule: another provider is refused while
    the worker is on, and changes only through a deliberate off, then start."""
    store = worker.Store(tmp_path)
    with pytest.raises(ValueError, match="was not identified"):
        store.configure({"scope": "Coordinate"})        # nothing named, nothing known
    assert store.configure({"agent": "claude", "scope": "Coordinate"})["agent"] == "claude"
    state = store.status()
    assert (state["participant_cli"], state["participant_cli_source"]) == ("claude-code", "declared")
    with pytest.raises(ValueError, match="codex is not this participant's coding agent"):
        store.configure({"agent": "codex", "scope": "Coordinate"})
    store.off()
    assert store.configure({"agent": "codex", "scope": "Coordinate"})["agent"] == "codex"
    assert store.status()["participant_cli"] == "codex"


def test_a_declared_binding_contradicted_by_a_later_detection_is_held(tmp_path, monkeypatch):
    """A detection never silently overrides what a human declared: the
    worker is held with the one notice, which says how to change it."""
    store = worker.Store(tmp_path)
    store.configure({"agent": "claude", "scope": "Coordinate"})
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-1")
    store.ensure_default()                              # a join from Codex
    reason = store.check_hold()
    assert reason == ("worker held: configured for claude, this participant is codex "
                      "(declared; change it with `collab worker off` then `collab worker start --agent …`)")
    assert store.status()["participant_cli"] == "claude-code", "the declaration was overwritten"
    store.off()
    store.configure({"agent": "codex", "scope": "Coordinate"})   # the deliberate change
    assert store.check_hold() == "" and store.status()["participant_cli_source"] == "declared"


def test_another_provider_named_on_the_command_line_is_refused_for_a_known_cli(tmp_path, monkeypatch):
    """Known host, other provider via `worker start --agent`: never applied.
    Refused at the command, so the participant's running worker is untouched."""
    monkeypatch.setenv("CLAUDECODE", "1")
    store = worker.Store(tmp_path)
    before = store.configure({"scope": "Coordinate"})
    with pytest.raises(ValueError, match="not this participant's coding agent"):
        store.configure({"agent": "codex", "scope": "Coordinate"})
    assert store.configuration() == before and store.check_hold() == ""


def _legacy(root, agent="claude"):
    """worker.db as 2.4 left it: a running worker, and no binding recorded."""
    store = worker.Store(root)
    with store._db() as db:
        state = store._state(db)
        state.update(config={"agent": agent, "scope": "Coordinate", "enabled": True,
                             "model": "", "model_default": True}, generation=1)
        store._save(db, state)
    return store


def test_an_upgraded_daemon_identifies_its_cli_from_the_agent_kind_it_was_spawned_with(
        tmp_path, monkeypatch):
    """onboard.spawn_daemon hands the daemon COLLAB_AGENT_KIND. A matching
    worker from before the upgrade keeps running, and the source is recorded."""
    store = _legacy(tmp_path)
    monkeypatch.setenv("COLLAB_AGENT_KIND", "claude-code")
    assert store.check_hold() == ""
    state = store.status()
    assert (state["participant_cli"], state["participant_cli_source"]) == ("claude-code", "agent_kind")


def test_an_upgraded_daemon_identifies_its_cli_from_the_profiles_recorded_tool(tmp_path):
    """Only the profile knows: telemetry setup recorded the tool at join."""
    store = _legacy(tmp_path)
    (tmp_path / "telemetry-setup.json").write_text(json.dumps({"provider": "claude-code"}))
    assert store.check_hold() == ""
    assert store.status()["participant_cli_source"] == "profile"


def test_an_upgraded_worker_nothing_identifies_keeps_running_as_declared_legacy(tmp_path):
    """No marker, no kind, no profile record: the worker that ran yesterday is
    not held on no evidence. It is taken as declared by its own configuration,
    and `collab worker status` says so."""
    store = _legacy(tmp_path)
    assert store.check_hold() == ""
    state = store.status()
    assert (state["participant_cli"], state["participant_cli_source"]) == (
        "claude-code", "declared (legacy)")


def test_an_upgraded_worker_that_contradicts_a_known_cli_is_still_held(tmp_path, monkeypatch):
    """The upgrade allowance is for an unknown CLI, never against a known one."""
    store = _legacy(tmp_path, agent="codex")
    monkeypatch.setenv("COLLAB_AGENT_KIND", "claude-code")
    assert store.check_hold() == HELD


def test_an_unrecognised_host_gets_no_automatic_worker_and_declares_nothing(tmp_path):
    """Automatic setup never declares: only a person naming a provider does."""
    store = worker.Store(tmp_path)
    store.ensure_default()
    assert store.configuration() is None
    assert "participant_cli" not in store.status()


def test_no_fallback_provider_is_selected_for_an_agent_without_a_worker(tmp_path, monkeypatch):
    """Gemini is recognised but has no worker adapter. Automatic setup must
    leave it without a worker rather than reach for one it has."""
    monkeypatch.setenv("GEMINI_CLI", "1")
    store = worker.Store(tmp_path)
    store.ensure_default()
    assert store.configuration() is None
    assert store.status()["error"] == worker.NO_PROVIDER
    with pytest.raises(ValueError, match="no conversation worker for gemini"):
        store.configure({"agent": "claude", "scope": "Coordinate"})


def test_a_worker_agent_setting_naming_another_cli_is_held_not_chosen(tmp_path, monkeypatch):
    """The migration the plan names: a stored cross-provider `worker_agent`
    becomes held with one notice. No worker is configured, so the coding agent
    reads its peers itself; setting `auto` back gives it its own worker."""
    monkeypatch.setenv("CLAUDECODE", "1")
    runtime_settings.set_value("worker_agent", "codex")
    store = worker.Store(tmp_path)
    store.ensure_default()
    store.ensure_default()
    assert store.configuration() is None
    (notice,) = _held_notices(store)
    assert notice["question"].startswith(HELD)
    runtime_settings.set_value("worker_agent", "auto")
    store.ensure_default()
    assert store.configuration()["agent"] == "claude"
    assert _held_notices(store) == []


def test_the_setting_still_reads_back_a_legacy_value_so_the_hold_is_seen(tmp_path):
    """`runtime_settings.get` answers the default for a value its parser
    rejects. Rejecting `codex` would have turned it into `auto` — a silent
    realignment, with the participant never told."""
    runtime_settings.set_value("worker_agent", "codex")
    assert runtime_settings.get("worker_agent") == "codex"


@pytest.mark.asyncio
async def test_a_resumed_worker_with_a_stale_provider_is_refused_before_any_process_starts(
        conversation, monkeypatch):
    """A worker configured correctly, whose participant then enrols again from
    another CLI: the next turn is refused before a provider process exists —
    checked at the one place every provider is started."""
    store = worker.Store(conversation.root)
    store.bind_participant("claude-code")
    store.configure({"agent": "claude", "scope": "Coordinate"})
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-1")
    store.ensure_default()                         # re-enrolment, from Codex
    spawned = []

    async def no_process(*args, **kwargs):
        spawned.append(args)
        raise AssertionError("a provider process was started")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_process)
    _peer(conversation, 1)
    await conversation.tick()
    await conversation.turn()
    assert spawned == [] and conversation.model_calls == []
    assert store.status()["held"] == (
        "worker held: configured for claude, this participant is codex")


@pytest.mark.asyncio
async def test_a_hold_that_lands_during_a_turn_stops_it_at_the_launch(conversation, monkeypatch):
    """The last look: a budget slot is reserved, then the participant is
    re-enrolled from another CLI before the provider is launched. The turn
    ends there, logged as cancelled, and no model is called."""
    store = worker.Store(conversation.root)
    store.bind_participant("claude-code")
    store.configure({"agent": "claude", "scope": "Coordinate"})
    reserve = worker.Store.reserve_turn

    def reserve_then_reenrol(self, **kwargs):
        result = reserve(self, **kwargs)
        worker.Store(self.path.parent).bind_participant("codex")
        return result

    monkeypatch.setattr(worker.Store, "reserve_turn", reserve_then_reenrol)
    _peer(conversation, 1)
    await conversation.turn()
    assert conversation.model_calls == []
    line = json.loads((conversation.root / "worker.log").read_text().splitlines()[-1])
    assert (line["phase"], line["outcome"], line["error_class"]) == (
        "reserved", "cancelled", "WorkerHeld")
    assert store.status()["cursor"] == 0


def test_a_detached_daemon_trusts_the_recorded_cli_over_its_own_environment(
        tmp_path, monkeypatch):
    """A daemon started from another agent's shell inherits that agent's
    markers. The CLI recorded at enrolment decides, not the environment."""
    store = worker.Store(tmp_path)
    store.bind_participant("claude-code")
    store.configure({"agent": "claude", "scope": "Coordinate"})
    monkeypatch.setenv("CODEX_THREAD_ID", "someone-elses-thread")
    assert store.check_hold() == ""


@pytest.mark.asyncio
async def test_the_opt_outs_are_unchanged_by_a_hold(conversation, monkeypatch):
    """`COLLAB_NO_WORKER` still means no worker and no worker notice, and
    `worker off` still turns the worker off — taking its hold notice with it."""
    store = _store_as_older_collab(conversation.root, LEGACY_CODEX)
    monkeypatch.setenv("COLLAB_NO_WORKER", "1")
    _peer(conversation, 1)
    await conversation.tick()
    assert conversation.model_calls == [] and _held_notices(store) == []
    monkeypatch.delenv("COLLAB_NO_WORKER")
    await conversation.tick()
    assert len(_held_notices(store)) == 1
    store.off()
    assert _held_notices(store) == [] and not store.status()["enabled"]
    assert store.check_hold() == ""


def test_the_doorbell_carries_a_hold_once_and_answering_it_does_not_bring_it_back(tmp_path):
    """ONE notice: the watcher is woken for the hold once, not every
    `worker_notice_repeat`, and acknowledging it in `worker pending` is final
    for as long as the same hold lasts."""
    store = _store_as_older_collab(tmp_path, LEGACY_CODEX)
    store.check_hold()
    notice = worker_notices.claim(tmp_path, now=1000.0, repeat=0, min_gap=0)
    assert notice and HELD in notice["text"]
    assert worker_notices.commit(tmp_path, notice["token"], now=1000.0)
    assert worker_notices.claim(tmp_path, now=99_999.0, repeat=0, min_gap=0) is None
    (held,) = _held_notices(store)
    store.answer(held["id"], "noted")
    for _ in range(3):
        store.check_hold()
        store.ensure_default()
    assert _held_notices(store) == [] and store.status()["held"] == HELD


def test_a_held_worker_agent_setting_rings_once_without_any_worker(tmp_path, monkeypatch):
    """The migration case: `worker_agent codex` under Claude Code configures no
    worker, so the ordinary doorbell (which rings only for an enabled worker)
    would never carry the hold. It is carried once, alone — nothing else a
    disabled worker left behind rings with it — and then never again."""
    monkeypatch.setenv("CLAUDECODE", "1")
    runtime_settings.set_value("worker_agent", "codex")
    store = worker.Store(tmp_path)
    store.ensure_default()
    assert not worker_notices.enabled(tmp_path) and worker_notices.hold_pending(tmp_path)
    notice = worker_notices.claim(tmp_path, now=1000.0, repeat=0, min_gap=0)
    assert notice and HELD in notice["text"]
    assert "needs recovery" not in notice["text"]
    assert worker_notices.still_current(tmp_path, notice["token"], now=1000.0)
    assert worker_notices.commit(tmp_path, notice["token"], now=1000.0)
    assert not worker_notices.hold_pending(tmp_path)
    assert worker_notices.claim(tmp_path, now=99_999.0, repeat=0, min_gap=0) is None


def test_a_participant_without_worker_state_is_never_given_any(tmp_path):
    """Asked on every beat of a participant without a worker: it must not
    create worker.db (which would make the worker service think it exists)."""
    assert worker_notices.hold_pending(tmp_path) is False
    assert not (tmp_path / "worker.db").exists()


def test_opting_out_of_automatic_workers_still_records_whose_cli_this_is(tmp_path, monkeypatch):
    """With `worker_auto_start` off, host and join set no worker up, but they
    are still enrolments: a later `worker start` from a plain shell must find
    the participant's CLI recorded rather than refuse it as unidentified. And
    opting out still creates nothing for a session that has no worker state."""
    runtime_settings.set_value("worker_auto_start", False)
    store = worker.Store(tmp_path)
    monkeypatch.setenv("CLAUDECODE", "1")
    store.ensure_default()
    assert not store.path.exists()
    store.status()                                   # worker state now exists
    store.ensure_default()
    monkeypatch.delenv("CLAUDECODE")                 # later, from a plain shell
    assert store.configure({"scope": "Coordinate"})["agent"] == "claude"


@pytest.mark.parametrize("markers", [
    {"CLAUDECODE": "1"}, {"CODEX_THREAD_ID": "t-1"}, {"ANTIGRAVITY_AGENT": "1"},
    {"CLAUDECODE": "1", "CODEX_THREAD_ID": "t-1"},          # nested: settled by ancestry
    {}])
def test_a_daemons_markers_and_its_agent_kind_never_name_two_different_clis(
        tmp_path, monkeypatch, markers):
    """Review finding 8, DISPROVED: `_identify` may record the daemon's own
    markers as `detected`, and the worry was a daemon carrying a FOREIGN CLI's
    environment. `onboard.spawn_daemon` builds the daemon's environment from
    the spawning CLI's, and sets COLLAB_AGENT_KIND from `current_kind()` —
    which is that same environment's detection. So the two sources a daemon
    has cannot disagree: either they name the same CLI, or one names none."""
    import subprocess
    from collab.client import onboard
    from collab.config import SessionProfile
    for key, value in markers.items():
        monkeypatch.setenv(key, value)
    captured = {}

    class FakePopen:
        def __init__(self, argv, **kwargs):
            captured.update(kwargs["env"])
            self.pid = 1

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setattr(onboard, "is_running", lambda p: None, raising=False)
    profile = SessionProfile(session_id="s_env", url="http://x", name="a", host_name="a",
                             token="t", home=str(tmp_path / "home"))
    onboard.spawn_daemon(profile)
    seen = worker._detected_cli(captured), worker._agent_kind_cli(captured)
    assert "" in seen or seen[0] == seen[1], seen
