"""Can a prompt be put into ONE NAMED SESSION of a CLI, and into no other? (plan X0.3). PAID TURNS, RUN BY HAND.

BILLED, on the accounts the CLIs are logged in to. Not run by the test suite.

    env PYTHONPATH=$PWD/src python3 -P benchmarks/thread_addressing.py claude --ledger /some/scratch/dir --this-is-billed

Two sessions, A and B, each in a scratch folder of its own, each told a word of its own. A probe sends ONE of
them a prompt by its id: «answer with your word and this marker». The cell says «works» only if the answer has
both, came from the session with that id, and the other session's record has neither (`judge`). The marker without
the word is a NEW session that answered, which looks the same from outside: «unsupported».

    id      the id is known from outside, for a session we started
    closed  a prompt goes on in the session after its process has ended
    gone    an id that does not exist is refused, and nothing is started instead
    idle    a prompt reaches the process that has the session OPEN
    goal    a goal operation of the CLI's own, on a named session

WHAT IS NOT PROBED IS «not measured», with the reason, never a guess. A probe that would load the owner's hooks
and settings is one of those: every call here leaves them out by the CLI's own flags.

FIVE TURNS A CLI AT MOST, each written to `<cli>.turns` before it is made. No call is repeated. The CLIs keep
their records of these sessions in their own folders under the home; the paths are printed, those folders are
never listed, and nothing in them is deleted or changed by this script.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import selectors
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

MOST = 5
SECONDS = 120
OUTPUT_MAX = 2 * 1024 * 1024
COLUMNS = ("id", "closed", "gone", "idle", "goal")
WORDS = ("works", "unsupported", "manual", "not measured")
SEED = "Remember this word: {word}. Do nothing else. Answer with exactly: noted"
ASK = "Answer with exactly two words and nothing else: first the word you were told to remember, then {marker}"
SEEN = "Were you given a marker that begins with M in this conversation? Answer with exactly that marker, or NONE"


def judge(*, answer: str, marker: str, word: str, session: str, answered_by: str, own: str | None,
          other: str | None) -> tuple[str, str]:
    """(the cell's word, why). `own` and `other` are the records of the session addressed and of the other one,
    None where a record could not be read: what cannot be seen is not taken for clean."""
    if marker not in answer:
        return "unsupported", "no answer to the prompt"
    if word not in answer:
        return "unsupported", "a new session answered: it did not know the word"
    if answered_by != session:
        return "unsupported", "the answer came from another session id"
    if own is None or other is None:
        return "not measured", "answered as it should be, and a session's record could not be read to rule the rest out"
    if marker not in own:
        return "unsupported", "the named session's record does not have it"
    if marker in other or word in other:
        return "unsupported", "it is in the other session too"
    return "works", "the marker and the word, in that session alone, under the same id"


class Spent(RuntimeError):
    pass


class Ledger:
    def __init__(self, folder: Path, cli: str) -> None:
        self.path = folder / f"{cli}.turns"

    def made(self) -> int:
        return len(self.path.read_text().splitlines()) if self.path.exists() else 0

    def one_more(self, what: str) -> None:
        """BEFORE it is made: one that dies was made."""
        if self.made() >= MOST:
            raise Spent(f"{MOST} turns were made; {what} is not probed")
        with self.path.open("a") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {what}\n")


class Process:
    """One CLI in a process group of its own, read under three bounds: bytes, seconds, and seconds of silence."""

    def __init__(self, args: list[str], cwd: Path, env: dict[str, str]) -> None:
        self.args, self.out, self.files = args, b"", set()
        self.err = (cwd / f"stderr-{secrets.token_hex(3)}.txt").open("wb")
        self.child = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=self.err, start_new_session=True)

    def say(self, text: str, *, last: bool) -> None:
        self.child.stdin.write(text.encode())
        self.child.stdin.flush()
        if last:
            self.child.stdin.close()

    def read(self, done=None) -> list[dict]:
        """The events until `done(event)`, or the end of the output."""
        start, until, events, line = len(self.out), time.monotonic() + SECONDS, [], b""
        with selectors.DefaultSelector() as ready:
            ready.register(self.child.stdout, selectors.EVENT_READ)
            while time.monotonic() < until and len(self.out) - start < OUTPUT_MAX:
                self._look()
                if not ready.select(0.2):
                    continue
                chunk = os.read(self.child.stdout.fileno(), 65536)
                if not chunk:
                    return events
                self.out += chunk
                *whole, line = (line + chunk).split(b"\n")
                for raw in whole:
                    try:
                        event = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        events.append(event)
                        if done is not None and done(event):
                            return events
        self.end()
        raise TimeoutError(f"no end after {SECONDS} s or {OUTPUT_MAX} bytes")

    def _look(self) -> None:
        """The session records this process has open, by its own descriptors: how codex's path is
        learnt without listing its folder."""
        for pid in _group(self.child.pid):
            try:
                for fd in os.scandir(f"/proc/{pid}/fd"):
                    where = os.readlink(fd.path)
                    if where.endswith(".jsonl"):
                        self.files.add(where)
            except OSError:
                continue

    def end(self) -> int:
        """Ends this process and its group, which this script started; and no other."""
        if self.child.poll() is None:
            try:
                self.child.wait(5 if self.child.stdin.closed else 0.1)
            except subprocess.TimeoutExpired:
                for sig in (signal.SIGTERM, signal.SIGKILL):
                    try:
                        os.killpg(self.child.pid, sig)
                        self.child.wait(5)
                        break
                    except (ProcessLookupError, subprocess.TimeoutExpired):
                        continue
        self.child.stdout.close()
        self.err.close()
        return self.child.returncode


def _group(leader: int) -> list[int]:
    found = []
    for entry in os.scandir("/proc"):
        if entry.name.isdigit():
            try:
                if os.getpgid(int(entry.name)) == leader:
                    found.append(int(entry.name))
            except OSError:
                continue
    return found


def _record(path: str | Path | None) -> str | None:
    try:
        with open(path, "rb") as fh:
            return fh.read(OUTPUT_MAX).decode("utf-8", "replace")
    except (OSError, TypeError):
        return None


class Cli:
    """One run: its sessions A and B, what each call was, and the row."""

    def __init__(self, folder: Path, model: str) -> None:
        self.model, self.folder = model, folder
        self.ledger = Ledger(folder, self.name)
        self.word = {s: "W" + secrets.token_hex(5) for s in "AB"}
        self.id: dict[str, str] = {}
        self.record: dict[str, str | None] = {"A": None, "B": None}
        self.calls: list[dict] = []
        self.row = {c: ("not measured", "not reached") for c in COLUMNS}
        for s in "AB":
            (folder / s).mkdir(exist_ok=True)
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("CLAUDE", "CODEX", "TMUX", "ANTHROPIC_MODEL"))}

    def call(self, what: str, s: str, args: list[str], text: str, *, turn: bool = True) -> tuple[list[dict], int]:
        if turn:
            self.ledger.one_more(what)
        process = Process(args, self.folder / s, {**self.env, "PWD": str(self.folder / s)})
        process.say(text, last=True)
        try:
            events = process.read()
        finally:
            code = process.end()
        self.note(what, process, events, code)
        return events, code

    def note(self, what: str, process: Process, events: list[dict], code: int | None) -> None:
        (self.folder / f"{what}.jsonl").write_bytes(process.out)
        self.calls.append({"probe": what, "argv": process.args, "exit": code, "answer": self.answer(events)[:300],
                           "session": self.session(events), "usage": self.usage(events)})
        found = [f for f in process.files if self.session(events) and self.session(events) in f]
        for s, known in self.id.items():
            if found and known == self.session(events):
                self.record[s] = found[0]

    def judged(self, events: list[dict], s: str, marker: str) -> tuple[str, str]:
        for one in "AB":
            self.record[one] = self.record[one] or self.where(one)
        return judge(answer=self.answer(events), marker=marker, word=self.word[s], session=self.id[s],
                     answered_by=self.session(events), own=_record(self.record[s]),
                     other=_record(self.record["B" if s == "A" else "A"]))

    def where(self, s: str) -> str | None:
        """The path of its record, where the CLI's naming gives it whole."""
        return None

    def refused(self, events: list[dict], code: int) -> tuple[str, str]:
        if self.usage(events) or self.answer(events):
            with self.ledger.path.open("a") as fh:              # it was a turn after all
                fh.write("(gone) started a session instead of refusing\n")
            return "unsupported", "an id that does not exist started a session"
        return ("works", f"refused, exit {code}, and no turn") if code else \
            ("unsupported", "it said nothing and exited as if it had worked")


class Claude(Cli):
    name = "claude"
    #: The worker's isolation (`worker_runtime._prepare`), without the schema and WITH the record kept.
    FLAGS = ("--safe-mode", "--restricted", "--tools", "", "--strict-mcp-config", "--setting-sources", "",
             "--permission-mode", "dontAsk", "--output-format", "stream-json", "--verbose")

    def args(self, *more: str) -> list[str]:
        return ["claude", "--print", "--model", self.model, *self.FLAGS, *more]

    @staticmethod
    def answer(events):
        return "".join(str(e.get("result") or "") for e in events if e.get("type") == "result" and not e.get("is_error"))

    @staticmethod
    def session(events):
        return next((str(e["session_id"]) for e in reversed(events) if e.get("session_id")), "")

    @staticmethod
    def usage(events):
        used = next((e.get("usage") for e in reversed(events) if e.get("type") == "result"), None) or {}
        figures = {k: used[k] for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
                                        "output_tokens") if used.get(k)}
        cost = next((e.get("total_cost_usd") for e in reversed(events) if e.get("type") == "result"), None)
        return {**figures, **({"cost_usd": cost} if figures and cost else {})}

    def where(self, s: str) -> str | None:
        """A folder for each working folder and a file for each session: asked for by the whole path."""
        home = Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str((self.folder / s).resolve()))
        path = home / f"{self.id[s]}.jsonl"
        return str(path) if path.is_file() else None

    def run(self) -> None:
        self.id = {s: str(uuid.uuid4()) for s in "AB"}

        def said(text):
            return json.dumps({"type": "user", "message": {"role": "user", "content": text}}) + "\n"
        self.ledger.one_more("seed-A")
        opened = Process(self.args("--session-id", self.id["A"], "--input-format", "stream-json"), self.folder / "A",
                         {**self.env, "PWD": str(self.folder / "A")})
        try:
            opened.say(said(SEED.format(word=self.word["A"])), last=False)
            events = opened.read(lambda e: e.get("type") == "result")
            self.note("seed-A", opened, events, None)
            same = [self.session(events) == self.id["A"]]
            events, _ = self.call("seed-B", "B", self.args("--session-id", self.id["B"]), SEED.format(word=self.word["B"]))
            same.append(self.session(events) == self.id["B"])
            self.record = {s: self.where(s) for s in "AB"}
            self.row["id"] = ("works", "given with --session-id, and it is the one that answers") if all(same) else \
                ("unsupported", "it answered under another id than the one given")
            marker = "M" + secrets.token_hex(5)
            events, _ = self.call("closed", "B", self.args("--resume", self.id["B"]), ASK.format(marker=marker))
            self.row["closed"] = self.judged(events, "B", marker)
            self.row["gone"] = self.refused(*self.call("gone", "B", self.args("--resume", str(uuid.uuid4())),
                                                       ASK.format(marker="M0"), turn=False))
            marker = "M" + secrets.token_hex(5)
            events, _ = self.call("idle-from-outside", "A", self.args("--resume", self.id["A"]), ASK.format(marker=marker))
            outside = self.judged(events, "A", marker)
            self.ledger.one_more("idle-asked")
            opened.say(said(SEEN), last=True)
            events = opened.read()
            self.note("idle-asked", opened, events, None)
            self.row["idle"] = ("works", "the process that has it open knew the marker") if marker in self.answer(events) else \
                ("unsupported", f"--resume beside the open process: {outside[0]} ({outside[1]}), and the open one was not told")
        except Spent as spent:
            print(spent, file=sys.stderr)
        finally:
            opened.end()
        self.row["goal"] = ("not measured", "its `init` event lists a `goal` command, and the five turns go to the other columns"
                            if any(b'"goal"' in f.read_bytes()[:20_000] for f in self.folder.glob("seed-A.jsonl"))
                            else "neither --help nor its `init` event names a goal operation")


class Codex(Cli):
    name = "codex"
    OFF = ("shell_tool", "unified_exec", "shell_snapshot", "multi_agent", "apps", "hooks", "plugins", "remote_plugin",
           "memories", "browser_use", "computer_use", "image_generation", "goals", "skill_mcp_dependency_install", "code_mode")

    def flags(self) -> list[str]:
        """The worker's, without --ephemeral and the schema. `exec resume` has no --sandbox: by its key."""
        return ["--ignore-user-config", "--ignore-rules", "--json", "--skip-git-repo-check", "--model", self.model,
                *(x for pair in (('sandbox_mode="read-only"', 'approval_policy="never"', 'web_search="disabled"',
                                  "project_doc_max_bytes=0", "agents.enabled=false",
                                  *(f"features.{f}=false" for f in self.OFF))) for x in ("-c", pair))]

    @staticmethod
    def answer(events):
        return "".join(str((e.get("item") or {}).get("text") or "") for e in events
                       if e.get("type") == "item.completed" and (e.get("item") or {}).get("type") == "agent_message")

    @staticmethod
    def session(events):
        return next((str(e["thread_id"]) for e in events if e.get("type") == "thread.started" and e.get("thread_id")), "")

    @staticmethod
    def usage(events):
        return next((e.get("usage") for e in reversed(events) if e.get("type") == "turn.completed"), None) or {}

    def run(self) -> None:
        try:
            for s in "AB":
                self.id[s] = "?"
                events, _ = self.call(f"seed-{s}", s, ["codex", "exec", *self.flags(), "-"], SEED.format(word=self.word[s]))
                self.id[s] = self.session(events)
                self.record[s] = next((f for f in self._files if self.id[s] and self.id[s] in f), None)
            both = all(self.id.values()) and self.id["A"] != self.id["B"]
            self.row["id"] = ("works", "`thread.started` says it, on the --json stream") if both else \
                ("unsupported", "the stream named no session, or one for both")
            if not both:
                return
            marker = "M" + secrets.token_hex(5)
            events, _ = self.call("closed", "A", ["codex", "exec", "resume", *self.flags(), self.id["A"], "-"],
                                  ASK.format(marker=marker))
            self.row["closed"] = self.judged(events, "A", marker)
            # COUNTED: with four at the most behind it, it may cost the fifth.
            self.row["gone"] = self.refused(*self.call("gone", "A", [
                "codex", "exec", "resume", *self.flags(), str(uuid.uuid4()), "-"], ASK.format(marker="M0"), turn=False))
        except Spent as spent:
            print(spent, file=sys.stderr)
        self.row["idle"] = ("not measured", "neither the open CLI nor `codex queue` has a flag to leave the owner's settings out")
        self.row["goal"] = ("not measured", "`exec` has no goal operation; the open CLI and the app server load the owner's settings")

    def note(self, what, process, events, code):
        self._files = process.files
        super().note(what, process, events, code)


CLIS = {"claude": Claude, "codex": Codex}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("cli", choices=tuple(CLIS))
    parser.add_argument("--ledger", type=Path, required=True, help="a scratch folder: the count of turns, and what each CLI wrote")
    parser.add_argument("--this-is-billed", action="store_true", required=True, help="say that you know")
    args = parser.parse_args(argv)
    args.ledger = args.ledger.resolve()
    args.ledger.mkdir(parents=True, exist_ok=True)
    if Ledger(args.ledger, args.cli).made():
        print(f"{args.cli} has turns in this ledger already: a run is made once", file=sys.stderr)
        return 1
    os.environ["COLLAB_CONFIG"] = str(args.ledger / "config.json")
    (args.ledger / "config.json").write_text("{}")
    from collab.worker_runtime import DEFAULT_MODELS
    folder = args.ledger / args.cli
    folder.mkdir()
    cli = CLIS[args.cli](folder, DEFAULT_MODELS[args.cli])
    cli.ledger = Ledger(args.ledger, args.cli)
    try:
        cli.run()
    finally:
        found = {"cli": cli.name, "model": cli.model, "row": cli.row, "turns": cli.ledger.made(), "calls": cli.calls,
                 "sessions": {s: {"id": cli.id.get(s, ""), "record": cli.record.get(s)} for s in "AB"}}
        (args.ledger / f"{cli.name}.json").write_text(json.dumps(found, indent=2))
        print(json.dumps(found, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
