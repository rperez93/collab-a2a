# Bundle Update Log

## 2026-12-27 (2.5.1, the release)
* **Not yet in the bundle, later than the pin**: no process of collab's own has the folder it was started in on its import path (`own_python.py`); at a plain `http://` address on a network a member asks the host to sign before it sends its token, an invite or a word, on every connection (`client/asks_first.py`), and what that leaves open is in `docs/security.md`; collab's folders are 0700 whatever the umask, by one rule that changes no folder a person made, and a home that belongs to another user is not used (`private_dirs.py`, `docs/state-storage.md`); what a member says of work on a private room's task is told to that room's members, and to everybody else as «private work» (`docs/security.md`); a colour, a machine id, a message's figures and what comes beside its words, and the names of rooms and threads have a limit at the hub (`protocol.py`); a new major version is not installed unasked (`docs/upgrading-to-3.md`). The README and `docs/releases/2.5.md` have the whole list. No concept page was re-read against the tree for this release and none was re-pinned. The pin and verification stamps are unchanged.

## 2026-12-27 (2.5.1: which requests are kept when the hub does not answer)
* **Not yet in the bundle, later than the pin**: a request is written to the outbox once a command has made it; the `collab goal` commands that set, change or report, `collab dispute open` and `reopen`, and `collab decide` first read from the hub, and where it does not answer they end with «nothing was sent» and keep nothing (`goal_cli.py`, `decision_cli.py`). `docs/orchestration-protocol.md` said that every request is kept; that was not so in 2.5.0. No concept page says it. Read in the code, not run. The pin and verification stamps are unchanged.
## 2026-12-27 (2.5.1: a warning ends when its remedy is taken)
* **Update (later than the pin)**: Recorded in [usage figures](collaboration/usage-figures.md) that a usage command's failure goes with the command, that a report by hand stands for thirty minutes beside a status line whose figures can be given to nobody, and that such a status line also finds a home named by hand through the machine registry, by the same proof. The pin and verification stamps are unchanged.
## 2026-12-27 (2.5.1: a new listener is not taken for the one before it)
* **Not yet in the bundle, later than the pin**: whoever starts a listener first takes back the state that the one before it left in `status.json` («starting» in its place), so that `collab join` and `collab daemon start` wait for the new one's own word (`client/onboard.py`). The pin and verification stamps are unchanged.
## 2026-12-27 (2.5.1: what a hub keeps open)
* **Update (later than the pin)**: Recorded in [the security model](operating/security-model.md) that a hub and the shared proxy bound their open connections, a participant's requests, answers under way and request bodies, and what those bounds do not stop; and in [the CLI surface](operating/cli-surface.md) that `collab resume` brings a hosted session back on the address, the port and under the name it had, and what happens to an older collab's shared proxy. Not re-read against the tree: every other statement of the bundle. The pin and verification stamps are unchanged.
## 2026-12-27 (3.0: an agent asked for on another member's machine)
* **Not yet in the bundle, later than the pin**: `collab bring --on NAME` asks for a new agent on the machine that member is on and says each state of it as it comes (`bring_on.py`, `docs/remote-requests.md`). The launch itself is that of 2.5.0; nothing starts on the asker's machine instead, and nothing of collab's own sends one by itself. The pin and verification stamps are unchanged.

## 2026-12-26 (2.5.0, release review)
* **Later than the pin** – the station checks the goal revision shown in NEEDS YOU and refuses to stop mid-launch. While the roster is stale, automatic agents receive no input and their idle limits still apply. Turning off future starts keeps held message counts visible. The pin and verification stamps are unchanged.

## 2026-12-25 (2.5.0, continued: a listener's first start)
* **Not yet in the bundle, later than the pin**: a listener that finds that it compiled files as it started compiles the rest and starts itself again, once, by `exec` (`collab/first_start.py`): the same process, without the up to 17 MiB that compiling left with it. Where nothing can be written it goes on and says so in its log. The pin and verification stamps are unchanged.

## 2026-12-25 (2.5.0, continued: those whose requests a restored host took are told)
* **Not yet in the bundle, later than the pin**: as such a host ends it tells each member that is connected which of their own requests it had recorded (`server/tell_authors.py`), by id and signed. The member's outbox believes it only for requests recorded by that host in that term (`client/former_host.py`); the entry is `former_host` then, its person is told once, and `collab again ID` sends it. Of messages, comments, tasks, files and projects, which are in no outbox, their author is told once how many there are and between which times.

## 2026-12-25 (2.5.0, continued: a late edit of a task's words is kept)
* **Update (later than the pin)**: Recorded in [the task board](collaboration/task-board.md) that a stale edit of a task's title or detail is refused and kept aside for its sender and the task's owner, who may take it once (`server/task_proposals.py`, `docs/orchestration-protocol.md`). Not re-read against the tree: every other statement of that page. The pin and verification stamps are unchanged.

## 2026-12-25 (2.5.0, continued: a dashboard that hears no key rests)
* **Not yet in the bundle, later than the pin**: where every wait for a key ends at once, the dashboard, the settings editor and the demo wait their ordinary quarter of a second and do not ask again at a full core (`tui.KeyWait`); and where their input was a terminal that has gone since, they end, by their own closing part. It is so in 2.4.4 too, by reading. The pin and verification stamps are unchanged.

## 2026-12-25 (2.5.0, continued: what a listener never uses it does not load)
* **Not yet in the bundle, later than the pin**: a listener imports httpx without httpx's own command line (`httpx_alone.py`), asks which skill requests wait without loading every command (`skill_requests.py`), and only a host's looks for the hub's record (`resources.own_roots`). What it does is as it was. The pin and verification stamps are unchanged.

## 2026-12-25 (2.5.0, continued: what a listener frees goes back)
* **Not yet in the bundle, later than the pin**: a listener tells glibc at its start from which size on a block has a mapping of its own, so that Python's table of interned names, freed about every twenty to twenty-five minutes, no longer stays with it (`daemon_main.give_large_blocks_back`). The hub, the station, the dashboard and the commands are as they were. The pin and verification stamps are unchanged.

## 2026-12-24 (2.5.0, continued: a restored host says what it alone holds)
* **Not yet in the bundle, later than the pin**: a host started from a backup made before a handoff lists what it took and may alone hold when it hears of its successor (`server/held_here.py`, `docs/state-storage.md`), and `collab status` and the dashboard on that machine say so; whoever wrote is told nothing. No concept page describes it, and none is claimed as verified against it. The pin and verification stamps are unchanged.

## 2026-12-24 (2.5.0, continued: which target a request may name)
* **Not yet in the bundle, later than the pin**: a member may ask which target a remote request can name on another's machine (`collab remote targets`), where that machine is open to launches in mode `allow`; the listener there answers with the bound name alone, and no agent is woken (`docs/remote-requests.md`). The pin and verification stamps are unchanged.

## 2026-12-24 (2.5.0, continued: a session kept local stays local)
* **Update (later than the pin)**: Recorded in [the command surface](operating/cli-surface.md) that `collab host` keeps a session local that was kept local, as `collab resume` does, until `--tunnel` is said. **Not yet in the bundle**: what a machine without a connection to the session says of it (`docs/troubleshooting.md`). The pin and verification stamps are unchanged.
* **Not yet in the bundle, later than the pin**: a participant's capability document names its repository by a key for each remote, a hash with the session's id in it (`client/repo_access.py`), and `collab who-can --repo .` rules out whoever shares none. The pin and verification stamps are unchanged.
* **Not yet in the bundle, later than the pin**: what a thread is that a goal is addressed to, how it is pinned and what says that it was replaced stands in one adapter for each kind (`client/adapters`: a pane, Claude Code's and the Antigravity CLI's among them, and a Codex thread), and no longer in `client/thread_binding.py`. The pin and verification stamps are unchanged.

## 2026-12-24 (2.5.0, continued: what may wake an agent, who types into its pane, a dashboard one extends)
* **Update (later than the pin)**: Recorded in [the wake page](collaboration/wake.md) that a team slot's `wake_on` narrows what wakes its agent, that a line is typed only into a pane whose process is the one on record by number and start, not while somebody else types there and not under a program opened over the agent, and that whoever sent a remote request is told what became of it, which that page still called planned. The pin and verification stamps are unchanged.
* **Not yet in the bundle, later than the pin**: the listener answers four routine questions itself (`docs/conversation-worker.md`); a debate that goes round is put to somebody and summed up by one model turn (`docs/settings.md`); a reasoning turn of Claude Code's is held to 4,000 tokens out; any member of a shared session may change a goal from a request of its own (`docs/orchestration-protocol.md`); panels that are scripts, `collab panel`, `collab layout` and `collab scene` (`docs/panels.md`); typing into an agent's pane from the dashboard (`docs/security.md`); a station with no agents ends with its session. No concept page describes these, and none is claimed as verified against them. The pin and verification stamps are unchanged.

## 2026-12-24 (2.5.0, continued: a machine's own ceiling, and what else came last)
* **Not yet in the bundle, later than the pin**: a machine counts its own reasoning turns and holds them to a ceiling an hour that no session's policy raises (`client/machine_budget.py`, `docs/settings.md`), and an answer that its own output limit cut is called `cut`; one teammate with room is asked once whether it can help with a goal that stands still (`docs/orchestration-protocol.md`); a conversation worker's attempts at one turn share an id (`docs/state-storage.md`); a host that names no session gets no token (`SPEC.md`, `docs/security.md`); why A2A is kept, and what it costs (`docs/a2a-decision.md`). No concept page describes these, and none is claimed as verified against them. The pin and verification stamps are unchanged.

## 2026-12-24 (2.5.0, continued: a record of every model turn)
* **Not yet in the bundle, later than the pin**: with `diagnostics_trace` on, each model turn leaves one record of what it came to (`turn.ended`: `action`, `no_action`, `failed`, `uncertain`), and each choice of who has a goal next one of its own (`schedule.chosen`), with ids, figures and classes and nobody's words. `collab logs report` counts turns by their outcome and takes none for an operation left incomplete. The pin and verification stamps are unchanged.
* **Not yet in the bundle, later than the pin**: where three words are said on a machine (the slot is `auto`, its launch profile has `unattended_start`, `orchestration_assign` is `start`), an agent that has gone is started again for a goal addressed to it, one at a time, and ended when that is done or after an idle hour; while nobody is there its listener publishes no thread; only for a goal that this machine's own side both gave and last worded, by its own outboxes and launch records (`client/own_side.py`), and only in a session whose every member is of that side (`company` there): when somebody else joins, the agent is ended. The pin and verification stamps are unchanged.

## 2026-12-23 (2.5.0, continued: back sooner once the hub is well)
* **Update (later than the pin)**: Recorded in [the client daemon](architecture/client-daemon.md) that a route check which fails at once brings a pause of four seconds at most for the first five minutes of an absence. The pin and verification stamps are unchanged.

## 2026-12-23 (2.4.3 and 2.4.4: where a token is sent)
* **Update (later than the pin)**: Recorded in [the security model](operating/security-model.md) that `collab host` sends the host's token only to the hub it has started (2.4.3), and that a saved token goes out on a connection only after that connection has said whose hub it is (2.4.4), with what that question cannot tell apart. Not re-read against the tree: every other statement of the bundle.

## 2026-12-22 (2.4.2 and 2.4.3: the room's fresh start, and typing into Claude Code)
* **Update (later than the pin)**: Recorded in [usage figures](collaboration/usage-figures.md) that an agent is started fresh only on its own word (2.4.2), and that into Claude Code the daemon types only where the prompt stands empty and never a `/clear` on its own – not at `new_at` and not for the room's agreement; the agent is told and runs `collab new` itself (2.4.3). Not re-read against the tree: every other statement of the bundle.

## 2026-12-21 (2.5.0, continued: a session can move to another machine)
* **Not yet in the bundle, later than the pin**: a member's machine can keep a copy of a session (`collab standby`), and the host can hand the session to it while both are reachable (`collab handoff`). A host proves itself to members with a signing key, and a new one through a chain of signed grants; a returning host asks whether it still holds the session before its hub publishes anything. The pages here on [the hub](architecture/hub.md), [the state directory](architecture/state-directory.md) and [the security model](operating/security-model.md) describe none of it, and are not claimed as verified against it: see `docs/state-storage.md`, `docs/security.md`, `docs/proxy-hosting.md` and `docs/troubleshooting.md`. The pin and verification stamps are unchanged.

## 2026-12-21 (2.5.0, continued: whose hub it is, and who reviews whom)
* **Not yet in the bundle, later than the pin**: a client now asks a host which session, and under which term, it answers for before its token leaves, and before it takes a refusal as final; the highest term a host has proved is kept in `host-term.json`, with that host's signing key. `hub.db` says whether its file may be written at all. Daemons look over the participants assigned to them, without a model; the dashboard shows assignments, open issues, disputes and waiting remote requests. The pages here on [the daemon](architecture/client-daemon.md), [the state directory](architecture/state-directory.md) and [the security model](operating/security-model.md) describe none of it, and are not claimed as verified against it: see `docs/security.md`, `docs/state-storage.md`, `docs/troubleshooting.md` and `docs/watch-panel.md`. The pin and verification stamps are unchanged.

## 2026-12-17 (2.5.0: a team from one command, shared orchestration, a station that launches)
* **Update (later than the pin)**: Recorded in [the wake page](collaboration/wake.md) that the conversation worker runs only on its participant's own coding agent, recorded in `worker.db` at enrolment: a configuration for another agent, a custom command, or a `worker_agent` naming another agent is held with one notice rather than switched. The pin and verification stamps are unchanged.
* **Not yet in the bundle**: 2.5.0 also adds a bare `collab` that starts a configured team, `collab start` and `collab bring`, a per-machine station that alone starts agent CLIs, typed operations recorded by the hub, shared and single orchestration modes, task reports that somebody else verifies, a dashboard view, private requests refined into versioned goals (`collab intake`, `collab goal`) that their holder reports on and somebody else verifies, a session pause, a session timeline at the hub that `collab ask` reads, and a check of the hub's own public address (`GET /ext/collab/v1/identity`). No concept page describes these yet, and none is claimed as verified here: they are documented in `docs/getting-started.md`, `docs/orchestration-protocol.md`, `docs/watch-panel.md` and the skills. Bringing them into the bundle needs the whole bundle re-read and re-pinned against the new tree, which has not been done.

## 2026-12-10 (2.4.0: Antigravity CLI / agy support)
* **Update (later than the pin)**: Recorded in [usage figures](collaboration/usage-figures.md) first-class support for Google Antigravity CLI (`agy`): host detection (`ANTIGRAVITY_AGENT=1`, `ANTIGRAVITY_CONVERSATION_ID`), process ownership (`agy`), session namespace keying, `~/.gemini/antigravity-cli/settings.json` status line install/uninstall/refresh, native `--provider antigravity` telemetry and `agy usage --json` quota probe, wake recipe (`--agent agy`), tmux compaction (`/compact`, `/clear`), and an isolated `agy` conversation worker (`worker_agy_model`). The pin and verification stamps are unchanged.

## 2026-11-16 (2.3.2: maintenance)
* **Update (later than the pin)**: No change to the documented behaviour beyond the 2.3.1 entry below; 2.3.2 closes background writer threads on request, stops the proxy's log watcher on exit and steadies the test suite (#226, #228, #229). The pin and verification stamps are unchanged.

## 2026-11-16 (2.3.1: notices read what they announced)
* **Update (later than the pin)**: Recorded in [wake](collaboration/wake.md) that a notice is read with `collab recv --notice`, which returns the batch it named rather than the oldest unread rows, and how the daemon ages the unread backlog: 500 rows is where aging starts, not a cap, and what is never aged (#223). The pin and verification stamps are unchanged.

## 2026-11-15 (passkey approval enabled)
* **Update (later than the pin)**: Recorded in [the command surface](operating/cli-surface.md) that, after 2.2.0, `collab consent enrol` off Windows enrols a passkey through the local browser page and the hub advertises `passkey` as well as `hello`; Windows and WSL always use Hello. The pin and verification stamps are unchanged.

## 2026-11-15 (shared proxy state)
* **Update (later than the pin)**: Recorded in [the state directory](architecture/state-directory.md) where the shared machine proxy keeps its state, lock and logs (the peer registry, not a participant home), that an attached hub owns no proxy or tunnel pid, and how the bare-domain primary is claimed, kept and released. Ported from #129 and matched to #182. The pin and verification stamps are unchanged.

## 2026-11-15 (review evidence pinned to commits)
* **Update (later than the pin)**: Recorded in [the command surface](operating/cli-surface.md) that `collab task pr` pins review and test evidence to full commits and warns when the observed head differs (#137). The pin and verification stamps are unchanged.

## 2026-11-15 (durable review documents)
* **Update (later than the pin)**: Recorded in [the command surface](operating/cli-surface.md) that `collab file send` keeps documents until withdrawn, with `--temporary`, `--keep` and `--source` (#135), and that the choice travels with a worker-queued file. The pin and verification stamps are unchanged.

## 2026-11-15 (R7 takeover)
* **Update (later than the pin)**: Recorded in [wake](collaboration/wake.md) that a remote offer's requester is told nothing about its outcome — the «bounded delivery status» in `docs/remote-strong-adoption.md` is not built — and that remote delivery is on by default, with `collab config remote_delivery off` as the hub host's off switch, enforced at prepare and consume. The pin and verification stamps are unchanged.

## 2026-11-14 (no host identity)
* **Update (later than the pin)**: Peers no longer receive the hostname, the OS account or the working directory: `machine` is a label taken from `machine_id`, a random identity generated once per machine and account (not a hash), `user`, `cwd` and `remote` are neither sent nor stored by the hub in new writes, while rows stored earlier stay at rest and are cleaned on output (recorded in `docs/security.md` and SPEC.md, not re-verified against the pinned pages). The pin and verification stamps are unchanged.

## 2026-11-14 (R22b client)
* **Update (later than the pin)**: Recorded in [the command surface](operating/cli-surface.md) the client half of strong approval — `collab consent enrol|keys`, `collab skills ask --strong`, and that a strong request is accepted only through the hub's review and a Hello gesture, never `--human-approved` or a chat reply. The pin and verification stamps are unchanged.

## 2026-11-14 (R11d-2 shared proxy)
* **Update (later than the pin)**: Recorded in [the command surface](operating/cli-surface.md) that `collab host` now attaches to the shared-machine proxy when the `proxy` machine setting or `--tunnel proxy` asks — `off` by default this release — that `--primary` names the bare-domain session explicitly, that moving a session onto the proxy stops its listener, hub and own tunnel first, that a `--no-tunnel` session is never routed, and that `kill --purge` releases the primary. The pin and verification stamps are unchanged.

## 2026-11-14 (default name)
* **Update (later than the pin)**: Recorded in [state ownership](architecture/state-ownership.md) that the default display name no longer comes from git's `user.name` or `$USER` — a legacy machine name is adopted once, else the agent kind and a stable suffix. The pin and verification stamps are unchanged.

## 2026-11-14 (R20 first pass)
* **Update (later than the pin)**: Recorded in [the command surface](operating/cli-surface.md) the commands and flags merged after 2.1.2 — `dashboard`, `config --machine/--kind`, `ngrok_domain`, `resume --keep` and the takeover refusal, `worker reply` answer modes, `watch --panel`, `file list --all` — recorded at `main` df2e2b8 — and that the shared-machine proxy is not yet started by any command. The pin and verification stamps are unchanged.

## 2026-11-14 (identity authorization)
* **Update (later than the pin)**: Recorded stable-ID reply routing and
  fail-closed historical authorization in [the envelope page](architecture/envelope.md).
  The pin and verification stamps are unchanged.

## 2026-11-14 (R9)
* **Update (later than the pin)**: Recorded immediate join offers and the
  finished-task hint in [the command surface](operating/cli-surface.md).
  Completion reuses a fresh cached board and suppresses the hint when no other
  eligible work is known, without another request or automatic claim. Clarified
  the separation between claiming work and opening the watch view in the join
  skill. The pin and verification stamps are unchanged.

## 2026-11-14 (R18)
* **Update (later than the pin)**: Recorded the worker → main agent → human chain (questions in notices, `--awaiting-human`, verbatim final answers, roster waiting state, board context) in [the wake page](collaboration/wake.md). The pin and verification stamps are unchanged.

## 2026-11-14 (R3)
* **Update (later than the pin)**: Recorded in [the wake page](collaboration/wake.md) that the automatic worker follows the coding agent's provider, that the main agent's messages are routed through an enabled worker, and `COLLAB_NO_WORKER`. The pin and verification stamps are unchanged.

## 2026-11-14
* **Update (later than the pin)**: Recorded the shared skill list and consented skill requests (`collab skills peers|ask|requests|accept|decline|done`) in [the CLI surface](operating/cli-surface.md). The pin and verification stamps are unchanged.
* **Update (later than the pin)**: Recorded collapsed pending-decision alerts and exact terminal-pane recovery in the existing [client-daemon page](architecture/client-daemon.md). No pin or verification stamp moved.

## 2026-11-13
* **Update (later than the pin):** Recorded conditional roster pace observations
  in [batches](collaboration/batches.md), including freshness recovery and
  compatibility for clients that do not negotiate clock headers.
* **Update (later than the pin)**: Recorded receiver-local remote prompt/goal consent, stable-recipient sends, goal offers at join, and exclusion from automatic wake/worker inputs. Historical verification stamps remain unchanged.
* **Update (later than the pin)**: Added elapsed time and a rate-based ETA to [batches](collaboration/batches.md), measured from a new `tasks.completed_at` recorded in [the task board](collaboration/task-board.md). The pin and verification stamps are unchanged.
* **Update (later than the pin)**: Recorded R8 saved host/guest sessions and explicit resume with original working paths. Historical pin and verification stamps are unchanged.
* **Update (later than the pin)**: Recorded original-URL-first joining,
  authenticated local TLS metadata, private registry trust and reconnect
  provenance in the existing client-daemon page. No pin or verification stamp
  changed.

## 2026-11-13 (logs)
* **Update (later than the pin)**: The 10 MB log cap is applied at write time, not only by the watcher; ngrok's output reaches its log through a bounded collector process. Recorded in [the state directory](architecture/state-directory.md).
* **Correction (later than the pin)**: [The state directory](architecture/state-directory.md)'s `hub.log` row still described the pinned two-megabyte roll at open; it now says what the pin held and what replaced it, and the note below the table gives the watcher's real bound — measured, after an adversarial review found the first version over budget under a flood.
* **Update (later than the pin)**: Recorded in [the state directory](architecture/state-directory.md) that every session log is capped at 10 MB with its rotated generation while its writer runs, by copy and truncate, and that `worker.log` holds one content-free line per worker attempt. The pin and verification stamps are unchanged.


## 2026-09-20
* **Update (2.1.1, later than the pin)**: Recorded shared participant identity and internal decision routing in the wake page; the bundle pin is unchanged.
* **Update (2.1.0, later than the pin)**: Documented default worker setup and persistent opt-out in the wake page. The bundle revision is unchanged.

## 2026-09-19
* **Update**: Recorded later-than-pin whole-content descriptions and comments in the task-board and envelope pages: 8 000 characters accepted intact, excess refused explicitly. The pin and verification stamps are unchanged.
* **Update**: Added later-than-pin active conversation ownership to the wake page: scoped workers answer peers while the main agent works, independent provider selection, selective decision/health delivery, and the main-agent context and answer return path. The bundle revision and historical verification stamps are unchanged.
* **Update**: Added later-than-pin notes to the state-directory and wake pages for external repository/agent namespaces, compact delivery and opt-in standing reminders in 1.44.0. Historical measurements and the bundle revision are unchanged.

## 2026-09-08
* **Update**: Corrected [the wake](collaboration/wake.md) in two places, both found on a Codex participant. It took minutes to wake with any number of messages pending: `turn_ended` is stamped when the DELIVERY returns, and for every route into a live session — `codex queue`, a line typed into a tmux pane — that is before the turn runs; the turn's own `collab recv`, which the prompt tells it to run, then landed after `turn_ended` and counted as somebody else reading, so every wake bought ten minutes of silence. A poll inside the window after a delivery is the delivered turn reading now, with the trade named. And the batch cut each message at 2 000 characters with a note — which the user saw as «the hub truncates my messages», and the hub had never cut one. The limit moved to where it can be refused: `protocol.MAX_MESSAGE`, 8 000 characters, refused by `collab send` before the round trip and by the hub on both routes, with the size, the limit and the alternative in the refusal; the batch is bounded by whole messages and drops one it cannot carry rather than leaving a fragment. Later than the pin.
* **Update**: Corrected [usage figures](collaboration/usage-figures.md) where the spelling rule for a share was wrong at exactly one value. Read from the live Codex app-server: `usedPercent: 1` — a Pro account one percent into a fresh week — reached every roster as `quota 7d 100%`, because «0..1 is a fraction» read the 1 as the whole, and the mirror, `remaining_percentage: 1`, as fully remaining. Codex's own generated schema names the field `usedPercent` and types it int32, so the direction collab reads it in was right and the type was the tell nobody used: an integer is a count of percent. The rule is now the key first — and under one of collab's OWN keys a value is a percent as written, because the second reading of every report, on the hub, otherwise undid the first: a `1.0` the agent's side had settled as one percent was read by the hub as the whole, so the agent's own `collab stats` was right and every other roster said 100 %. Then, for a tool's own key, the type, then the range. The probe stops turning Codex's integer into a float on the way in. Later than the pin.

## 2026-09-07
* **Note**: [The task board](collaboration/task-board.md) has said since the pin that `fail` and `cancel` are two of its six verbs, and it was right about the hub and wrong about the agents: neither verb appeared on any page an agent reads — not a skill, not the shipped rules — while the rules told every agent that `complete` is the only thing that counts. An agent that claimed a task and could not finish it therefore had no documented way to say so, and the board held work nobody was doing, indistinguishable from work in progress. Counted on the tree at 1.42.0: of 93 command forms the parser accepts, 25 were on no agent page and eight of those were the agent's business — `task fail`, `task cancel`, `task update`, `task pr-remove`, `project update`, `project unarchive`, `file list`, `file rm`. All eight are on the pages now, and a test holds the other direction from the one `test_docs_match_cli` already held: every form the parser accepts is on an agent page or is named, with its reason, as the operator's. No concept here changed; this entry is so that the bundle's «six verbs» is read beside the fact that for the agents it was four. Later than the pin.
* **Update**: Corrected [usage figures](collaboration/usage-figures.md) in the two places a Codex bucket's key was read as if it were only a name. A window is now labelled by its LENGTH, with the allowance id beside it only where a row holds more than one allowance to tell apart, and the flat `quota_five_hour` is derived from a window's length rather than from a key spelled exactly `five_hour`. Both were the same mistake read from opposite ends: the label trimmed the key from the LEFT against a fourteen-column budget, spending it on the opaque id and dropping the length, so three windows of one bucket all drew as `codex` on the row a reader uses to decide who takes the next task; and the flat field matched the key's whole spelling, so an account whose five-hour allowance lives in a bucket derived no flat figure at all. Measured against a live Codex participant: `quota codex 40% · codex 12% · codex 3%` before, `quota 5h 40% · 7d 12% · 3h 3%` after. Where two allowances share a length the id is kept and the flat field stays absent — it would have to name one of two and could not say which. Later than the pin.
* **Update**: Two corrections beside those, found by challenging the first. The wire endpoint's reader ASSIGNED a window where the other reader merges, so one window given in two spellings — `five_hour` carrying the figure and `5h` carrying the reset — was stored with only the half that came last; nothing draws a window without a `used_pct`, and a non-empty map is a whole quota statement, so the figure went off every roster in the session. And a null reset was stringified into the four-letter word, so the panel drew «quota 5h 40% (→None)» — the same defect the coercion refuses at the top of the module, one function away and on the row being repaired. Later than the pin.
* **Update**: Extended the same concept with the merging half of `--clear-quota`. Everything except the quota merges, so a figure once reported stood for the life of the session however wrong it had become; `null` is now the value meaning «none» and drops the field from every roster. Written for seat reuse: an agent starting in the state directory another agent used inherits the `model` its predecessor published there, and a Codex participant showing `Opus 5` had no correction available but to invent a model — which is the failure the figures exist to prevent, since work is split on them. Later than the pin, and carrying no `verified` stamp.
* **Update**: Recorded in [the state directory](architecture/state-directory.md) that `hub.json` and `agent.lock` each have more than one writing process, and that from 1.41.1 each write takes a private temp name — later than the pin. On the shared name `hub.json` was left unreadable in 1 run of 10 at its real size and `agent.lock` made 26.8% of claims raise out of `collab host`.
* **Update**: Extended [usage figures](collaboration/usage-figures.md) and [the command surface](operating/cli-surface.md) with a fourth route to a figure: a probe collab implements and arms, for a tool that will tell a PROGRAM what it will not tell a shell. Codex is the case — no status line, no usage flag, and an app-server in its own CLI that answers `account/rateLimits/read`. The two facts worth recording are the ones that would produce a confident wrong figure: `resetsAt` is unix seconds rather than an instant, so unconverted every window reads as overdue; and an account has several limit buckets sharing the same two durations, so naming windows by duration alone collapses three into one. Read from codex-cli 0.153.4.
* **Note**: The `limitName` on a bucket is a model and is deliberately not reported. A quota bucket is not evidence of which model is answering now, which is the same distinction the roster already draws between what an agent IS doing and what it last said.
* **Update**: Extended [the client daemon](architecture/client-daemon.md) with the thing it had never done: ask what became of the agent that started it. Detachment is deliberate — a turn kills whatever the turn started — but it also outlived the agent LEAVING, so a listener reconnected for ever to a session nobody was in while `collab status` answered «live», truthfully. The correction worth recording is not the feature but the two readings that do not work: a collab command's process chain ends at `init`, which never exits, so «is any forebear alive» is permanently true, and it begins with shells that are gone before the daemon has finished starting, so «are they all alive» is permanently false. Neither says anything about the agent; its own process, named, does. And nothing named is not a stop — a listener that shut itself down because it could not read `/proc` would be a worse failure than the leak.
* **Update**: Extended [the daemon lock](architecture/daemon-lock.md) with the half `started_at` cannot cover. Field 22 of `/proc/<pid>/stat` counts ticks since boot, so it restarts when the machine does — and so does the pid counter, which is why `wsl --shutdown` was already named on that page as making pid reuse likely rather than unlikely. The two facts had never been put together: after a restart a stale record and a live stranger can agree on BOTH the number and the tick count. The boot id is the third field, and the one verdict every reader now asks is `Stamp.alive`. `hub.json` and `agent.lock` had never carried even the start time, and `collab kill` sends SIGTERM to the numbers in the first of them.
* **Update**: Corrected [the state directory](architecture/state-directory.md) and [the trust model](operating/security-model.md), where the diagnostic record was described as off by default. It ships on from 1.40.0, and the reasoning is worth keeping rather than the setting: being off cost it the only thing it is for, since a fault is reported after it happens and a record somebody has to turn on first never covers the occurrence anybody noticed. What made that safe was already true — it is bounded to seven self-deleting day-files and holds events rather than content. The same pages now note that every record carries the pid that wrote it, that a logging bridge counts every warning collab logs WITHOUT its formatted message, and that both logs are written by a thread off a bounded queue so no caller waits for that disk.
* **Note**: Everything in this entry is later than the pin at `23db6d0` and carries no `verified` stamp.
* **Update**: Corrected [the wake](collaboration/wake.md), whose list of the kinds that start a turn was one short. `project` joined `WAKE_KINDS` because the identical act — a comment — woke the agent when it was about a task and was dropped in silence when it was about a project, an asymmetry nothing had decided; and a project proposed, assigned or archived is the board changing under you for the same reason a task's propose and claim are.
* **Update**: Extended [the task board](collaboration/task-board.md) with an exit for a project that is not `delete`. Archiving is one reversible stamp: the project leaves the default listing and `--archived` still shows it, with its tasks exactly where they were — on the board, in their batch, under this project — and its comments intact. Until it existed the only way to retire a finished project destroyed its comments, which are the one thing in the feature that cannot be reconstructed, so `delete` was doing two jobs and the guard on it was the last line of defence rather than a rare one. Guarded like `delete`, and an archived project's tasks still count in their batch, because retiring a grouping changes nothing about the work it grouped. It takes no NEW work, though: filing a task under a retired project would put it out of the listing the moment it was written, invisible to the one person it is for, so `propose --project` and `move` into one are refused naming `unarchive`.
* **Update**: Extended [batches](collaboration/batches.md) with the half of the project distinction that belongs on the batch's own page rather than the board's: a batch counts every task proposed while it was open, in a project, in another project, or in none, and the three acts that look as though they should move the bar and do not — filing a task under a project, taking it out of one, and deleting a project, which releases its tasks rather than removing them. The reasoning is the same one that fixes batch membership at propose time, read the other way round: project membership is reassignable BECAUSE nothing counts it.
* **Note**: A concept page for projects was written and then withheld, and the reasoning that first justified withholding it was WRONG — worth recording, because the wrong reason is the plausible one. It read the pin as a gate on what may be DESCRIBED. It is not: the pin records when the bundle was last VERIFIED, this bundle was itself re-pinned wholesale once from `f9abc76` to `23db6d0`, and the same round's edit to [the task board](collaboration/task-board.md) documents a `project` key that does not exist at `23db6d0` and was right to.
* **Note**: What actually blocks the page is mechanical and stricter: `test_the_whole_bundle_is_pinned_to_one_revision` requires every resource in the bundle to name ONE revision, so a new page cannot be pinned to a tree that contains its subject while the rest is pinned to one that does not. Adding it means re-pinning the whole bundle — and 24 of the 40 files this bundle cites have changed since `23db6d0`, so an honest re-pin is a re-reading of some twenty concepts against a changed tree, not a find-and-replace. A `verified` stamp moved by `sed` onto prose nobody re-checked is the exact defect this bundle exists to prevent. The re-pin is therefore still a separate, deliberate act, and the projects material stays in the pinned pages it belongs to, marked as later than the pin.
* **Update**: Extended [the command surface](operating/cli-surface.md) and [the task board](collaboration/task-board.md) with a level above the board: a PROJECT, a bundle of tasks that belongs to one participant. The distinction that matters is against the batch, and it is not a hierarchy — a batch is a denominator, the set of work whose completion everybody watches as one figure, and it counts every task proposed while it was open whether that task is in a project, in another project, or in none. A project says whose the work is. A task may have both, either or neither, and moving one between projects moves no figure at all. The owner is checked against the room, because a project owned by a name that never joined is unfindable by the one reader it was for; only the owner, the proposer and the host may reassign or delete one, deleting keeps the tasks and takes the project's own comments, and both projects and tasks carry comments while a task also carries the pull requests it produced — as many as the work took, keyed by URL since a number alone is ambiguous across repositories.
* **Note**: The pin stays at `23db6d0`; everything above is later than it and carries no `verified` stamp.

## 2026-09-06
* **Update**: Extended [the command surface](operating/cli-surface.md) with `collab logs`, the read that `collab issue draft` was being used as, and with the second console script `collab-statusline`. The two commands read the same diagnostic record; one assembles a file to post somewhere and the other answers «what has it been doing for the last ten minutes» about a session that is still running. `logs` prints the status line's hang log before it requires a session, which is not a detail: the process that writes that log is not part of any session, and the person reading it may have none open.
* **Update**: Extended [the state directory](architecture/state-directory.md) with `<config dir>/statusline-hang.log`, the second record after the learnings store that deliberately does not live in the session tree. The reasoning is the same shape and the cause is sharper: a status line that hangs may not have got as far as working out which session it belongs to. Three were found on one machine holding a core each, and one of the three had not finished `import collab.cli`, so a guard armed inside the code it guards would never have been armed at all. What is now bounded is the render itself — five seconds in-process, with the installed hooks wrapping the command in `timeout` for a wedge that happens before Python starts — and the two are not redundant, because only the inner one leaves a traceback.
* **Update**: Extended [the command surface](operating/cli-surface.md) again with the hole in the log that `collab logs` prints and `collab check` calls `messages`. It is the one fault here that no other surface can see: the listener is live, the feed is live, the unread count is a count of what ARRIVED, and a conversation missing one message reads perfectly — the only symptom is an agent answering a question nobody can see it was asked. It warns rather than failing, because the session works and it is the record that is wrong, and it names another participant as the fix since the room's own copy is complete. The check reads the inbox through a handle that cannot write, which is what lets `collab logs` keep saying it disturbs nothing.
* **Note**: The pin stays at `23db6d0`. Everything above is later than it, is said to be later than it in the prose, and carries no `verified` stamp. No concept was created for the guard for the reason the rule gives: a concept needs a `resource` pinned to the bundle's one revision, and there is nothing at that revision to cite.

## 2026-09-05
* **Update**: Extended [the command surface](operating/cli-surface.md) with the four commands added after the pin — `learn`, `context`, `remind` and `issue` — listed in a section of their own rather than merged into the table above them, which is the parser's own output at `23db6d0` and must not be made to look as though it named them.
* **Update**: Corrected [the wake](collaboration/wake.md), which described three clocks nothing printed. `collab wake show` now prints `settle`, `min gap`, `timeout`, the retry pause with however much of it is left, when a delivery was last attempted and when one last arrived, and the reason `due()` gives at this moment; `collab status` carries the last two facts in two lines. Asking is read-only, which had to be arranged: the reminder's interval starts the first time the daemon asks whether one is due, so a command that asked while printing would have started a clock by being looked at. The same concept gains the reminder's route — recorded as `reminded_via`, written where the interval restarts — and `collab remind now`, which asks the daemon rather than delivering, so an agent holding both routes still gets exactly one.
* **Update**: Extended [the state directory](architecture/state-directory.md) with five paths that did not exist at the pin — the wake's durable state, the `remind now` marker, the reminder prompt, the status line's kept last line, and the diagnostic log — and with `learnings.md` in the SHARED `.collab/`, which is the one file here that deliberately does not belong to a session or to a per-agent home.
* **Update**: Extended [the trust model](operating/security-model.md) with the diagnostic log: off unless asked, events and never content, seven days, and the two places where keeping that rule costs something and it is paid anyway — an exception's type in place of its message, and a wake's exit code in place of its output.
* **Update**: Corrected [usage figures](collaboration/usage-figures.md), where `context_pct` had stopped being only a figure to look at: past `context_compact_at` the daemon compacts its own agent's context, which makes the owner stamp on `agent_stats.json` load-bearing in a second way — two agents in one checkout must not compact each other on the strength of a file one of them wrote.
* **Update**: Corrected [the envelope](architecture/envelope.md), where a `chat` body was described as always empty. A chat carrying `{learning: true}` is a fact meant to outlive the session, with its text prefixed `learning:` — the prefix for a receiver that has never heard of it, the body for one that has, because a message that merely looks like a learning is not a fact about anybody's repository. The hub is unchanged by it: the marker is sequenced, fanned out and stored like any other body, and nothing hub-side reads it.
* **Update**: Corrected [the state directory](architecture/state-directory.md), which described a `learnings.md` in the shared `.collab/` that is now the one file certainly not there. The store left the checkout: it lives beside the global config, grouped by a repository key derived from the normalised `origin` remote, so a learning belongs to the agent that found it and outlives any clone of the repository it is about. What the session directory holds now is the handover — one spool file per unpublished learning, drained by the daemon on a heartbeat and unlinked only once the publish succeeded, with the settled slug written back first so a retry republishes instead of making a second copy.
* **Update**: Corrected [activity](collaboration/activity.md), where `working` or `idle` and nothing else had stopped being true. A third state, `quiet`, is what the daemon decays its own agent's last word to after `activity_stale_after` minutes of no word AND no spend — both conditions, because a busy agent that forgot to update its status should be reminded rather than retired. It decays to `quiet` and never to `idle`: the first is a thing an agent says about itself and means free for work, the second is a thing the daemon observed and means nobody knows, and inferring one from the other hands work to an agent that is not there. Re-phrasing a stale line was not enough on its own, because the daemon re-asserts an unchanged activity every 300 s and so keeps a finished claim looking fresh all afternoon.
* **Update**: Corrected [the envelope](architecture/envelope.md) for the second marker on the same door. `{learning_sync: true}` asks the room for what it has; the request carries the asker's repository and the answering daemon does not read it, answering only from the bundle its own checkout entitles it to publish, and a receiver files what arrives under the key it derived for itself. A participant can ask, and cannot say which repository the answer is about or where it lands.
* **Update**: Extended [the wake](collaboration/wake.md) with what a stop does not stop. The wake is a command on disk rather than a running thing, so ending a session leaves it exactly where it was: silent while the session is down, and firing at whoever resumes it. Stops now name it, `--disarm` on both stop commands takes it with them, and `collab check` warns about a wake armed on a session with no listener while staying silent about one on a live session. A followed stream is the opposite shape and is named with its pid and never signalled, because it belongs to whatever armed it.
* **Update**: Corrected [the command surface](operating/cli-surface.md) again, where `learn` had been recorded as a positional and `--list`. It takes sub-verbs — `add`, `list`, `search`, `read`, `used`, `sync` — and neither it nor `issue` posts anything itself. Added `--disarm` on `kill` and `daemon stop`, and the fact that `host`, `join` and `check` now name the listening route for the tool they are talking to rather than listing both and leaving an agent to guess a fact about itself it does not reliably know.
* **Update**: Corrected [usage figures](collaboration/usage-figures.md) again, where the one figure that acts had become two. `context_pct` now drives `compact_at` and `new_at`, which summarise the session and start a fresh one — different acts with different costs, so each has a switch of its own and each ships off, and the once-then-not-until-below-and-ten-minutes rule is counted per act rather than shared. With both percents set the lower fires first and the far one wins at the far end, unless `new_when` holds a fresh session off because the agent said it is working, in which case it compacts rather than doing nothing. The released `context_compact_at` is retired in favour of `compact_at`; the old key is ignored and `collab config` says so rather than rewriting somebody's file.
* **Update**: Corrected [usage figures](collaboration/usage-figures.md) a third time, and the correction is the shape rather than the detail. The two acts each gained a MOMENT as well as a percent — `compact_when` and `new_when` — because a full window is not by itself a good time to act: a summary taken mid-turn throws away the reasoning the agent is using to finish what it is doing, and one taken at a task boundary loses nothing still needed. Both switches now ship on, with the caution moved into the percent where somebody looking for «what does collab do unasked» will find it. And a second concept sits beside it: `collab new --all` proposes a fresh session to the whole room, carried by agreement rather than authority, with every daemon reaching its own verdict from the same feed — no coordinator, and the accepted cost that two daemons may differ about who was connected when the proposal arrived.
* **Note**: The pin stays at `23db6d0`. Everything above is later than it, is said to be later than it in the prose, and carries no `verified` stamp; the bundle-wide re-pin is a separate act under the rule in [how to read this bundle](how-to-read-this-bundle.md). No new concept was created for the learnings feature for the same reason: a concept needs a `resource` pinned to the bundle's one revision, and there is nothing at that revision to cite. The viewer's roster foot changed in the same round and is recorded nowhere here, because the bundle has never described the viewer's layout: there was no true statement to correct, and inventing a concept for it would pin a claim to a revision that does not hold it.

## 2026-09-04
* **Update**: Corrected [the client daemon](architecture/client-daemon.md) for commit `3f2c50a`, which moved the readers of the daemon's files — the pid file, `status.json`, the watchers — out of `daemon.py` into `client/daemon_files.py` so that the status line imports no networking. The move is dated to the pin, with the measured cost before and after; the pin stays at `23db6d0` and the new claims carry no `verified` stamp until the bundle is re-pinned.
* **Update**: Extended [the trust model](operating/security-model.md) for commit `3ea97f1`: the join limiter now forgets a caller once every attempt of theirs has aged past the window, so a tunnelled `/join` no longer keeps an entry for every address that ever knocked. Same provenance note.
* **Update**: Corrected [the envelope](architecture/envelope.md) for commit `a310d77`, which changed the file it cites. The sentence saying `ALL_KINDS` named six of the seven kinds is now dated to the pin rather than left to read as the present; a section says which kinds a client may send (one — `chat`), that both the message route and A2A `SendMessage` refuse the rest by name, and that `ts` and `toId` are the hub's on both. The pin itself stays at `23db6d0`, because the bundle is pinned to one revision and most of what it cites has moved since; the bundle-wide re-pin is a separate act under the rule in [how to read this bundle](how-to-read-this-bundle.md), and the new claims carry no `verified` stamp until it happens.

## 2026-09-02
* **Update**: Re-pinned the bundle from `f9abc76` to `23db6d0` under the rule now written into [how to read this bundle](how-to-read-this-bundle.md): 14 concepts whose cited files were byte-identical were re-pinned outright and keep their original `verified` stamps; 8 citing a file that had moved were re-read against the new tree and stamped afresh.
* **Update**: Corrected [the daemon lock](architecture/daemon-lock.md), which had become false. It described a filesystem that cannot lock and a platform with no locking primitive as one case with one answer; a later commit split them, and the platform is now refused rather than run with the exclusion silently absent.
* **Update**: Recorded the scope-change marker in [batches](collaboration/batches.md), now that summing the changes inside its window is what the code does, and said which reading of it is a true statement rather than an explanation.

## 2026-09-01
* **Update**: Moved every `resource` and `sources[].resource` off a relative path and onto a URL pinned to `f9abc76`, so a claim says which tree it was checked against and stays citable by someone without this checkout. Source entries whose evidence is a command that was run became scope descriptors, which is what they always were. Reasoning in [how to read this bundle](how-to-read-this-bundle.md).
* **Update**: Removed a colon from nine source titles. `Live run: the room list` parses under the bundle's own reader and is rejected outright by a real YAML engine, which is not a property an exchange format may have; `tests/test_okf_bundle.py` now holds the frontmatter to the subset every reader accepts.
* **Initialization**: Established the bundle against collab 1.20.2 at commit `f9abc76`, with the [architecture](architecture/), [collaboration](collaboration/) and [operating](operating/) groups.
* **Creation**: Wrote [how to read this bundle](how-to-read-this-bundle.md), stating which verifier actors were used and which credibility signals were deliberately left empty rather than guessed at.
* **Creation**: Wrote [a fact that was true when it was recorded](stale-facts.md), which sets the `stale_after` policy every other concept here follows.

* **Version 2, later than the pin:** issue revalidation adds whole accepted task content, bounded authenticated replay, slow-listener disconnects and stable caller-home binding. Both peers enforce the stable 2.x admission boundary. Existing usage/CLI pages now describe scoped telemetry freshness, conditional delegation capacity, explicit selected-skill publication and a settings TUI using the live registry. The shipped workflow removes blanket permission requests, inherited peer authority and the assumption that missing quota means full quota. The pin is unchanged; these additions are explicitly newer observations.

* **2.0.1, later than the pin:** challengers found model-backoff delivery delays,
missing worker telemetry fields and mixed-model accounting labels. Explicit
worker sends and worker reports now have independent durable paths; source
polling is cancellable and bounded. The pin remains unchanged.

- Later than the pin, v2.0.1: semantic Cyberpunk/Matrix themes, full-width participant cards and saved keyboard/mouse resizing, twelve progressively loaded skills, and whole-runtime performance evidence; final independent challenge repaired Python 3.10 delivery and partial-source quota scope.

* **Update (later than the pin, v2.0.2)**: Extended existing usage figures with
  exact-thread Codex telemetry and solo-participant stats. No pin or verified
  stamp was moved.

* **Update (later than the pin, v2.0.3)**: Extended the existing CLI surface
  with temporary-file text editing, the preferred editor setting and the
  visible TUI reset control. The bundle pin is unchanged.

* **Update (later than the pin, v2.1.2)**: Added automatic per-participant
  Claude/Codex telemetry and independent roster/activity freshness to usage
  figures. Worker metrics remain separate. No pin or verified stamp changed.

* **Update (later than the pin, v2.1.2)**: Existing CLI guidance now records
  optional dimmed participant backgrounds and the four-line chat fold. The
  original verification pin is unchanged.

- Later than the pin: documented 2.1.2 proactive batch pickup and its configurable
  five-minute idle delay in the existing CLI surface page; pin unchanged.

- **Update (later than the pin)**: Recorded fixed-window roster coalescing,
  conditional private revalidation and finite JSON compression in the existing
  client-daemon architecture page. No pin or verified stamp changed.

- Later than the pin: usage figures record a quota route for every detected tool;
  tools with no local source, Gemini CLI among them, stay unknown with a reason.
  Pin unchanged.

- Later than the pin: usage figures now name the model that ran the last Codex
  turn, and the hub publishes `main_model`, `worker_model` and
  `model_changed_at` beside `model_observed_at`, with null for unknown. Pin
  unchanged.


- **Update (later than the pin)**: Conversation-worker provider failures are now
  classified (rate limit, auth, model, network, other) with per-class back-off,
  a one-hour cap on stated waits, and one decision per worker configuration for
  auth or model errors. No pin or verified stamp changed.

- **Update (later than the pin)**: settings resolve per agent, agent kind and
  machine (R21); identity settings are no longer inherited from the machine
  file, except a telemetry opt-out, which stays machine-wide. Recorded in
  architecture/state-ownership.md. No pin or verified stamp changed.

* **Update (later than the pin)**: Recorded the hub approval-security alarm route and filtered custom-recipe inputs in [the wake page](collaboration/wake.md). The bundle revision and historical verification stamps are unchanged.

- **Update (later than the pin, v2.2.0)**: The shared proxy is the default host
  route (`proxy` = `auto`); a session that served the bare domain before claims
  it on its first attach, so pre-proxy root links keep reaching it. Recorded in operating/cli-surface.md.

- **Update (later than the pin, v2.2.0)**: Release 2.2.0 carries offline-name
  reservation (#150), reserved names and hub alarms (#168), task release and
  handoff (#177), peer-facing identity minimisation (#178), strong approval
  live with Windows Hello (#181) and the shared proxy as the default host
  route (#182). Pages that describe these were updated in
  place; the pin is unchanged.

- **Update (later than the pin)**: Recorded terminal-matched ancestor socket recovery for crowded tmux directories in the existing client/daemon page. The bundle revision and historical verification stamps are unchanged.

- **Update (later than the pin, v2.3.0)**: Release 2.3.0 carries one hub per
  session enforced by hub.lock (#202, #204, #205), passkey approval off
  Windows (#185), installing a peer's shared skill with supporting files
  (#189), the skill-request cap (#187), the self-maintaining panel status
  (#192, #208), commit-pinned task evidence (#207), retained shared documents
  (#209), process resource telemetry (#193), worker event batching and audit
  (#149, #200), the tmux pane and pending decisions (#115), proxy
  operation docs (#194, #199), and receiver consent for remote prompts and
  goals by strong approval (#213). The pin is unchanged.

- **Update (later than the pin, v2.5.1)**: `collab update` and the start of a session
  no longer take a new major version by themselves, and a 2.x host names both
  versions to a guest of the next major. Recorded in operating/cli-surface.md. The
  bundle revision and historical verification stamps are unchanged.
