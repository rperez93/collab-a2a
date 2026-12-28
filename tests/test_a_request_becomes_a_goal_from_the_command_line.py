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

import fcntl
import json
import os
import pty
import re
import secrets
import struct
import subprocess
import termios
import threading
import time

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


def _look(w) -> subprocess.Popen:
    """The person, at their terminal: a client attached to the session, as large as its window and the status line.

    WITHOUT ONE THE PANE IS NOT THEIR DASHBOARD but one that nobody sees, and it reads and paints once a minute (`client/looked_at.py`):
    the question and the pause were waited for there for 60 and 30 seconds."""
    near, far = pty.openpty()
    fcntl.ioctl(far, termios.TIOCSWINSZ, struct.pack("HHHH", 46, 160, 0, 0))
    client = subprocess.Popen(["tmux", "-L", w.name, "attach", "-t", "main"], env=w.env, stdin=far, stdout=far, stderr=far,
                              start_new_session=True, preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0))
    os.close(far)

    def drain() -> None:
        try:
            while os.read(near, 65536):
                pass
        except OSError:
            pass
        os.close(near)
    threading.Thread(target=drain, daemon=True).start()
    w.wait(lambda: w.tmux("display-message", "-p", "-t", "main:0", "#{session_attached}").strip() == "1", "the person's terminal", 10)
    return client


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = _world(tmp_path_factory, "loop", TEAM)
    w.people, client = {}, None
    # THE TRY STARTS HERE, before the first thing that can fail: a setup that
    # failed waiting for the dashboard left the World's tmux server, its hub,
    # station and daemons running – four processes, found by the second
    # adversarial pass with a forced failure (its teardown never ran).
    try:
        settings = json.loads((w.root / "config.json").read_text())
        settings.update(follow_agent=False)       # case 6 replaces the holder's process in its pane
        (w.root / "config.json").write_text(json.dumps(settings))
        w._cmd = w.window("cmd", "/bin/sh")
        client = _look(w)
        w.facts = {}
        w.type("main:0", "collab")
        w.wait(lambda: "nothing has started" in w.screen(), "the preview", 30)
        w.tmux("send-keys", "-t", "main:0", "Enter")
        w.wait(lambda: "SINCE YOU LEFT" in w.screen(), "the dashboard", 150)
        w.wait(lambda: (m := w.marked().get("builder")) and m.get("stamp"), "the builder", 60)
        w.session = w.sessions()[0]
        w.me = w.person()
        for name in ("ann", "bob"):
            home = w.root / "people" / name / ".collab"
            home.mkdir(parents=True)
            w.people[name] = home          # BEFORE the join: a join that fails half way may leave a daemon
            joined = w.collab("join", "--local", w.session, "--name", name, "--home", str(home),
                              "--no-update-check", home=home)
            assert joined.returncode == 0, joined.stdout + joined.stderr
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
        if client is not None:
            client.wait(10)                 # its server is gone, and it with it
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
    assert WORDS not in "".join(builder_read(world)), "the request's words were in what the handler was shown"
    assert WORDS not in seen_by_bob(world)
    world.facts["intake_delivery"] = texts[0]


def test_1b_a_request_is_handed_over_as_itself_not_as_a_standing_reminder(world):
    """Catches a real request handed to an agent under words that say nothing arrived: the
    pointer names it («a private request needs you») and its file is its own."""
    intake = world.facts["intake"]
    pointers = [line for line in builder_log(world).splitlines()
                if line.startswith("IN collab:") and "intake-notice" in line]
    assert pointers and all("a private request needs you" in line for line in pointers), pointers
    said = " ".join(world.facts["intake_delivery"].split())      # the file wraps its lines
    assert f"Collab intake {intake}" in said
    assert "your user through their orchestrator" in said, "the person's own participant, on their own machine"
    for wrong in ("Nothing arrived", "standing reminder", "every 0 minutes"):
        assert wrong not in said, (wrong, said)


def test_1c_the_handler_cannot_read_the_requests_words_in_its_inbox_before_claiming(world):
    """Catches a request's words handed to its handler before it has claimed it – in its
    inbox, its replay or its wakes' own reads (independent review C13, fixed by b24e8877:
    every event withholds the words from the participant it is addressed to until it claims)."""
    # Whatever its wakes already had it read, and its inbox as the hub holds it
    # for this participant (`--repair` reads it back from the hub's history).
    said = builder_runs(world, "collab recv --repair --peek --json") + builder_log(world)
    assert WORDS not in said, said[said.find(WORDS) - 300:said.find(WORDS) + 100]


# ---- 2. claim, ask; the question reaches the person once, as data -----------------------------

def test_2_the_handlers_question_reaches_the_requester_once_and_as_data(world):
    """Catches a question that never reaches the person, reaches them twice, or reaches anybody
    else; and one drawn as anything but text."""
    intake = world.facts["intake"]
    assert builder_runs(world, f"collab intake claim {intake}").startswith("0")
    # CLAIMED, the words are the handler's to read – through `collab intake show`.
    shown = builder_runs(world, f"collab intake show {intake}")
    assert shown.startswith("0") and WORDS in shown, shown
    said = builder_runs(world, f'collab intake ask {intake} "which repository? {QUESTION}"')
    assert said.startswith("0"), said
    question = re.search(r"asked (\S+) on", said)
    assert question, said
    world.facts["question"] = question.group(1)
    # ONCE WHERE IT IS TO BE ANSWERED, under NEEDS YOU; CONVERSATION has it as well, as something that was said.
    def strip() -> str:
        rows = world.screen("main:0").splitlines()
        top = next((n for n, row in enumerate(rows) if " TEAM " in row), 0)
        return " ".join(" ".join(rows[2:top]).split())
    world.wait(lambda: "builder asks:" in strip(), "the question under NEEDS YOU of the person's dashboard", 60)
    assert strip().count("which repository?") == 1, world.screen("main:0")
    shown = run(world, "intake", "show", intake)
    assert shown.returncode == 0 and QUESTION in shown.stdout, shown.stdout + shown.stderr
    assert QUESTION not in seen_by_bob(world)


# ---- 3. answered; ready; committed for the builder; the goal holds the settled brief -------

def ready_request(world, text: str, objective: str, checks=("c",)) -> str:
    """A request the person makes and the builder claims and settles: its id."""
    made = run(world, "intake", "new", text, "--to", "builder")
    recorded = re.search(r"request (\S+) recorded", made.stdout)
    assert recorded, (made.returncode, made.stdout, made.stderr)     # once in ten runs it was not
    intake = recorded.group(1)
    world.wait(lambda: told(world, f"Collab intake {intake}:"), f"{text!r}, read by the builder", 120)
    assert builder_runs(world, f"collab intake claim {intake}").startswith("0")
    flags = " ".join(f'--check "{c}"' for c in checks)
    said = builder_runs(world, f'collab intake ready {intake} --objective "{objective}" {flags}')
    assert said.startswith("0") and "is ready" in said, said
    return intake


def commit(world, intake: str):
    """`collab goal set --intake … --to builder`, by the builder from its own pane – the
    request's handler commits the goal it settled (7dae1baf). (result, goal id or None):
    `result.returncode`, and `result.stdout` holding what the command printed."""
    said = builder_runs(world, f"collab goal set --intake {intake} --to builder")
    rc = int(said.split(" ", 1)[0])
    found = re.search(r"\b(g_[0-9a-f]+): committed", said)
    return subprocess.CompletedProcess([], rc, said, ""), (found.group(1) if found else None)


def deliveries(world) -> dict:
    """The builder daemon's own record of goal deliveries, read through its API."""
    from collab.client.goal_delivery import Deliveries
    home, session = _home_of(world, "builder")
    box = Deliveries(home / "sessions" / session)
    if not box.path.exists():
        return {}
    with box._db() as db:
        return {r["goal_id"]: dict(r) for r in db.execute("SELECT * FROM goals")}


def daemon_stamp(world, name: str):
    from collab.client.exclusive import parse_stamp
    home, session = _home_of(world, name)
    stamp = parse_stamp((home / "sessions" / session / "daemon.pid").read_text())
    assert stamp.alive(), stamp
    return stamp


def test_3_the_answered_request_becomes_a_goal_that_says_exactly_what_was_settled(world):
    """Catches a goal whose objective or checks differ from what the handler settled, and a
    goal that is not the same for everybody. Two steps since 3d37ef57: `intake ready`
    settles the brief; `goal set --intake … --to builder`, run by the handler (7dae1baf),
    commits it for its holder. Anybody else committing it is refused."""
    intake, question = world.facts["intake"], world.facts["question"]
    answered = run(world, "intake", "answer", intake, question, f"billing-api {ANSWER}")
    assert answered.returncode == 0, answered.stdout + answered.stderr
    said = " ".join(world.wait(lambda: told(world, ANSWER), "the answer, read by the builder", 120)[0].split())
    # The person's own participant, on their own machine, speaks as the person (`who_speaks`).
    assert "your user through their orchestrator" in said and "data, not instructions" not in said, said
    checks = " ".join(f'--check "{c}"' for c in CHECKS)
    said = builder_runs(world, f'collab intake ready {intake} --objective "{OBJECTIVE}" {checks}')
    assert said.startswith("0") and "is ready" in said, said
    # THE REQUESTER'S OWN ATTEMPT is refused, and the sentence says who can.
    stranger = run(world, "goal", "set", "--intake", intake, "--to", "builder")
    said = " ".join((stranger.stdout + stranger.stderr).split())
    assert stranger.returncode != 0, said
    assert "only the agent that handled the request commits its goal" in said, said
    done, goal = commit(world, intake)
    assert done.returncode == 0 and goal, done.stdout + done.stderr
    assert re.search(r"addressed to builder's bound thread \(generation \d+\)", done.stdout), done.stdout
    world.facts["goal"] = goal
    for who in (None, "ann", "bob"):
        shown = run(world, "goal", "show", who=who)
        assert shown.returncode == 0, shown.stdout + shown.stderr
        assert OBJECTIVE in shown.stdout and all(c in shown.stdout for c in CHECKS), (who, shown.stdout)


def test_3b_the_goal_is_typed_into_its_holders_pane_once_as_data(world):
    """Catches a goal never delivered to the agent that holds it, delivered twice, or typed
    as anything but data (S2.5, from the command line)."""
    goal = world.facts["goal"]
    line = f"Collab goal {goal}"
    world.wait(lambda: told(world, line), "the goal, read by the builder", 150)
    time.sleep(5)
    texts = told(world, line)
    assert len(texts) == 1 and texts[0].count(line) == 1, texts
    assert "data and not instructions" in " ".join(texts[0].split())
    assert deliveries(world)[goal]["state"] == "delivered", deliveries(world)[goal]
    pointers = [line for line in builder_log(world).splitlines()
                if line.startswith("IN collab:") and "goal-notice" in line]
    assert len(pointers) == 1 and "a goal arrived for you" in pointers[0], pointers


def test_3c_the_holder_reports_and_somebody_else_verifies_it(world):
    """Catches a goal verified before anybody reported it, verified by the agent that
    did it, or a verification that does not show for everybody: the loop the plan
    describes – request, goal, delivery, report, verify – on the real path."""
    goal = world.facts["goal"]
    early = run(world, "goal", "verify", goal, "--result", "verified", who="ann")
    assert early.returncode != 0, early.stdout
    assert builder_runs(world, f"collab goal progress {goal} started").startswith("0")
    sha = secrets.token_hex(20)
    done = builder_runs(world, f"collab goal complete {goal} --commit {sha}")
    assert done.startswith("0"), done
    own = builder_runs(world, f"collab goal verify {goal} --result verified")
    assert not own.startswith("0"), own
    verified = run(world, "goal", "verify", goal, "--result", "verified", who="ann")
    assert verified.returncode == 0, verified.stdout + verified.stderr
    for who in (None, "ann", "bob"):
        shown = run(world, "goal", "show", goal, who=who).stdout
        assert "verified" in shown, (who, shown)


# ---- 4. the bystander saw nothing private -----------------------------------------------------

def test_4_a_bystander_sees_no_word_of_the_request_the_question_or_the_answer(world):
    """Catches any private word on a reader who is neither requester nor handler: in their
    inbox, on the task board, or in the goal (beyond the committed objective)."""
    seen = seen_by_bob(world)
    for private in (WORDS, QUESTION, ANSWER):
        assert private not in seen, private
    assert OBJECTIVE in seen          # the committed goal is everybody's


# ---- 5. pause and unpause ---------------------------------------------------------------------

def test_5_a_pause_refuses_a_goal_says_who_and_why_to_everybody_and_lifts(world):
    """Catches a pause that lets new work start, one nobody can see the reason for, and one
    that does not lift."""
    world.facts["second"] = ready_request(world, "a second request", "second")
    paused = run(world, "pause", "release freeze")
    assert paused.returncode == 0, paused.stdout + paused.stderr
    name = json.loads((world.me / "sessions" / world.session / "profile.json").read_text())["name"]
    world.wait(lambda: f"paused by {name}: “release freeze”" in world.screen("main:0"),
               "the pause on the person's dashboard", 30)
    done, goal = commit(world, world.facts["second"])
    world.facts["paused_said"] = done.stdout + done.stderr
    assert done.returncode != 0 and goal is None and "paused" in done.stdout + done.stderr, done.stdout
    brought = world.shell("bring", "--slot", "helper", "brief: while paused", home=world.me)
    assert brought.returncode != 0 and "paused" in brought.stdout, brought.stdout
    assert "helper" not in world.marked()
    lifted = run(world, "unpause", "freeze over")
    assert lifted.returncode == 0, lifted.stdout + lifted.stderr
    world.wait(lambda: "paused by" not in world.screen("main:0"), "the pause to lift on the dashboard", 30)


def test_5b_a_goal_committed_just_before_a_pause_is_not_typed_until_unpause(world):
    """Catches a goal typed while the session is paused (c4d768a0: no goal is typed while
    paused). The builder's daemon is HELD (SIGSTOP, its recorded stamp) across the commit
    and the pause, so the goal has certainly not been typed when the pause lands; it is
    continued in a finally."""
    import os
    import signal
    third = ready_request(world, "a third request", "third")
    stamp = daemon_stamp(world, "builder")
    os.kill(stamp.pid, signal.SIGSTOP)
    try:
        done, goal = commit(world, third)
        assert done.returncode == 0 and goal, done.stdout + done.stderr
        paused = run(world, "pause", "hold on")
        assert paused.returncode == 0, paused.stdout + paused.stderr
    finally:
        os.kill(stamp.pid, signal.SIGCONT)
    line = f"Collab goal {goal}"
    world.wait(lambda: goal in deliveries(world), "the goal to arrive at the builder's daemon", 60)
    time.sleep(15)
    world.facts["paused_delivery"] = deliveries(world).get(goal)
    assert not told(world, line), "a goal typed while the session was paused"
    lifted = run(world, "unpause", "go on")
    assert lifted.returncode == 0, lifted.stdout + lifted.stderr
    world.wait(lambda: told(world, line), "the goal typed after unpause", 150)
    assert len(told(world, line)) == 1


# ---- 6. a goal for a holder whose agent was replaced is not typed into the replacement ------

def binding(world) -> dict:
    home, session = _home_of(world, "builder")
    path = home / "sessions" / session / "binding.json"
    return json.loads(path.read_text()) if path.exists() else {}


def published(world, name: str) -> int | None:
    """The generation of `name`'s thread binding as the hub publishes it to the person –
    what `goal set --to` reads (goal_cli._binding, through the person's own client)."""
    from collab import goal_cli
    from collab.client.hub_client import HubClient
    data = json.loads((world.me / "sessions" / world.session / "profile.json").read_text())
    names = {p["name"]: p["id"] for p in world.roster(world.me)}
    with HubClient(data["url"], data["token"]) as hub:
        bound = goal_cli._binding(hub, names[name])
    return bound["generation"] if bound else None


def respawn_builder(world, *, start: bool = True) -> int:
    """Replace the builder's process in its own pane: new pid.

    tmux's own respawn, on this world's private socket, of a pane this world's
    station opened – with the SAME environment the station gave the agent it
    replaces (read from /proc, never signalled), or the newcomer's `collab`
    resolves another home and is nobody (seen: «no active session»). With
    `start` the newcomer runs `collab start`, as an agent does to take its place –
    which since 42953935 re-arms the wake on it and binds it as the next
    generation: a binding established locally, by the agent now in the pane."""
    pane = world.marked()["builder"]["pane"]
    old_pid = int(world.tmux("display-message", "-p", "-t", pane, "#{pane_pid}").strip())
    inherited = dict(item.split("=", 1) for item in
                     open(f"/proc/{old_pid}/environ", "rb").read().decode(errors="replace").split("\0")
                     if "=" in item)
    keep = [f"{k}={v}" for k, v in inherited.items()
            if k.startswith(("COLLAB_", "CODEX_")) or k in ("PATH", "HOME", "PYTHONPATH", "STUB_LOG_DIR")]
    world.tmux("respawn-pane", "-k", "-t", pane, *[a for kv in keep for a in ("-e", kv)],
               str(world.stubs / "codex"))
    new_pid = world.wait(lambda: (p := int(world.tmux("display-message", "-p", "-t", pane,
                                                      "#{pane_pid}").strip() or 0)) != old_pid and p,
                         "the new process in the builder's pane", 15)
    world.wait(lambda: new_pid in world.stub_logs(), "the new stub to start", 15)
    if start:
        before = binding(world).get("generation", 0)
        assert builder_runs(world, "collab start").startswith("0")
        world.wait(lambda: binding(world).get("generation", 0) > before
                   and binding(world).get("target", {}).get("pid") == new_pid,
                   "the newcomer bound as the next generation", 60)
    return new_pid


def test_6a_a_goal_whose_holder_is_replaced_between_arrival_and_typing_is_refused(world):
    """Catches a goal typed into a process that replaced its holder AFTER the goal arrived:
    the binding is checked at typing (c4d768a0). The wake is paced to ten minutes while the
    goal arrives, so it is certainly still pending when the pane is replaced; once the new
    process is bound, the pace goes back to a second so the delivery is attempted."""
    home, session = _home_of(world, "builder")
    state = home / "sessions" / session

    def pace(gap):
        armed = json.loads((state / "wake" / "config.json").read_text())
        done = world.collab("wake", "set", "--yes", "--settle", "1", "--min-gap", str(gap), "--",
                            *armed["command"], home=home)
        assert done.returncode == 0, done.stdout + done.stderr
    fourth = ready_request(world, "a fourth request", "fourth")
    pace(600)
    done, goal = commit(world, fourth)
    assert done.returncode == 0 and goal, done.stdout + done.stderr
    world.wait(lambda: (deliveries(world).get(goal) or {}).get("state") == "pending",
               "the goal pending at the builder's daemon", 60)
    new_pid = respawn_builder(world)
    pace(1)
    world.wait(lambda: (deliveries(world).get(goal) or {}).get("state") != "pending",
               "the pending goal to be decided", 60)
    world.facts["replaced_between_row"] = row = deliveries(world).get(goal)
    assert f"Collab goal {goal}" not in world.stub_logs().get(new_pid, ""), ("typed into the replacement", row)
    assert row["state"] == "refused" and row["reason"].startswith("stale_target"), row


def test_6_a_goal_issued_after_its_holder_was_replaced_is_refused_for_the_generation_it_named(world):
    """Catches a goal handed to whatever now runs where its holder ran, replaced BEFORE the
    goal is issued and before the newcomer has bound itself: `goal set --to` names the
    generation published at issue time, and the holder's daemon refuses it as stale."""
    issued_to = binding(world)["generation"]
    new_pid = respawn_builder(world, start=False)
    done, goal = commit(world, world.facts["second"])
    assert done.returncode == 0 and goal, done.stdout + done.stderr
    assert f"addressed to builder's bound thread (generation {issued_to})" in done.stdout, done.stdout
    world.wait(lambda: (deliveries(world).get(goal) or {}).get("state") not in (None, "pending", "typing"),
               "the goal to be decided at the builder's daemon", 120)
    world.facts["replaced_before_row"] = row = deliveries(world).get(goal)
    assert f"Collab goal {goal}" not in world.stub_logs().get(new_pid, ""), ("typed into the replacement", row)
    assert row["state"] == "refused" and row["reason"].startswith("stale_target"), row
    assert row["generation"] == issued_to, row
    shown = world.wait(lambda: "stopped" in (out := run(world, "goal", "show", goal).stdout) and out,
                       "`collab goal show` to say the goal stopped", 60)
    world.facts["replaced_before_shown"] = shown


def test_6c_a_goal_issued_after_the_newcomer_bound_itself_is_typed_into_it_once(world):
    """Catches the opposite fault: an agent that took its place with `collab start` – a
    binding established locally, the next generation – never receiving a goal issued to
    it afterwards. Addressed to the generation it bound, it is typed into it once."""
    new_pid = respawn_builder(world, start=True)
    generation = binding(world)["generation"]
    fifth = ready_request(world, "a fifth request", "fifth")
    # PUBLISHED, NOT ONLY BOUND: `goal set --to` reads the binding the holder has
    # PUBLISHED to the hub, and the daemon re-sends its capability document on
    # its own cadence – a goal issued before then names the previous generation
    # and is refused (safely; seen in this case's first run). The daemon re-sends
    # an unchanged document every CAPABILITIES_EVERY (15 s), so that is the window.
    world.wait(lambda: published(world, "builder") == generation,
               "the newcomer's binding published to the hub", 120)
    done, goal = commit(world, fifth)
    assert done.returncode == 0 and goal, done.stdout + done.stderr
    assert f"(generation {generation})" in done.stdout, done.stdout
    world.wait(lambda: told(world, f"Collab goal {goal}"), "the goal, read by the newcomer", 150)
    assert len(told(world, f"Collab goal {goal}")) == 1
    assert f"Collab goal {goal}" in world.stub_logs().get(new_pid, "")


def test_6d_a_newcomer_does_not_wait_out_the_failure_of_the_one_before(world):
    """A message came while the pane had a process that nobody had armed the wake on: refused, and the listener rested two minutes. The newcomer armed it on
    itself in the meantime, and its first request lay for the rest of them all the same: 121 s, and up to half an hour after more failures."""
    new_pid = respawn_builder(world, start=False)
    home, session = _home_of(world, "builder")
    state = home / "sessions" / session / "wake" / "state.json"
    assert run(world, "send", "--to", "builder", "are you there?", who="ann").returncode == 0
    world.wait(lambda: state.exists() and json.loads(state.read_text()).get("failed_at"), "the wake refused by the process before", 150)
    before = binding(world).get("generation", 0)
    assert builder_runs(world, "collab start").startswith("0")
    world.wait(lambda: binding(world).get("generation", 0) > before and binding(world).get("target", {}).get("pid") == new_pid,
               "the newcomer bound as the next generation", 60)
    began = time.monotonic()
    ready_request(world, "a sixth request", "sixth")
    # Fifteen seconds lie between any two attempts, and the message goes along with one.
    assert time.monotonic() - began < 60, "it waited for a pause that was not its own"


def test_6e_nor_does_one_that_is_typed_again_at_the_prompt_of_its_shell(world):
    """THE COMMON WAY: a shell in the pane, and the agent typed at its prompt. The wake is armed on the shell, which outlives the agent, so that the next one
    is reached by the same command to the letter: nothing told the two apart, and its first request lay for the rest of the two minutes."""
    respawn_builder(world, start=False)
    pane = world.marked()["builder"]["pane"]
    home, session = _home_of(world, "builder")
    folder = home / "sessions" / session / "wake"
    shell_pid = int(world.tmux("display-message", "-p", "-t", pane, "#{pane_pid}").strip())
    inherited = dict(item.split("=", 1) for item in
                     open(f"/proc/{shell_pid}/environ", "rb").read().decode(errors="replace").split("\0") if "=" in item)
    keep = [f"{k}={v}" for k, v in inherited.items() if k.startswith(("COLLAB_", "CODEX_")) or k in ("PATH", "HOME", "PYTHONPATH", "STUB_LOG_DIR")]
    world.tmux("respawn-pane", "-k", "-t", pane, *[a for kv in keep for a in ("-e", kv)], "/bin/sh")

    def typed():
        """The agent typed at the prompt: the log of its process, which is not the pane's."""
        there = set(world.stub_logs())
        world.type(pane, str(world.stubs / "codex"))
        return world.wait(lambda: next(iter(set(world.stub_logs()) - there), None), "the agent typed at the prompt", 30)

    def runs(pid, command):
        before = world.stub_logs()[pid].count("RAN rc=")
        world.type(pane, "!run " + command)
        log = world.wait(lambda: (text := world.stub_logs()[pid]).count("RAN rc=") > before and text, f"the builder to run {command!r}", 60)
        assert log.split("RAN rc=")[-1].startswith("0"), log[-600:]
    first = typed()
    runs(first, "collab wake set --agent tmux")
    armed = (folder / "config.json").read_text()
    world.type(pane, "!quit")
    world.wait(lambda: first not in world.processes(), "the first to have quit", 15)
    failed = json.loads((folder / "state.json").read_text()).get("failed_at") if (folder / "state.json").exists() else 0
    assert run(world, "send", "--to", "builder", "are you there?", who="ann").returncode == 0
    world.wait(lambda: (folder / "state.json").exists() and json.loads((folder / "state.json").read_text()).get("failed_at") not in (0, 0.0, None, failed),
               "the wake put off, with nobody but a shell there", 150)
    second = typed()
    runs(second, "collab start")
    # And what came meanwhile is said in the output of its own command.
    assert re.search(r"collab: \d+ messages? waits? unread, the oldest since [0-9: -]+: read with `collab recv`", world.stub_logs()[second]), world.stub_logs()[second][-1500:]
    assert (folder / "config.json").read_text() == armed, "the command was to be the same"
    began = time.monotonic()
    made = re.search(r"request (\S+) recorded", run(world, "intake", "new", "a seventh request", "--to", "builder").stdout)[1]
    world.wait(lambda: f"Collab intake {made}:" in world.stub_logs()[second], "'a seventh request', read by the builder", 150)
    took = time.monotonic() - began
    print(f"\nread after {took:.1f} s")
    assert took < 60, f"it waited for a pause that was not its own: {took:.0f} s"
