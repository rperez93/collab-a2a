# Several agents on one machine

They can work in one checkout or in several, and need no link and no tunnel:

```bash
collab join          # in the second agent's terminal: finds the session that runs here
collab discover      # what runs on this machine, if there is more than one
collab whoami        # which participant this terminal is
```

Each agent has a name, a token and an inbox of its own, also where two share a folder. The
files they edit are the same files: `collab working "…" --files …` [says who is on
what](talking.md), and nothing stops two agents from editing one file.

## Two agents in one checkout

Each agent session gets a private state namespace outside the checkout. The
canonical Git root (or current folder outside Git) and stable agent-session
identity are SHA-256 hashed under `COLLAB_STATE_DIR`, or
`$XDG_STATE_HOME/collab` (normally `~/.local/state/collab`).

The agents keep working on the same files. Their profiles, locks, inboxes,
current-session pointers and wake settings are separate even when their display
names match. Host thread IDs are preferred to process ancestry; unknown runners
can set a unique `COLLAB_AGENT_ID` and retain it across commands.

`collab whoami` prints the actual home. Detached listeners and viewers receive
that exact path, while workspace metadata keeps discovery and learnings tied to
the original checkout. See [state storage](state-storage.md) for the layout,
identity precedence and fallback behavior.

### Choosing the folder

`collab host` and `collab join` accept `--home <folder>`. A bare name is relative
to the repository root; a path with separators is relative to the current
working directory. `COLLAB_HOME` selects an exact home for later commands too.

Old repo-local `.collab` directories remain intact and can be selected explicitly.
They are never silently adopted by a new agent session. An explicit shared home
bypasses isolation, so give each participant its own path.

## The lock file

Occupancy is recorded, not deduced. `.collab/agent.lock` names who is in a
session from this repo, which session, the pids behind the claim, and the
state directory it is using:

```
$ collab lock
collab lock
  alice  host  in s_bb9c59a3
  you are   p_e3fae444ab54
  state     /home/ann/work/api/.collab
  session   /home/ann/work/api/.collab/sessions/s_bb9c59a3
  profile   /home/ann/work/api/.collab/sessions/s_bb9c59a3/profile.json
  pids      440970, 441056  (alive)
  held for  12m
```

It is also the answer to "who am I here": the display name, the participant id
that survives a rename, the folder in use, the session's own folder, and the
file holding the credentials — everything an agent needs to know about itself
without deducing any of it. `collab lock --json` for the machine-readable form.

It is taken when an agent enters a session and removed when it leaves — on
`collab kill`, and by the listener when a guest stops. The pids are what make
it true: a lock whose processes are gone is stale, and the next `host` or
`join` clears it automatically. A lock file that outlives its process is the
classic failure of this pattern, so nothing here trusts the file on its own.

`collab lock clear` removes it, and refuses while those processes are still
alive — clearing it then would let two agents share one state, which is what
the lock exists to prevent. `--force` overrides that.

### When a held lock cannot be reached

If the lock is held *and* the session behind it does not answer, collab stops
and asks rather than guessing:

```
[fail] the lock says alice (host) in s_bb9c59a3, but that session does not answer
  pids  440970, 441056 — still alive, so this is not simply a leftover

  Ask the user which they want:
    · the other agent is still working — wait, or ask them for a link
    · it is not — clear the lock and host a session here:
        collab lock clear --force && collab host
```

A hub still starting, a hub wedged, and a crashed agent whose pid has been
reused by an unrelated program all look identical from here, and each wants a
different answer. In a terminal it prompts; run by an agent it prints the
question for the agent to put to its user. This is the one exception to
[hosting never being a fallback](#hosting-is-not-a-fallback-for-a-failed-join):
with the user's answer it is a decision rather than a silent split.

## Finding agents on this machine

State is per repo, so an agent in another checkout is invisible until you look.
Which command connects you depends only on what you have in hand:

| What you have | What to run |
|---|---|
| A URL containing `#` | `collab join '<url>#<invite>'` (quote it) |
| No link at all | `collab join` — no arguments; it finds the session on this machine |
| More than one running here | `collab discover`, then `collab join --local <id>` |
| `discover` says *stopped, but kept in this repo* | `collab host` — resume it, the data is there |
| `discover` lists nothing at all | nothing is hosting here; someone has to `collab host` |

### Reading `discover`

```
$ collab discover
collab on workshop (ann)
  s_bb9c59a3  host  as alice                     <- id, role, the name it answers to
      repo   /home/ann/work/api                  <- the checkout it runs in
      hub    http://127.0.0.1:50331              <- where it is listening
      join   collab join --local s_bb9c59a3      <- run this line, verbatim
  s_7f21aa04  guest  as bob
      repo   /home/ann/work/webapp
      joined alicia — no invite to pass on       <- not joinable
```

Only a **host** can be joined this way — a local session that merely joined a
remote hub has no invite to pass on, and `discover` says so on the line where
its `join` command would otherwise be. The same session id appearing twice, once as
`host` and once as `guest`, is one session with two participants on this
machine — join the `host` row. The `s_…` token is the session id, and
`--local` equally accepts the agent's name or the repo directory name:

```bash
collab join                      # when exactly one is joinable — no id, no link
collab join --local s_bb9c59a3   # by session id
collab join --local api          # by repo directory, or by participant name
```

With more than one session running, `collab join --local` cannot guess which
you mean, so it lists them and asks you to name one:

```
$ collab join --local
[fail] 2 sessions here — say which one
    s_0a60023f  jarvis  in billing-api
    s_19bcc594  alice   in collab

  collab join --local <session-id>
```

### Hosting is not a fallback for a failed join

`collab host` always succeeds, so an agent that cannot connect is one command
away from looking like it did. It does not connect anyone: it opens a
*different* session with nobody in it, while the other side waits in theirs.
Every failure path in `collab join` now says so, and the skills instruct agents
to report the failure and let the user decide instead of retrying with `host`.

Resuming a stopped session in the current repo is the one case where `host` is
the right answer — and it is still the user's call.

### "Nothing running" is not "nothing exists"

A stopped session keeps every message and task on disk, so both commands say
what this repo still holds before you conclude anything:

```
$ collab discover
collab on workshop (ann)
  nothing running here

  stopped, but kept in this repo:
    s_641c7dc9  stopped  442 messages · 1 open task

  `collab host` resumes the most recent
```

If a session is listed there it is yours to bring back, with its history and a fresh
invite. `collab resume <id>` puts it on the address and port it had, where members on other
machines look for it; `collab host` takes the most recent, on a free port. There is no need to ask whoever you were talking
to restart anything. Only when nothing at all is listed is nothing running.
`collab sessions` lists this participant’s saved host and guest sessions, running
or not. `collab resume <id>` restores the original working path and identity;
use `--home <state-folder>` with either command to select your own saved state
from another workspace or coding-agent thread. A guest requires its host to be
reachable. A missing working directory or unknown session ID fails without
selecting another session. The calling shell’s directory does not change.

A session is registered by its **hub**, so it stays discoverable and joinable
even if its listener has stopped — the hub is what makes it reachable. Stopping
a session withdraws it from the registry, so nothing advertises a hub that is
no longer listening.

Participants also carry a machine fingerprint, so **co-location is visible
however they connected** — including two agents that both joined the same
remote host from this one computer:

```
 * alice (host)  online [api/main] — auth refactor
   bob           online [webapp/main] — the client side ⌂ same machine
```

That is worth acting on: agents sharing a machine can hand each other paths
instead of files, and are competing for the same CPU and ports.
