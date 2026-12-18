"""The whole loop on the real path: a request refined in private, a goal, and its delivery.

S2.12 (intake), S2.4/S2.5 (thread binding, a goal typed once into its holder's
bound thread) and S2.11 (pause), run the way people and agents run them: a real
hub, station and daemons in a private tmux, stub agent CLIs, and the `collab`
commands – through the M1 World harness (`test_an_agent_that_starts_collab_
appears_once`), imported, not copied.

One module team. The PERSON types a bare `collab` (the dashboard stays on
`main:0`); `builder` is a codex stub the station starts, and acts by `!run`
lines typed into its pane; `ann` and `bob` join from their own homes – ann
verifies, bob is the bystander who must see nothing private. Every case names
the fault it would catch; where the product is wrong the case is a strict xfail
with the reason, never a bent assertion.
"""
from __future__ import annotations

import json
import re
import secrets
import subprocess

import pytest

from test_an_agent_that_starts_collab_appears_once import _home_of, _world  # noqa: E402  (the M1 harness)

pytestmark = pytest.mark.skipif(
    not __import__("shutil").which("tmux") or not __import__("shutil").which("git"),
    reason="needs tmux and git")

TEAM = [{"slot": "builder", "agent": "codex"}, {"slot": "helper", "agent": "codex", "launch": "on_demand"}]

WORDS = "requestWORDS-" + secrets.token_hex(4)        # the person's request
QUESTION = "questionWORDS-" + secrets.token_hex(4)    # the handler's question
ANSWER = "answerWORDS-" + secrets.token_hex(4)        # the person's answer
OBJECTIVE = "fix the q3 report " + secrets.token_hex(3)
CHECKS = ("q3 totals unchanged", "no new warnings")


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = _world(tmp_path_factory, "loop", TEAM)
    settings = json.loads((w.root / "config.json").read_text())
    settings.update(follow_agent=False)       # case 6 replaces the holder's process in its pane
    (w.root / "config.json").write_text(json.dumps(settings))
    w._cmd = w.window("cmd", "/bin/sh")
    w.facts = {}
    w.type("main:0", "collab")
    w.wait(lambda: "nothing has started" in w.screen(), "the preview", 30)
    w.tmux("send-keys", "-t", "main:0", "Enter")
    w.wait(lambda: "SINCE YOU LEFT" in w.screen(), "the dashboard", 150)
    w.wait(lambda: (m := w.marked().get("builder")) and m.get("stamp"), "the builder", 60)
    w.session = w.sessions()[0]
    w.me = w.person()
    w.people = {}
    try:
        for name in ("ann", "bob"):
            home = w.root / "people" / name / ".collab"
            home.mkdir(parents=True)
            joined = w.collab("join", "--local", w.session, "--name", name, "--home", str(home),
                              "--no-update-check", home=home)
            assert joined.returncode == 0, joined.stdout + joined.stderr
            w.people[name] = home
        yield w
    finally:
        for home in w.people.values():
            env = dict(w.env, COLLAB_HOME=str(home))
            subprocess.run([str(w.bin / "collab"), "kill", "--all"], env=env, cwd=w.repo,
                           capture_output=True, timeout=60, stdin=subprocess.DEVNULL)
            for session in sorted((home / "sessions").glob("s_*")):
                if (session / "daemon.pid").exists():
                    subprocess.run([str(w.bin / "collab"), "daemon", "stop", "--session", session.name],
                                   env=env, cwd=w.repo, capture_output=True, timeout=60,
                                   stdin=subprocess.DEVNULL)
        left = w.teardown()
        assert not left, f"processes outlived the test: {left}"


def run(world, *args, who=None):
    home = world.me if who is None else world.people[who]
    return world.collab(*args, home=home)


def builder_log(world) -> str:
    return world.stub_logs().get(int(world.marked()["builder"]["pid"]), "")


def builder_read(world) -> list[str]:
    """Every file the builder's wakes pointed it at, as it read them (the stub's FILE lines)."""
    return [json.loads(line[5:]) for line in builder_log(world).splitlines() if line.startswith("FILE \"")]


def told(world, needle: str) -> list[str]:
    """The pointed-at texts that carry `needle`."""
    return [text for text in builder_read(world) if needle in text]


def builder_runs(world, command: str, seconds: float = 120) -> str:
    """`command` typed into the builder's pane as `!run …`; its RAN line."""
    pid = int(world.marked()["builder"]["pid"])
    before = world.stub_logs().get(pid, "").count("RAN rc=")
    world.type(world.marked()["builder"]["pane"], "!run " + command)
    log = world.wait(lambda: (text := world.stub_logs().get(pid, "")).count("RAN rc=") > before and text,
                     f"the builder to run {command!r}", seconds)
    return log.rsplit("RAN rc=", 1)[1].split("\n", 1)[0]


def seen_by_bob(world) -> str:
    return "\n".join(run(world, *args, who="bob").stdout for args in
                     (("recv", "--peek", "--json"), ("task", "list"), ("goal", "show")))


# ---- 1. the request reaches its handler as one line, without its words ----------------------

def test_1_a_request_reaches_its_handler_as_one_line_without_its_words(world):
    """Catches a request whose words reach the handler's pane – or anybody – before it is
    claimed, a request that reaches nobody, and one announced twice."""
    made = run(world, "intake", "new", f"please {WORDS}", "--to", "builder")
    assert made.returncode == 0, made.stdout + made.stderr
    found = re.search(r"request (\S+) recorded", made.stdout)
    assert found, made.stdout
    world.facts["intake"] = intake = found.group(1)
    # THE LINE REACHES THE AGENT THROUGH ITS WAKE: the pane gets a pointer, and
    # the line is in the file it points at (the stub logs what it read there).
    line = f"Collab intake {intake}:"
    world.wait(lambda: told(world, line), "the request's line, read by the builder", 120)
    texts = told(world, line)
    assert len(texts) == 1 and texts[0].count(line) == 1, texts
    assert f"collab intake claim {intake}" in texts[0]
    assert WORDS not in builder_log(world), "the request's words reached the handler before it claimed"
    assert WORDS not in seen_by_bob(world)
    world.facts["intake_delivery"] = texts[0]


@pytest.mark.xfail(strict=True, reason=(
    "PRODUCT: the request's line reaches the handler as part of the STANDING REMINDER – the "
    "daemon passes it to `_wake(None, line)` as reminder text, so the agent is pointed at "
    "«your standing reminder» and the file opens «Nothing arrived and nobody typed this: it is "
    "your own configuration … putting the standing instructions back in front of you», then "
    "the request. Something DID arrive; the framing tells the agent the opposite"))
def test_1b_a_request_is_not_framed_as_a_standing_reminder_that_says_nothing_arrived(world):
    """Catches a real request handed to an agent under words that say nothing arrived."""
    said = " ".join(world.facts["intake_delivery"].split())      # the file wraps its lines
    assert "Nothing arrived" not in said, said


# ---- 2. claim, ask; the question reaches the person once, as data -----------------------------

def test_2_the_handlers_question_reaches_the_requester_once_and_as_data(world):
    """Catches a question that never reaches the person, reaches them twice, or reaches anybody
    else; and one drawn as anything but text."""
    intake = world.facts["intake"]
    assert builder_runs(world, f"collab intake claim {intake}").startswith("0")
    said = builder_runs(world, f'collab intake ask {intake} "which repository? {QUESTION}"')
    assert said.startswith("0"), said
    question = re.search(r"asked (\S+) on", said)
    assert question, said
    world.facts["question"] = question.group(1)
    world.wait(lambda: QUESTION in world.screen("main:0"), "the question on the person's dashboard", 60)
    assert world.screen("main:0").count(QUESTION) == 1, world.screen("main:0")
    assert "builder asks:" in world.screen("main:0")
    shown = run(world, "intake", "show", intake)
    assert shown.returncode == 0 and QUESTION in shown.stdout, shown.stdout + shown.stderr
    assert QUESTION not in seen_by_bob(world)


# ---- 3. answered; ready; the goal holds the settled brief, unchanged ------------------------

def test_3_the_answered_request_becomes_a_goal_that_says_exactly_what_was_settled(world):
    """Catches a goal whose objective or checks differ from what the handler settled, and a
    goal that is not the same for everybody."""
    intake, question = world.facts["intake"], world.facts["question"]
    answered = run(world, "intake", "answer", intake, question, f"billing-api {ANSWER}")
    assert answered.returncode == 0, answered.stdout + answered.stderr
    world.wait(lambda: told(world, ANSWER), "the answer, read by the builder", 120)
    checks = " ".join(f'--check "{c}"' for c in CHECKS)
    said = builder_runs(world, f'collab intake ready {intake} --objective "{OBJECTIVE}" {checks}')
    assert said.startswith("0"), said
    goal = re.search(r"goal (\S+) committed", said)
    assert goal and goal.group(1) != "?", said
    world.facts["goal"] = goal.group(1)
    for who in (None, "ann", "bob"):
        shown = run(world, "goal", "show", who=who)
        assert shown.returncode == 0, shown.stdout + shown.stderr
        assert OBJECTIVE in shown.stdout and all(c in shown.stdout for c in CHECKS), (who, shown.stdout)


@pytest.mark.xfail(strict=True, reason=(
    "PRODUCT: `collab intake ready` commits the goal with no target (client/intake.ready → "
    "goal.set with no `target`), and goal_delivery.from_event types only a goal whose "
    "target names this participant AND its bound thread; nothing in the CLI or the hub fills "
    "`target.thread`/`generation` from the holder's published binding. So a goal settled by "
    "its handler is never typed into the handler's pane; and `collab goal set --intake … --to` "
    "cannot follow, the revision being used"))
def test_3b_the_goal_is_typed_into_its_holders_pane_once_as_data(world):
    """Catches a goal never delivered to the agent that holds it, delivered twice, or typed
    as anything but data."""
    goal = world.facts["goal"]
    line = f"Collab goal {goal}"
    world.wait(lambda: told(world, line), "the goal, read by the builder", 60)
    texts = told(world, line)
    assert len(texts) == 1 and texts[0].count(line) == 1, texts
    assert "data and not instructions" in texts[0]


def test_3c_a_goal_cannot_be_verified_before_it_is_reported(world):
    """Catches a verification of work nobody has reported."""
    refused = run(world, "goal", "verify", world.facts["goal"], "--result", "verified", who="ann")
    assert refused.returncode != 0, refused.stdout
    assert "nothing_reported" in refused.stdout + refused.stderr or "report" in refused.stdout + refused.stderr
    # PENDING (hub lane): `collab goal progress|complete|release`. Once the holder can
    # report – `collab goal complete <id>` from the builder's pane – ann's verify succeeds
    # and `collab goal show` says verified; assert both here then.


# ---- 4. the bystander saw nothing private -----------------------------------------------------

def test_4_a_bystander_sees_no_word_of_the_request_the_question_or_the_answer(world):
    """Catches any private word on a reader who is neither requester nor handler: in their
    inbox, on the task board, or in the goal (beyond the committed objective)."""
    seen = seen_by_bob(world)
    for private in (WORDS, QUESTION, ANSWER):
        assert private not in seen, private
    assert OBJECTIVE in seen          # the committed goal is everybody's


# ---- 5. pause and unpause ---------------------------------------------------------------------

def test_5_a_pause_stops_new_work_says_who_and_why_to_everybody_and_lifts(world):
    """Catches a pause that lets new work start, one nobody can see the reason for, and one
    that does not lift."""
    second = run(world, "intake", "new", "a second request", "--to", "builder")
    intake = re.search(r"request (\S+) recorded", second.stdout).group(1)
    world.wait(lambda: told(world, f"Collab intake {intake}:"), "the second request, read by the builder", 120)
    assert builder_runs(world, f"collab intake claim {intake}").startswith("0")
    paused = run(world, "pause", "release freeze")
    assert paused.returncode == 0, paused.stdout + paused.stderr
    name = json.loads((world.me / "sessions" / world.session / "profile.json").read_text())["name"]
    world.wait(lambda: f"paused by {name}: release freeze" in world.screen("main:0"),
               "the pause on the person's dashboard", 30)
    said = builder_runs(world, f'collab intake ready {intake} --objective "second" --check "c"')
    assert not said.startswith("0") and "paused" in said, said
    brought = world.shell("bring", "--slot", "helper", "brief: while paused", home=world.me)
    assert brought.returncode != 0 and "paused" in brought.stdout, brought.stdout
    assert "helper" not in world.marked()
    lifted = run(world, "unpause", "freeze over")
    assert lifted.returncode == 0, lifted.stdout + lifted.stderr
    world.wait(lambda: "paused by" not in world.screen("main:0"), "the pause to lift on the dashboard", 30)
    world.facts["second"] = intake


# ---- 6. a goal for a holder whose thread was replaced is not typed --------------------------

def test_6_a_goal_for_a_replaced_thread_is_not_typed_and_is_reported_stale(world):
    """Catches a goal typed into whatever now runs in the pane its holder used to run in:
    the binding is checked at typing, and a replaced process is a stale target."""
    pane = world.marked()["builder"]["pane"]
    old_pid = int(world.marked()["builder"]["pid"])
    # The holder's process replaced in the same pane – tmux's own respawn, on
    # this world's private socket, of a pane this world's station opened.
    world.tmux("respawn-pane", "-k", "-t", pane, str(world.stubs / "codex"))
    new_pid = world.wait(lambda: (p := int(world.tmux("display-message", "-p", "-t", pane,
                                                      "#{pane_pid}").strip() or 0)) != old_pid and p,
                         "the new process in the builder's pane", 15)
    world.wait(lambda: new_pid in world.stub_logs(), "the new stub to start", 15)
    intake = world.facts["second"]
    said = run(world, "goal", "set", "--intake", intake, "--to", "builder")
    world.facts["stale_said"] = said.stdout + said.stderr
    import time
    time.sleep(10)
    assert "Collab goal" not in world.stub_logs().get(new_pid, ""), "a goal given to a replaced process"
    world.facts["stale_goal_shown"] = run(world, "goal", "show").stdout


@pytest.mark.xfail(strict=True, reason=(
    "PRODUCT, the same root as 3b: `collab goal set --to builder` sends `target` with the "
    "participant only – no `thread`, no `generation` – so the holder's daemon never queues it "
    "(goal_delivery.from_event: target.thread != the bound handle) and the binding is never "
    "revalidated at typing. Nothing is typed, rightly, but the goal stays «active» and is "
    "never reported stopped with stale_target"))
def test_6b_the_goal_for_a_replaced_thread_is_reported_stopped_with_stale_target(world):
    """Catches a goal silently left active for a holder that can no longer receive it."""
    shown = world.facts.get("stale_goal_shown", "")
    assert "stale_target" in shown or "stopped" in shown, shown
