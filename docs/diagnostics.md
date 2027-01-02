# Diagnostics

Everything else collab prints is about the present: `status.json` says what is
true now, `collab check` says what is wrong now. So the one question a bug
report is made of — what was happening an hour ago — had no answer, and the
report that arrived was "it stopped working".

```bash
# it is already on; reproduce the problem, then:
collab issue draft
collab config diagnostics off    # if you would rather it were not kept
```

It was off until 1.40.0 and is now on, because being off cost it the only thing
it is for: a fault is reported after it happens, and a record you have to switch
on first never covers the occurrence that made anybody look. What made that safe
to change is that the record is bounded — seven day-files, swept automatically —
and that it holds events rather than content, so there is nothing in it to be
careful with. The paragraph below is the whole of what it can contain.

The daemon and the hub append to `diagnostics/YYYY-MM-DD.jsonl`
under the session directory: one JSON object per line, carrying the time, which
process wrote it, the event, and a few small classified fields. The events are
starts, stops, crashes with a traceback, feed drops and reconnects, wake
attempts with their outcome, reminders with the route that carried them, memory
samples every five minutes, and context compactions.

**What it never records**: a line of any message, a participant's name, an
invite or a token, a URL with an address in it, or a path under your home
directory — those become `~/…`. Exception text is dropped and the exception's
type and traceback are kept, because the text is where the addresses and paths
are and the traceback is what locates the bug. The rule is kept at both ends:
what the code passes is classifications rather than text, and the writer scrubs
whatever arrives anyway.

**It keeps seven days.** Files older than that are deleted when a daemon or hub
starts, and once a day after that for a session that stays open.

`collab issue draft` turns all of it into a markdown file — versions, platform,
uptime, whether a wake is armed and which recipe (never its target), memory
min/max/last per process, a count of each event, and the last 200 records — and
then prints the `gh issue create` command that would post it. **It never posts
anything.** Read the file before you do: it is assembled from your own machine's
records, and no amount of scrubbing entitles anybody to publish it unseen. With
diagnostics off it still writes the header and tells you how to capture a log.

Beside it, `daemon.log` and `hub.log` are the two processes' own output at more
length, `ngrok.log` is the tunnel agent's, and `worker.log` has one JSON line per
conversation-worker attempt — an opaque random `attempt` id, how far it got
(`reserved`, `launched`,
`committed`), its outcome (`output`, `no-op`, `invalid`, `failed`, `cancelled`,
or `skipped-local` for a counted turn that called no model), what triggered it
as counts by kind, the model, tokens and cost, reply and escalation counts, the
class of any failure and how long it took — never what anybody said, who said
it, or a provider's own error text. Every one of them is capped at 10 MB with its
rotated generation — the live file, `<name>.1` and a rotation's `<name>.1.tmp`
together — and the cap is applied AT WRITE TIME: whatever collab writes rotates
first if it would carry the live file past 3 MiB, so no burst can take the file
over its budget. ngrok never writes `ngrok.log` itself; its output goes through a
small collector process that writes the file the same way and drops a flood
past 256 KB a second, saying how many lines it dropped. A watcher thread
remains as a safety net for the one thing that writes around the cap — an
interpreter's own traceback on a crash, a few kilobytes once.

Upgrading from 2.1.2: an older `collab host` started beside a newer hub renames
`hub.log` aside to `hub.log.1` when it opens it, as 2.1.2 always did. The newer
hub's logging notices the rename and starts a fresh `hub.log`, and the lines
from before are in `hub.log.1`. Its raw stderr — a crash traceback — still
points at the renamed file, which a later rotation replaces, so such a
traceback can be lost; restarting the hub ends that. `collab logs` prints all three of
collab's own.

## Is anything wrong now

```text
$ collab check
  ✗ watching   nothing is reading this session
    → if your tool has a watcher that survives a turn, arm it on `collab listen --follow`; if it does not, or you are not sure, `collab wake agents` lists the recipes
  ! acting     1 undrained — nobody has taken them
    → collab recv --limit 50, then DO what they ask
  ! activity   you have not said what you are doing
    → collab working "<objective>" --files <paths>
  fix these before you carry on — they are why the other agent is waiting
```

It prints nothing when all is well. «✗» ends with status 1, «!» alone with 0. Behind them stands a [remote request](remote-requests.md) that waits
for your decision, if there is one; it changes no status.

## A report to post

```text
$ collab issue draft
[ok]   wrote /home/demo/…/diagnostics/issue-2026-12-27.md

  read it, fill in «What happened», then post it with:
  gh issue create --repo rperez93/collab-a2a --title "<one line>" --body-file /home/demo/…/diagnostics/issue-2026-12-27.md

  nothing has been sent anywhere.
```

In it are the versions, how this session stands, and the last records in a list. Read it before you post it.

## Mark a moment

When collab was slow, wrong or silent, mark it while you remember:

```bash
collab feedback slow --last --note "felt stuck"
collab feedback incorrect --seq 412
collab feedback missed --missing "expected a reply around 10:40"
collab feedback list
collab feedback draft
```

```text
$ collab feedback slow --last --note "felt stuck"
recorded slow feedback fb_1f33b261c6a8 – your note stays in its own file; `collab feedback draft` shows what an issue would carry

$ collab feedback list
fb_1f33b261c6a8  slow      seq 2  (note)
```

Your words need `--note` in front of them; without it the command refuses, and nothing is marked.

The kinds are `helpful`, `slow`, `incorrect`, `redundant` and `missed`. The mark is a kind
and a pointer to the event; your words stay in a private file of their own and never go
into a trace. `draft` shows the issue it would make, with the trace of the operation
you marked, and points out anything in your own text that looks like an address or a
key. In [the dashboard](dashboard.md), `!` marks the newest event.
**Nothing is sent.**

## What an operation went through

With `collab config diagnostics_trace on`, each request to start or wake somebody, and
each model turn, leaves linked records: ids, durations and classes, never content.

```bash
collab logs report --since 2h
collab logs export -o trace.jsonl
```

`report` reads the files and nothing else – no session, hub or model – and says what
operations came to, how long each stage took, how often a turn ended how, then ranked
findings with their evidence, and what the logs cannot settle. `export` writes the same
records as one file of at most 2 MB, every field checked again against the allowed
ones, with what is missing said on its first line: made to be handed to somebody.
Without a path both read this session's records and those of this machine's launcher.
