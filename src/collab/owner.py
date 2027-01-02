"""Which agent a detached collab process belongs to, and what to do when it goes.

The daemon and the hub are started detached on purpose: an agent's turn ends by
killing everything the turn started, so a listener that has to outlive the turn
must not be in its process group. That is right, and it was the whole story —
nothing in either process ever asked whether the agent was still there.

So they outlived it. An agent quits and its daemon reconnects to the hub for
ever, holding the session's lock, keeping the repository's `agent.lock` fresh,
announcing itself to the machine registry, and answering `collab status` with
«live» — which it is. A host's agent quits and the hub and its ngrok tunnel go
on serving a room with nobody in it, still advertised, still joinable. Nothing
noticed, because nothing was looking.

# The owner is the agent, and only the agent

The obvious answer — follow the process chain that started us and stop when it
is gone — does not work, and the way it fails is worth writing down. A
collab command's ancestry on this machine runs:

    python3 → bash → bash → bash → zsh → claude → zsh → Relay → SessionLeader → init

`init` is in that chain and `init` never exits, so «is any forebear alive» is
permanently true. Meanwhile the three bash processes have all exited before the
daemon has finished starting, so «are they all alive» is permanently false.
Neither end of the chain says anything about the agent.

What does is the agent's own process, named. `claude` is right there in the
middle of that chain, and `/proc/<pid>/comm` says so.[measured on this machine,
2026-09-07] So the owner is found by walking the ancestry for a process whose
command is one of the agents collab knows about, and a chain with no such
process has no owner at all.

# Nothing found is not a reason to stop

An unfound owner means this process follows nobody and runs exactly as it did
before — the pre-existing behaviour, kept deliberately. A daemon started by
hand from a terminal, an agent collab has never heard of, a sandbox that hides
`/proc`, a chain of one: every one of those answers «I cannot tell», and the
destructive reading of «I cannot tell» is a live daemon shutting itself down
because it could not read a file. That trade is the same one `provably_ours`
makes about signalling, and it is made the same way round: a leak is
recoverable, and `collab daemon stop` recovers it.

# The grace period

An agent that has quit and an agent that is restarting look identical for a
few seconds, and restarting is the common one — a person exits, thinks better
of it, and comes back. So the stop waits `ORPHAN_GRACE` after the owner was
last seen, and the first collab command the new agent runs re-owns the session
by rewriting `agent.lock`, which the daemon reads on its next beat.
"""

from __future__ import annotations

import contextlib
import os
import re
import sys
import time
from pathlib import Path
from typing import Callable

from . import own_python
from .client.exclusive import Stamp, decode, stamp_for
from .private_dirs import private_folder

#: How long after its agent disappears a detached process keeps running.
#:
#: Two minutes. Long enough to cover an agent being restarted by somebody who
#: did not mean to close it, or a machine that is briefly too busy to schedule
#: anything; short enough that a session abandoned at the end of a working day
#: is not still advertised, tunnelled and joinable the next morning. It is
#: measured from when the owner was last seen ALIVE rather than from a stop
#: being decided, so a beat that is late does not extend it.
ORPHAN_GRACE = 120.0

#: How the spawning command tells the process it is about to detach who owns
#: it. The environment rather than a file because it is a fact about THIS
#: spawn: `agent.lock` is shared with every other command in the repository and
#: is rewritten by whoever ran last, and a daemon reading only that would adopt
#: the neighbouring agent in a repository where two are at work.
ENV_OWNER = "COLLAB_OWNER"

#: The command each agent runs as, keyed by `hosttool` name, with the vendor
#: page that says so — the same rule `hosttool.MARKERS` follows, and for the
#: same reason: every row is a claim about somebody else's program, and the
#: claim and its source belong in one place.
#:
#: `claude` is the one MEASURED here, read out of `/proc/<pid>/comm` in this
#: project's own session on 2026-09-07. The other seven were checked against
#: each vendor's own install page on 2026-09-07; every one matched what was
#: already written, and none had to be changed. That is a check of the NAME and
#: not of the process shape — how a particular install presents itself to
#: `comm` and to argv is a separate question, and the one `_RUNNER` and
#: `_SCRIPT_SUFFIXES` exist for.
#:
#: Nothing here is destructive when it finds nothing: a name that is wrong costs
#: a process that follows nobody, which is what collab did before this existed.
#:
#: `comm` is what the kernel truncates to fifteen characters, so a longer name
#: is matched on argv instead — see `_wearing_the_name`.
AGENTS: dict[str, tuple[str, ...]] = {
    # https://docs.claude.com/en/docs/claude-code/cli-reference
    "claude-code": ("claude",),
    # https://github.com/openai/codex — `npm i -g @openai/codex`, run as `codex`
    "codex": ("codex",),
    # https://github.com/google-gemini/gemini-cli — `@google/gemini-cli`, `gemini`
    "gemini": ("gemini",),
    # https://antigravity.google/docs/cli/reference — Antigravity CLI, run as `agy`.
    # Measured on 2026-12-09 (agy 1.5.27): `comm=agy`, argv[0]=`agy` (and
    # `/…/agy` under the terminal sandbox where `comm=exe`).
    "antigravity": ("agy",),
    # https://opencode.ai/docs/ — package `opencode-ai`, run as `opencode`
    "opencode": ("opencode",),
    # https://cursor.com/docs/cli/installation — the agent is `cursor-agent`.
    # `cursor` is the editor rather than the agent, and is kept deliberately: a
    # terminal opened inside it is still a session that ends when it does.
    "cursor": ("cursor-agent", "cursor"),
    # https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/install-copilot-cli
    "copilot": ("copilot",),
    # https://goose-docs.ai/ — the package is block-goose-cli, the command `goose`
    "goose": ("goose",),
    # https://ampcode.com/news/npm-package-changes — `@ampcode/cli`, run as `amp`
    "amp": ("amp",),
}

#: Interpreters that run an agent rather than being one. A CLI shipped as a
#: script shows up as its interpreter, and the name worth matching is then the
#: first argument rather than the zeroth.
_RUNNER = re.compile(r"node|nodejs|bun|deno|ruby|sh|python[\d.]*")
#: Of their options, those whose value is the next word, and those after which no script comes: what follows is code, or a module.
_WITH_A_VALUE = frozenset({"-r", "--require", "--import", "--loader", "--experimental-loader", "-C", "--conditions", "-W", "-X"})
_NO_SCRIPT = frozenset({"-c", "-e", "--eval", "-p", "--print", "-m"})
#: Where Claude Code lies by its version's number, or by the name of the script in its package.
_CLAUDE_CODE = ("/claude/versions/", "/@anthropic-ai/claude-code/")

#: What a script's name may end in and still be the agent.
#:
#: JAVASCRIPT ONLY, AND THAT IS THE WHOLE JUSTIFICATION. Four of these eight
#: agents ship as npm packages, and an npm install runs `node …/gemini.js`
#: rather than `node …/gemini`, so without this the interpreter route reaches
#: the right file and fails to recognise it.
#:
#: `.py` was here too and was removed: no agent collab knows ships as a Python
#: script, `python3` IS in `_RUNNER`, and the pair made `python3 anything/
#: codex.py` an agent — so a daemon would follow somebody's own helper script
#: and stop when it exited. A suffix goes in this tuple when an agent that ships
#: with it does, and not before.
_SCRIPT_SUFFIXES = (".js", ".mjs", ".cjs")


def _bare(word: str) -> str:
    """A path's last element, without a script suffix."""
    name = os.path.basename(word)
    for suffix in _SCRIPT_SUFFIXES:
        if name.endswith(suffix):
            return name[:-len(suffix)]
    return name


def program_in(words: list[str]) -> str:
    """The agent's program that this command line starts, "" for none.

    THE ONE READING, for what is in front in a pane and for what is above a command. They were two: `node …/claude-code/cli.js`,
    `…/claude/versions/2.1.358` and `node --max-old-space-size=8192 …/gemini` were agents to the first and nobody to the second,
    so that a command below them was a person's."""
    if not words:
        return ""
    what, runner = words[0], _RUNNER.fullmatch(os.path.basename(words[0]))
    if runner:
        rest = iter(words[1:])
        for what in rest:
            if what in _NO_SCRIPT:
                return ""
            if what in _WITH_A_VALUE:
                next(rest, None)
            elif not what.startswith("-"):
                break
        else:
            return ""
    name = _bare(what) if runner else os.path.basename(what)
    if name in known_names():
        return name
    return "claude" if any(part in what for part in _CLAUDE_CODE) else ""


def known_names() -> tuple[str, ...]:
    """Every command name collab recognises as an agent.

    ALL OF THEM, IN NO PARTICULAR ORDER, and that is the correction. This used
    to take the tool `hosttool` had detected and put its names first, described
    as a preference — and the preference did nothing, because `owner_in` walks
    the process chain and tests each process against the whole set. What
    decides is position in the chain, not position in this tuple.

    Which is the right rule, and the marker is the reason to say so rather than
    quietly keep an ordering that never fires. `hosttool` reads a variable the
    tool sets in the environment of the commands it runs, and that variable is
    INHERITED: measured on 2026-09-07, a `codex` process started from inside a
    Claude Code session was detected as `claude-code`, and the owner found for
    it was still `codex` — because the chain was asked and the marker was not.
    """
    return tuple(name for names in AGENTS.values() for name in names)


def _wearing_the_name(pid: int, names: tuple[str, ...]) -> bool:
    """Does this process present itself as one of `names`?

    Three readings, cheapest first, and each is a claim the process makes about
    itself rather than one a file makes about it. `comm` is the kernel's own
    fifteen-character name; argv[0] is the whole of it; and where argv[0] is an
    interpreter the name is argv[1], because a CLI shipped as a script is run
    by its runtime and named by its path.
    """
    from .client.exclusive import argv

    try:
        with open(f"/proc/{pid}/comm", encoding="utf-8") as fh:
            if fh.read().strip() in names:
                return True
    except OSError:
        pass
    return program_in(argv(pid)) in names


def _table(chain: list[int]) -> dict[int, list[str]]:
    """Every process in the chain and the words describing it, from ONE `ps`.

    For the machines with no `/proc` — macOS, the BSDs — where the per-pid reads
    above fall back to a subprocess each. Twelve forebears is twelve `ps`
    invocations at perhaps twenty milliseconds apiece on every `collab host` and
    every `collab join`, to answer a question one invocation answers. Both
    columns are asked for in that one call, because the second is what names a
    CLI shipped as a script and the whole point is not to go back for it.

    Empty on failure, which sends the caller to the per-pid route rather than to
    a wrong answer. On Linux it is never called at all.
    """
    from . import process_reads

    if not chain:
        return {}
    try:
        # COLUMNS=80 also cut the shared ancestry table before -m/session
        # markers. Match the per-pid wide request and its bounded group runner;
        # a stalled/flooding ps must not retain unlimited stdout or children.
        done = process_reads.ps("-ww", "-o", "pid=,comm=,command=", "-p", ",".join(str(p) for p in chain))
    except (OSError, process_reads.Unread):
        return {}                       # and the per-pid route is told at once that `ps` does not answer
    if done.returncode != 0:
        return {}  # partial output from a failed process proves no identity
    out: dict[int, list[str]] = {}
    for line in done.stdout.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        try:
            out[int(parts[0])] = parts[1:]
        except ValueError:
            continue
    return out


def _named_in(words: list[str], names: tuple[str, ...]) -> bool:
    """Do these `ps` columns name one of `names`?

    The columns are `comm` then the command line, so `words` reads
    `[comm, argv0, argv1, …]`, and the three readings are the same three
    `_wearing_the_name` makes: the kernel's name, the program, and — only when
    the program is an interpreter — what it was asked to run.

    THE LAST CONDITION IS NOT DECORATION. Scanning the argument list for a
    matching word makes `grep claude notes.txt` an agent, and an agent it would
    then follow into oblivion the moment the grep finished.
    """
    # `comm` is a whole path on macOS, and so is read as a command line of one word.
    return bool(words) and (program_in(words[:1]) in names or program_in(words[1:]) in names)


def owner_in(chain: list[int]) -> Stamp | None:
    """The nearest process in this chain that is an agent collab knows.

    Nearest, because two agents started from one terminal share every forebear
    above their own process and differ only in which they meet first — the same
    reasoning `lockfile.claimed_by` uses for its distance. Measured with three
    agents at once on 2026-09-07: each found itself, none found a sibling.

    `process_reads.Unread` where a nearer one did not say what it is: it may
    be the agent, and whoever is found above it is then another one.
    """
    from .client import exclusive

    names = known_names()
    table = {} if exclusive._HAVE_PROC else _table(chain)
    for pid in chain:
        found = (_named_in(table[pid], names) if pid in table
                 else _wearing_the_name(pid, names))
        if found:
            return stamp_for(pid)
    return None


def kinds_in(chain: list[int]) -> list[str]:
    """The `AGENTS` keys of the processes in `chain`, nearest first, each once.

    `owner_in` answers WHERE the nearest agent is; `hosttool.detect` needs to
    know WHICH tools are above it, to settle inherited markers. The same
    readings as `owner_in`, and ONE process table for the whole chain: where
    there is no /proc that table is a `ps`, and asking it per pid cost a second
    one — 41–67 ms each on macOS. Each pid is first tested against every known
    name at once, so a pid that is no agent costs one reading, not eight.
    """
    from .client import exclusive

    if exclusive._HAVE_PROC:
        with _together(chain, SAME_COMMAND):
            return _kinds(chain, {})
    return _kinds(chain, _table(chain))


def _kinds(chain: list[int], table: dict[int, list[str]]) -> list[str]:
    every = known_names()

    def wears(pid: int, names: tuple[str, ...]) -> bool:
        return _named_in(table[pid], names) if pid in table else _wearing_the_name(pid, names)

    kinds: list[str] = []
    for pid in chain:
        if not wears(pid, every):
            continue
        kind = next((k for k, names in AGENTS.items() if wears(pid, names)), "")
        if kind and kind not in kinds:
            kinds.append(kind)
    return kinds


def kind_of(pid: int) -> str:
    """Which `AGENTS` key this one process presents itself as, or ''."""
    found = kinds_in([pid])
    return found[0] if found else ""


#: How a collab daemon describes itself to `argv`. A command whose ancestry
#: contains one is running inside a turn that daemon started.
DAEMON_ARGV = "collab.daemon_main"


def started_by_a_daemon(chain: list[int]) -> bool:
    """Is this command running inside a turn a collab daemon started?

    A wake runs an agent as a CHILD of the daemon — the `codex-exec` recipe
    spawns one outright — so a command issued from inside that turn has the
    woken agent nearest in its own ancestry. Naming it as the owner hands the
    session an agent that exits when the turn does, and two minutes later the
    daemon stops itself, told its agent had gone by the very turn it started.

    ASKED OF THE CHAIN RATHER THAN OF A PID WE WERE GIVEN, so that it holds for
    every place an owner is minted. `cli._who_owns_this` has the cheaper, exact
    form of this test — it knows the listener's pid — and this is the one that
    covers `spawn_env`, where the environment handed to a fresh daemon is the
    first thing it follows and no profile is in scope.
    """
    from .client import exclusive

    # ONE `ps` FOR THE CHAIN WHERE THERE IS NO /proc, for the reason `_table`
    # was written: `exclusive.argv` shells out per pid there, and twelve of
    # those on every `host` and every `join` is a quarter of a second spent
    # answering what one invocation answers. `_table` already asks for the
    # command column, so the words are the same words.
    if not exclusive._HAVE_PROC:
        # `_table` puts `comm` first and the command line after it, so the argv
        # this wants starts one column in.
        table = _table(chain)
        if any(_is_a_daemon(words[1:]) for words in table.values()):
            return True
        # AND THE PIDS IT DID NOT ANSWER FOR. `ps -p a,b,c` omits a pid that has
        # exited between reading the ancestry and asking, and a table with any
        # row in it looked like a complete answer — so a daemon in a missing row
        # read as «no daemon», which is the direction that costs a session.
        chain = [pid for pid in chain if pid not in table]
    from .process_reads import Unread
    silent: Unread | None = None
    for pid in chain:
        try:
            if _is_a_daemon(exclusive.argv(pid)):
                return True
        except Unread as exc:
            silent = silent or exc          # asked on: one further up that says it is a daemon settles it
    if silent is not None:
        raise silent
    return False


def _is_a_daemon(words: list[str]) -> bool:
    """Is this argv a collab daemon, rather than something that mentions one?

    THE ARGUMENT AFTER `-m`, and an interpreter in front of it. Membership
    anywhere in the argument list is not the same claim and is wrong in a way
    that matters — `python3 -m pytest tests/x.py collab.daemon_main` passed it —
    and a substring test over the whole command line is looser still, fooled by
    anything that merely names the module. That is the same looseness that once
    made `grep claude` an agent.

    A daemon is `<python> -m collab.daemon_main <session>`, and has a first line
    in place of the `-m` on Python 3.10 (`own_python.module` reads both). Anything else that
    happens to carry the words is not one.

    WHICH WAY TO LEAN, stated because the obvious reading is backwards. A false
    YES makes `current` return None: the session follows nobody, which is this
    module's documented safe direction and costs a leak. A false NO falls
    through to `owner_in`, names the woken agent, and stops the daemon two
    minutes later — the original bug. So breadth is worth more than precision
    here, and the narrowness above is justified only because `onboard.
    spawn_daemon` is the single launcher and always spells it this way; pipx,
    uv-tool and Homebrew all give a `python*` basename. A launcher that does not
    is a defect to fix here, not a case to shrug at.
    """
    if len(words) < 3 or not os.path.basename(words[0]).startswith("python"):
        return False
    return own_python.module(words) == DAEMON_ARGV


def current(*, or_raise: bool = False) -> Stamp | None:
    """The agent running this command, or None if none can be named.

    WHERE ONE ABOVE US DOES NOT SAY WHAT IT IS, nobody is named, and that is
    said once on this process's standard error: it may be the agent, or the
    daemon whose turn this is. Following nobody costs a listener that is left
    running; following the wrong one ends a session. `or_raise`: for a caller
    to whom that is not nothing (`process_reads.Unread`).
    """
    from . import lockfile
    from .client import exclusive
    from .process_reads import Unread

    chain = lockfile.ancestry()
    try:
        with _together(chain, SAME_COMMAND):
            # OURSELVES HAVE WORDS. Without them it is the asking that failed, a `ps` that was refused, and not that nobody is there.
            if or_raise and chain and chain[0] == os.getpid() and not exclusive.argv(chain[0]):
                raise Unread(0)
            return None if started_by_a_daemon(chain) else owner_in(chain)
    except Unread as exc:
        if or_raise:
            raise
        _say_once(exc)
        return None


_SAID: list[bool] = []


def _say_once(why: Exception) -> None:
    if not _SAID:
        _SAID.append(True)
        with contextlib.suppress(OSError, ValueError):
            print(f"collab could not tell which agent runs this: {why}. It goes on as one that nobody runs", file=sys.stderr)


#: For so long who runs this command is not asked again by it.
SAME_COMMAND = 1.0


def _together(chain: list[int], remembered: float = 0.0) -> contextlib.AbstractContextManager:
    """One read of the whole chain for all that is asked of it here. Without /proc `_table` does the same by one `ps`."""
    from . import process_reads
    from .client import exclusive
    return process_reads.together(chain, remembered=remembered) if exclusive._HAVE_PROC else contextlib.nullcontext()


def nobody_above() -> bool:
    """Is there no agent and no daemon of ours above this command, all the way up, by what each of them says? False where one
    does not say, where one shows no command line at all, or where the way up ends early: that is not «nobody»."""
    from . import lockfile
    from .client import exclusive
    from .process_reads import Unread

    chain = lockfile.ancestry(64)
    # UP TO PROCESS 1 AND THAT ONE TOO: in a container it may be the agent (`docker run -it image claude`). Where the way ends at
    # 0 instead, this was put into the container from outside (`docker exec`), and by whom cannot be seen from here.
    if not chain or lockfile._parent_of(chain[-1]) != 1:
        return False
    chain = [*chain, 1]
    try:
        # AN EMPTY ONE IS REFUSED TOO, as `consent` does: every process on the way up from a terminal was started with words, so
        # none means that they could not be had (a `ps` that was refused, one that has just ended), and an agent has them too.
        with _together(chain):
            return all(exclusive.argv(pid) for pid in chain) and not started_by_a_daemon(chain) and owner_in(chain) is None
    except Unread:
        return False


def spawn_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """`base` with the owner recorded in it, for a process about to be detached.

    Left out entirely when there is no owner, rather than set to something
    empty: a detached process reads «no variable» and «a variable saying
    nothing» the same way, and only one of them survives being passed through
    something that strips empty values.
    """
    env = dict(base if base is not None else os.environ)
    who = current()
    if who is not None:
        env[ENV_OWNER] = who.encode()
    return env


def keep(session_dir: Path | str) -> None:
    """Persist an explicit session-lifetime opt-out, even before processes start.

    A marker is independent of the transient agent lock, which may disappear
    or be rewritten. Reconnecting or restarting a listener must not undo it.
    """
    directory = Path(session_dir)
    private_folder(directory)
    fd = os.open(directory / "keep", os.O_WRONLY | os.O_CREAT | os.O_NONBLOCK, 0o600)
    os.close(fd)


def kept(session_dir: Path | str) -> bool:
    return (Path(session_dir) / "keep").is_file()


def without_owner(base: dict[str, str]) -> dict[str, str]:
    """A kept child must not inherit a parent's COLLAB_OWNER either."""
    env = dict(base)
    env.pop(ENV_OWNER, None)
    return env


def from_env(env: dict[str, str] | None = None) -> Stamp | None:
    """The owner this process was started with, if it was told."""
    source = os.environ if env is None else env
    got = decode(source.get(ENV_OWNER, ""))
    return got if got else None


def recorded(home: Path | str, session_id: str) -> Stamp | None:
    """The owner named by this repository's `agent.lock`, if it is ours.

    THE LIVE ANSWER, and the reason a restart costs nothing: every command an
    agent runs rewrites this file, so an agent that quit and came back under a
    new pid has already said so by the time its first command returns.

    Only when the lock names OUR session. A repository can hold two agents in
    two state directories, and adopting the neighbour's owner would make one
    agent's daemon outlive its own agent for exactly as long as the other kept
    working.
    """
    from . import lockfile

    lock = lockfile.read(home)
    if not lockfile.is_ours(lock, session_id) or lock is None:
        return None
    got = decode(lock.owner)
    return got if got else None


class Follower:
    """Watches one owner, and says when it has been gone long enough.

    Holds the clock rather than reading one off disk, because the question is
    «how long since I last saw it» and the answer belongs to the process that
    has been doing the looking. A restarted daemon starts its own clock, which
    is right: it has not yet failed to see anything.
    """

    def __init__(self, owner: Stamp | None = None, *,
                 grace: float = ORPHAN_GRACE,
                 now: Callable[[], float] = time.monotonic) -> None:
        self.owner = owner
        self.grace = grace
        self.now = now
        #: When the owner was last seen alive, and when it was first missed.
        #: Both None until something has actually been looked at.
        self.seen_at: float | None = None
        self.gone_since: float | None = None

    @property
    def following(self) -> bool:
        return self.owner is not None

    def waiting(self) -> float:
        """Seconds left before an absent owner becomes a stop, or 0.0."""
        if self.gone_since is None:
            return 0.0
        return max(self.grace - (self.now() - self.gone_since), 0.0)

    def look(self, fresh: Stamp | None = None, *, keep: bool = False) -> str:
        """One beat's worth of looking. Says what was found.

        ``"unowned"``   nothing to follow, and nothing to do about it.
        ``"following"`` the agent is there.
        ``"waiting"``   it is not, and the grace period is running.
        ``"gone"``      it is not, and the grace period is over.

        `fresh` is what the repository's lock says right now and takes
        precedence over the owner this process was started with, which is how a
        restarted agent is adopted. A lock that says nothing leaves the
        starting owner in place rather than clearing it — an agent that has
        released the lock on its way out is exactly the case this is for.
        """
        if keep:
            # A live opt-out must also detach followers constructed earlier.
            self.owner = None
            self.seen_at = None
            self.gone_since = None
            return "unowned"
        # A DEAD ONE DOES NOT DISPLACE A LIVE ONE. `recorded` is written by
        # `host` and `join` and by nothing else, so a repository whose lock
        # still names an agent that has quit hands that dead stamp to the next
        # daemon started there — and taken unconditionally it replaced a
        # perfectly live owner and stopped that daemon two minutes later.
        here = None
        if fresh is not None:
            here = fresh.alive()
            if here or self.owner is None or not self.owner.alive():
                self.owner = fresh
            else:
                # WE KEPT OURS, AND WE JUST ASKED IT. Reaching this branch means
                # `self.owner.alive()` was True a line ago, so setting this to
                # None would ask the same question a third time — on the branch
                # the reuse was added for.
                here = True
        if self.owner is None:
            return "unowned"
        # REUSING THE ANSWER ABOVE where there is one. `Stamp.alive` is a
        # signal and two `/proc` reads, and the common path — a live owner on
        # the lock — was asking the same question about the same stamp twice on
        # every beat of both the daemon and the hub.
        if here if here is not None else self.owner.alive():
            self.seen_at = self.now()
            self.gone_since = None
            return "following"
        if self.gone_since is None:
            # Dated from the last sighting where there is one. A beat that ran
            # late must not buy the owner extra time it was not there for.
            self.gone_since = self.seen_at if self.seen_at is not None else self.now()
        return "gone" if (self.now() - self.gone_since) >= self.grace else "waiting"
