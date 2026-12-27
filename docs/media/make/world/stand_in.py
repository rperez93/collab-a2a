"""A stand-in for a coding agent's CLI: it runs the collab commands a story gives it, and thinks nothing.

The pictures show collab, so what collab does in them is real: these programs are started by the station, join as
participants and speak through `collab`. What an agent would have decided is written in `stories/<story>.json`, by
slot: `start` runs once the pane is up, and each rule of `on` runs once, when what collab puts before the agent
matches it: the line typed, the file that line points to, and the unread messages. What a rule's named groups
caught, an id for instance, is there for every later step as `{name}`.
No model is called, and the first line on the screen says so.
"""
import contextlib
import json
import os
import re
import subprocess
import sys
import termios
import time
from pathlib import Path

KIND = Path(sys.argv[0]).name
MARK = {"codex": {"CODEX_THREAD_ID": "stand-in"}, "claude": {"CLAUDECODE": "1"}}[KIND]
ENV = {**os.environ, **MARK}
SLOT = {"claude": "claude-1", "codex": "codex-1"}[KIND]
STORY = Path(os.environ.get("STORY_FILE") or Path.home() / "story.json")
DIM, BOLD, OFF, CYAN = "\x1b[2m", "\x1b[1m", "\x1b[0m", "\x1b[36m"


CAUGHT = {}


def act(steps):
    for step in steps:
        for name, value in CAUGHT.items():
            step = {k: v.replace("{%s}" % name, value) if isinstance(v, str) else v for k, v in step.items()}
        if "wait" in step:
            time.sleep(step["wait"])
        if "watch" in step:
            end = time.monotonic() + 180
            while not (found := re.search(step["for"], subprocess.run(
                    step["watch"], shell=True, env=ENV, capture_output=True, text=True, timeout=60).stdout)):
                assert time.monotonic() < end, step
                time.sleep(1)
            CAUGHT.update({k: v for k, v in found.groupdict().items() if v})
        if "say" in step:
            print(f"{CYAN}●{OFF} {step['say']}", flush=True)
        if "run" in step:
            print(f"{DIM}  $ {step['run']}{OFF}", flush=True)
            done = subprocess.run(step["run"], shell=True, env=ENV, capture_output=True, text=True, timeout=120)
            with open(Path.home() / "stand-in.log", "a") as log:
                log.write(f"{SLOT} rc={done.returncode} {step['run']}\n{done.stdout}{done.stderr}\n")


def worker_turn() -> None:
    """`claude --print` or `codex exec`, as collab's conversation worker calls it: one reply that the story has, in the envelope that CLI ends with.

    THE FIGURES ARE INVENTED, as those of `collab stats --report` are, and stand in the fields that the real one fills. That collab reads,
    adds up and shows them is real. A slot without `worker` has read what there was and answers nobody."""
    story = json.loads(STORY.read_text()).get(SLOT, {})
    said = story.get("worker") or {"to": "", "reply": "", "summary": ""}
    prompt = sys.stdin.read()
    asked = bool(said["reply"]) and said["to"] in prompt.partition("Conversation input:")[2] and not (Path.home() / "worker-replied").exists()
    if asked:
        (Path.home() / "worker-replied").touch()
    # WHAT THE STORY HAS THE AGENT ITSELF ANSWER IS PUT TO THE AGENT, as a worker is told to with what only it can decide.
    given = json.JSONDecoder().raw_decode(prompt.split("Conversation input:\n", 1)[1])[0]
    asks = [{"reason": "decision", "question": event["text"][:2000], "seq": event["seq"], "subject": ""} for event in given.get("events", [])
            if any(re.search(rule["match"], event["text"]) for rule in story.get("on", []))]
    answer = {"summary": said["summary"], "escalations": asks[:4], "replies": [{"text": said["reply"], "to": said["to"], "room": ""}] if asked else []}
    if KIND == "codex":
        Path(sys.argv[sys.argv.index("--output-last-message") + 1]).write_text(json.dumps(answer))
        print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 4350, "output_tokens": 160, "cached_input_tokens": 2800}}), flush=True)
        return
    model, now = sys.argv[sys.argv.index("--model") + 1], int(time.time())
    usage = {"input_tokens": 1550, "output_tokens": 160, "cache_read_input_tokens": 2800, "cache_creation_input_tokens": 600}
    for record in (
            {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {
                "five_hour": {"utilization": 0.42, "resetsAt": now + 5400}, "seven_day": {"utilization": 0.12, "resetsAt": now + 3 * 86400}}}},
            {"type": "assistant", "message": {"usage": usage}},
            {"type": "result", "is_error": False, "usage": usage, "total_cost_usd": 0.004, "modelUsage": {model: {"contextWindow": 200000}},
             "structured_output": answer}):
        print(json.dumps(record), flush=True)


def settle() -> None:
    """The agent has said what it had to say in the session itself; its worker's question is closed, and nobody is told twice."""
    pending = subprocess.run(["collab", "worker", "pending", "--json"], env=ENV, capture_output=True, text=True, timeout=60).stdout
    for one in dict.fromkeys(re.findall(r'"id": "([^"]+)"', pending)):
        subprocess.run(["collab", "worker", "reply", one, "Said in the session already; reply nothing.", "--instruct"], env=ENV, capture_output=True,
                       text=True, timeout=60)


def main():
    if "--print" in sys.argv or "exec" in sys.argv[1:2]:
        return worker_turn()
    if "app-server" in sys.argv:
        # COLLAB ASKS CODEX'S OWN SERVER FOR ITS QUOTA. Taken for a second agent it did the story's part again: one line stood there twice.
        return 1
    if sys.stdin.isatty():
        # An agent's prompt reads keys, not whole lines; collab types only into one that does.
        mode = termios.tcgetattr(0)
        mode[3] &= ~termios.ICANON
        termios.tcsetattr(0, termios.TCSANOW, mode)
    story = json.loads(STORY.read_text()).get(SLOT, {}) if STORY.exists() else {}
    print(f"{BOLD}{SLOT}{OFF} {DIM}· a stand-in for an agent's CLI · no model{OFF}\n", flush=True)
    act(story.get("start", []))
    rules = list(story.get("on", []))
    for line in sys.stdin:
        if not line.startswith("collab:") and not line.strip():
            continue
        heard = line
        with open(Path.home() / "stand-in.log", "a") as log:
            log.write(f"{SLOT} heard {line}")
        if line.startswith("collab:"):
            if pointed := re.search(r"read (/\S+) at the next", line):
                with contextlib.suppress(OSError):
                    heard += Path(pointed[1]).read_text()
            heard += subprocess.run(["collab", "recv", "--json"], env=ENV, capture_output=True, text=True,
                                    timeout=60).stdout
        for rule in list(rules):
            if found := re.search(rule["match"], heard):
                rules.remove(rule)
                CAUGHT.update({k: v for k, v in found.groupdict().items() if v})
                act(rule["do"])
                settle()


if __name__ == "__main__":
    sys.exit(main())
