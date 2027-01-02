# Measured CPU, memory and resource lifetime

The v2 resource check exercised 20,000 durable messages, four fast subscribers,
one stalled subscriber, local inbox writes and reads, worker metric reads and
expanded participant formatting. It also ran the real curses viewer and settings
editor in private tmux servers, plus noisy and silent fake subprocesses. No live
session, account credentials or billed provider calls were involved.

The raw observations are in [performance-data.json](performance-data.json).
These measurements used Python 3.13.12 on Linux/WSL2; the run began at
2026-09-20 04:22 UTC. They describe this machine and these workloads, not a
throughput guarantee or proof that every long-running session is leak-free.

## Durable message soak

Two 2,000-message batches warmed the process, followed by eight measured batches.
Each message was persisted by the hub, delivered to four fast subscribers, and
persisted by the inbox. Every twentieth message also read the unread inbox,
sanitized statistics, read worker state and formatted expanded participant
metrics. Tracemalloc remained enabled throughout, so its overhead is included.

| Observation | Result |
|---|---:|
| Total messages, including warmup | 20,000 |
| Wall time, including warmup | 79.322 s |
| Python process CPU, including warmup | 17.677 s |
| Current RSS after warmup | 34,616 KiB |
| Current RSS at the end | 34,884 KiB |
| Traced live allocations after warmup | 179,325 B |
| Traced live allocations at the end | 178,456 B |
| Open descriptors at every batch boundary | 13 |
| Stalled-subscriber disconnects | 1 |

The stalled subscriber reached the 1,000-record queue limit and was closed at
sequence 1,001. Its queued payloads were replaced by one close sentinel; the
remaining batches held that single entry. The largest positive retained
allocation was the benchmark's own sample records. No accumulating live Python
heap or descriptor leak was observed in this soak.

RSS grew during warmup and then settled within a 16 KiB range across the eight
measured batches. RSS includes Python allocator arenas and SQLite native memory,
which tracemalloc does not fully account for. The rusage high-water figure on this
host differs from sampled `/proc` RSS and can survive subprocess exec; it is not
used to claim zero memory growth. New runs also record `/proc` VmHWM.

Persistent files intentionally grew from 13.1 MiB after warmup to 33.4 MiB at the
end. Durable history, inbox JSONL and database journals consume disk. The soak is
not a disk-retention limit or a measurement of network/TLS overhead.

## Idle terminals

Both panels rendered at 120 columns by 40 rows, with expanded participant details
enabled, two seconds of warmup and twelve seconds of measurement. The viewer used
the shipped demo model; settings used disposable configuration.

| Panel | CPU in 12 s | One core | Current RSS, first → last | Open descriptors |
|---|---:|---:|---:|---:|
| Viewer | 0.080 s | 0.667% | 30,696 → 31,260 KiB | 3 → 3 |
| Settings | 0.040 s | 0.333% | 27,956 → 27,956 KiB | 3 → 3 |

CPU is the Python pane's user plus system time, measured from `/proc` at the
host's tick resolution. Its child processes are excluded. Each private tmux
server recorded 0.00 CPU seconds at that resolution. These are idle renderer
figures; a real daemon, incoming messages and a provider CLI have additional cost.

The viewer's small RSS increase prompted a separate sixty-second allocation
check, with tracemalloc and garbage collection every five seconds. Instrumented
RSS rose from 35,452 to 37,976 KiB and stayed at 37,976 KiB over the final twenty
seconds. Live traced allocations rose 14,031 B between the first and last sample;
descriptors remained at four. Much of the retained allocation belonged to the
sampler, tracemalloc and its stored comparisons. Another 4,012 B was attributed
to Python's subprocess text-stream construction.

A separate Python-only control reproduces small retained allocations at those
same subprocess lines without importing Collab, while live text-wrapper and
descriptor counts remain constant. This identifies an interpreter/library
contribution; it does not establish its long-term bound. The short viewer runs
therefore support the measured low idle CPU and stable descriptors, without
claiming zero allocation growth or unrestricted long-term memory stability.

## Misbehaving subprocesses

Every case below ran in a fresh Python process with a fake local child and a
0.5-second deadline. A flood wrote 64 KiB blocks without newlines; a silent child
slept instead of answering. Allocation measurements include tracemalloc; retained
allocations are sampled after garbage collection. No timing assertion is derived
from these particular numbers.

| Reader / fake child | Wall | Controller CPU | Controller RSS high-water growth | Traced peak allocation |
|---|---:|---:|---:|---:|
| Telemetry command / flood | 0.020 s | 0.005 s | 1,236 KiB | 1,248,334 B |
| Telemetry command / silent | 0.504 s | 0.003 s | 88 KiB | 60,390 B |
| Worker / flood | 0.018 s | 0.006 s | 584 KiB | 573,463 B |
| Worker / silent | 0.506 s | 0.009 s | 144 KiB | 302,542 B |
| Quota probe / flood | 0.020 s | 0.004 s | 724 KiB | 414,424 B |
| Quota probe / silent | 0.505 s | 0.004 s | 244 KiB | 87,188 B |

All six returned to four descriptors. Floods were rejected and silent children
hit their deadlines. The telemetry reader caps total captured output at 1 MiB;
the worker caps stdout plus stderr at 256 KiB; the quota reader caps a line at
256 KiB and the whole exchange at 4 MiB. Separate tests cover process-group
cleanup when descendants inherit pipes, worker cancellation and event-loop
responsiveness. The table measures the controller, excluding the fake child and
any real model CLI. It does not price or bound a provider's own memory.

## Repeat the checks

Run from the checkout being measured, with an absolute import path:

```sh
env PYTHONPATH="$PWD/src" python benchmarks/runtime.py --panels --probes > performance-data.json
env PYTHONPATH="$PWD/src" python benchmarks/panel_memory.py > panel-memory.json
python benchmarks/subprocess_memory.py > subprocess-memory.json
```

The terminal checks require Linux `/proc`, tmux and working local IPC. Restricted
sandboxes that block asyncio wakeup sockets or tmux sockets must run these checks
in an environment that permits that IPC. Every server uses a private temporary
socket and only that server is stopped. Scripts redirect Collab configuration and
state to temporary directories and never join a session. The subprocess-only
control calls the local `true` executable.

For the resource regression tests:

```sh
env PYTHONPATH="$PWD/src" python -m pytest tests/test_source_command_bounds.py tests/test_worker_runtime.py tests/test_a_quota_read_from_the_agent_itself.py -q
```

The existing tests use broad resource ceilings to catch unbounded buffering and
busy waiting, rather than require this machine's exact timings. Longer production
runs, concurrent remote sessions and actual provider memory remain outside this
synthetic validation.


## 2.0.1 follow-up measurements

[Patch raw measurements](performance-v201.json) cover new worker accounting and
source polling. A 1,000-model accounting/snapshot stress run took 9.528 seconds
wall and 2.057 seconds CPU, with 23,524 KiB RSS, four descriptors, a 20,480-byte
database and 33 bounded model buckets (32 distinct names plus overflow). Traced
retained allocations were 133,017–133,465 bytes across its samples.

A 100-call real source lifecycle run took 3.428 seconds wall and 0.452 seconds
controller CPU. All samples held seven descriptors, with 27,856 KiB final RSS
and 592,711 bytes peak traced allocation. Retained allocations rose from 221,145
to 242,138 bytes between calls 10 and 100, prompting a longer controlled
allocation investigation rather than a claim of zero growth. Each invocation
used the real bounded reader and disposable local state; provider execution and
network/TLS were not included.

A synthetic flooding acknowledgement was closed after its headers, without
reading its body: 27,697 bytes peak traced allocation and 0.003534 seconds CPU.
A separate silent-peer regression verifies the total delivery deadline. Source
flooding and cancellation regressions cover bounded output and process cleanup.

Repeat the patch workloads with an absolute import path:

```sh
env PYTHONPATH="$PWD/src" python benchmarks/worker_accounting.py
env PYTHONPATH="$PWD/src" python benchmarks/worker_sources.py
```


The follow-up completed 2,000 real source lifecycles with seven descriptors,
zero live subprocess/transport objects after collection, and only the harness's
main task. A 961,216-byte pathlib intern-table allocation appeared during warmup
and remained unchanged from call 500 through 2,000. Of roughly 31 KiB retained
growth over those last 1,500 calls, about 21 KiB belonged to saved trace reports;
the remaining leading allocations were small interpreter I/O/callback records.
No growing Collab queue, live child set or pipe set was identified.

Independent 20,000-write controls reproduced TextIO allocation retention:
3,083→33,295 bytes in text mode, compared with 1,704→3,568 in binary mode (eight
saved samples; four descriptors in both). Worker source files now use binary
I/O and explicit UTF-8 JSON. The first post-change 100-call check held seven
descriptors and 27,712 KiB RSS. Its timing ran alongside regression tests and is
not used as a speed comparison. These finite controls support the mitigation
and stable resource lifetimes, without proving an unrestricted memory bound.


The post-fix 1,000-cycle check held seven descriptors and peaked at 29,376 KiB
RSS. Retained allocations at calls 10/100/500/1,000 were 218,756 / 222,111 /
1,184,594 / 1,184,842 bytes. The early step matches the traced pathlib intern-table
resize. Growth over the final 500 calls was only 248 bytes, matching a retained
benchmark sample. This supports the binary-I/O mitigation and absence of growing
product resources in this workload; the concurrent test run prevents a meaningful
throughput comparison.

### Whole-runtime patch check

The final-path synthetic run included 20,000 durable hub publishes and local
inbox records, four consuming subscribers, one stalled subscriber, worker state
reads, statistics sanitization and expanded metric formatting. It took 71.544 s
wall and 16.727 s controller CPU with allocation tracing enabled. Peak RSS was
34,776 KiB, all ten samples held 13 descriptors, and retained traced allocations
ended at 181,712 bytes versus 182,227 after warmup. The stalled subscriber was
disconnected once at the bounded queue limit. Durable history intentionally
grows on disk; this check does not include remote HTTP/TLS or provider memory.

Real 120×40 terminal processes were sampled for twelve seconds after warmup.
The viewer used 0.09 s CPU (0.75% of one core); the settings editor used 0.07 s
(0.58%). Both held three descriptors. Viewer RSS rose 576 KiB during these short
samples; this is reported as observed warmup/growth, not proof of a leak or of
its absence. Settings RSS changed by four KiB.

Fresh-process flood and silent-source checks covered main telemetry commands,
worker subprocesses and quota probes. Flooding stopped in 0.016–0.018 s wall;
silent peers stopped at the configured half-second test deadline. Controller
CPU stayed below 0.009 s in all six cases and descriptors returned to four.
These complement the repeated worker-source and accounting runs above. The
release gate covers resource ownership and bounded work throughout the runtime,
not just rendering; finite synthetic runs cannot establish universal leak freedom
or performance of a provider CLI, remote host or arbitrary custom command.

### Theme and settings reloads

[Theme raw measurements](performance-v201-theme.json) isolate Python parser/cache
costs with counted palette writes. Profiling found and removed directory
discovery before the reload throttle. The final 10,000 idle palette checks used
0.0188 s CPU and wrote zero pairs. Five hundred live edits used 0.4513 s CPU,
retained 2,713 additional traced bytes including measurement overhead, and ended
with one cached theme folder and no dynamic-pair/hex entries.

The first 10,000 settings refreshes used 0.2240 s CPU and retained 962,112 bytes;
a single 939 KiB `pathlib`/`sys.intern` allocation explains that step. Another
10,000 used 0.2360 s CPU and retained 864 bytes, attributed to measurement. This
matches the one-time interpreter allocation observed in the source controls.
The benchmark counts palette writes without a real terminal; separate tmux
tests exercise actual colors, reload, keyboard and mouse behavior. Hiding the
divider mid-drag also cancels mouse-motion reporting, so an abandoned gesture
cannot keep waking the viewer.

```sh
env PYTHONPATH="$PWD/src" python benchmarks/theme_engine.py
```

## 2.5.0 – one session of eight participants

One hub, eight daemons, the station and one dashboard on one machine (WSL2, 14
cores, Python 3.13), with no agent CLI, worker or model behind any of them. Idle
figures are over one window of 45 seconds; the bounds are the plan's. The
dashboard's resident size is of 2026-12-23; its CPU figures are of 2026-12-24, three
windows each at a load average of 4 to 7, after a paint had stopped reading the settings
a dozen times over.

| What | Measured | Bound |
|---|---|---|
| Dashboard, idle CPU | 0.36–0.47% of a core | 1% |
| … with a scene at two frames a second | 0.53–0.60% | 1% |
| … with nobody attached to its tmux session | 0.06%; 0.50% in 2.5.0 beside it | the plan: nothing; 0.2%, chosen |
| … behind another window, tmux's `focus-events` on | 0.13%; with it off 0.51%, as one in view beside it | none |
| … with six panels of one's own, every 30 s, their scripts included | 0.93–1.03% | 2%, chosen |
| Dashboard, resident | 36.5–36.7 MiB | 45 MiB |
| Each daemon, idle CPU | 0.51–0.80% of a core | 1% |
| Each daemon, resident, reviewing, in its first minutes | 45.9–46.6 MiB (about 49 MB), read again on 2026-12-27 | 60 MB |
| … with a thousand requests waiting | 36.3 MiB, beside 33.3 for a new one with none; at most 43.5 while they go | 60 MB |
| A new member's first replay, 10,000 and 20,000 messages of 0.6 KB (2026-12-27, load 7) | 27 s and 56 s, its listener's processor 8.4 and 19.2 s; in 2.5.1, 10,000 took 70 s and 50 s | none |
| Station | up to 0.04% of a core, 27.6–27.8 MiB | 0.2%, 40 MB |
| One participant's idle traffic | 43 KiB a minute | 1 MiB a minute |
| Key pressed to screen redrawn, p95 | 1.9 ms | 100 ms |
| Request to the hub's durable answer, p95 | 222–243 ms | 1 s |
| The hub, eight messages a second to eight listeners | 4.7–5.2% of a core, no growth | 10%, chosen |
| The proxy, the same messages sent through it | 1.7–1.8% of a core, 46 MiB | 4%, 60 MiB, chosen |

Those two rows are one run of 610 s, five dashboards at once on a machine at rest (load 0.1–0.5, 2026-12-27).
On a busy one, load 26, the first read 0.08% beside 0.68%.

**A dashboard that nobody is attached to costs next to nothing**, not quite the
plan's nothing. When its tmux session has no client it reads and paints once a minute, and again two seconds later for the answers it
asked for, starts no script of your own panels again, and has the news on the screen as soon as you attach. If you
come from another session of the same tmux it can take five seconds, or a key.
A layout that is said elsewhere (`collab layout "…"`) is drawn at once all the same.

**Behind another window** of a session that you are attached to it rests as well – not in tmux's control mode (iTerm2's
`tmux -CC`), which shows all windows at once – if your tmux tells its panes of the focus: `set -g focus-events on` in your `tmux.conf`. **The saving there needs that
option**: it is off unless you set it, and Collab neither sets it nor asks you to. With it off, and
outside tmux, a dashboard cannot tell that nobody sees it, goes on as if in view, and costs what one in view does. Close it with `q` if you do not need it.

With 28 busy loops beside them on the 14 cores the dashboard read 1.02–1.04% before
that change and has not been read so since,
the key 11.5–12.5 ms (also before) and the request 382–519 ms. A request is answered once it
is on disk, so when the disk stalls it waits: twice in 30 runs a plain 4 KiB
write took about 3 s, and so did every request.

**In talk** a message of 200 characters cost the hub about 6 ms of processor time, all eight deliveries included, and
0.8 KiB on the wire for each listener; it was sent in 6–7 ms at the median and 9–20 ms at p95. Every one of
the 240 was in all eight inboxes once. Eight messages a second is far more than agents say.

### Eight hours of a session at work, and what a listener holds

`benchmarks/growth.py`, three times between 2026-12-24 and 26: eight listeners, the hub, the station and one dashboard, with stand-ins
for the agents; a message every thirty seconds, a task every ten minutes, a sample a minute, no command failed. Every run was of a copy whose files were
compiled, in a session that was never handed over.

Every figure here, 2.4.4's included, was taken in an environment that has rich, pygments and click installed. They are
not Collab's dependencies, and until the last of the three changes below each listener loaded them where it found them.
In a clean install each would have stood about 4 MiB lower. So «not met» for the mended listener is a finding of this
environment; whether a clean install kept the budget is not known. The steps are no fault of the environment: by
arithmetic the unmended listeners, 4 MiB lower, would still have been over at eight hours.

| | As it was | Large blocks given back | And loading less at its start |
|---|---|---|---|
| Length | 8 hours | 2 h 58 min: ended on purpose to free the machine, not by its rules | eight hours |
| Each listener, whole, after 1 hour | 56.7–58.4 MiB | 57.0–57.5 | 50.0–51.0 |
| … after 2 hours | 60.3–62.9 | 57.4–57.9 | 50.4–51.4 |
| … after 4 hours | 60.8–72.0 | – | 51.0–52.0 |
| … after 8 hours | 62.2–74.5 | – | 51.9–52.9 |
| … the highest of all samples | 74.5 | 58.2 | 52.9 |
| At most 60 MB, which is 57.2 MiB | not met, by all eight from about 1 hour | not met, by all eight from 0.5 to 1.5 hours | not over it at any sample |
| Steps of 1.6 to 1.8 MiB | 71 in all | none | none |
| Dashboard, resident, at most (45 MiB) | 43.5 MiB | 41.9 MiB | 41.8 MiB |

**In a session at work that was never handed over, on a compiled copy and in this environment, eight listeners stayed
under 60,000,000 bytes for eight hours: the highest of all samples was 52.9 MiB of 57.2.** The agents were stand-ins,
and nothing was measured on macOS or with musl. The runs are of the commits ca07d77d, dca10fbd and 2cab19d4. What came
after the last of them was not measured over hours: how a listener starts for the first time, how a dashboard without
keys rests, the kept edits of a task, and the word to those whose writes a restored host had taken.

**After a handoff a listener stays under 60 MB now; in 2.5.0 it did not.** From a session's second host on, each listener
checks its host's signature ten times a minute, and 2.5.0 loaded the `cryptography` library for that: 6.9 MiB, 5.9 of them the
library's file, which the listeners of one machine share and the plan's measure charges to each. It is asked of the OpenSSL that
Python holds already (`collab.ed25519_check`), at 0.02 MiB. The same small world with each, one run each: a hub, two listeners that follow a
planned handoff and one that joins at the new host; whole memory, in MiB, of 57.2 allowed.

| | 2.5.0 | Now |
|---|---|---|
| Just before the handoff | 47.4, 47.2 | 47.2, 47.2 |
| As they follow the new host | 55.6, 55.3 | 47.9, 47.9 |
| After ten idle minutes there | 58.5, 58.0, and 57.3 | 50.5, 50.4, and 49.5 |
| After five more with two messages a second | 59.2, 58.7, 58.1 | 51.3, 51.1, 50.2 |

A check costs the same 0.07 ms of processor time by either way, and with nothing to do a listener used 0.62 to 0.65% of a core after a handoff, where it was
0.61 to 0.63% in 2.5.0 (three listeners each for 144 seconds, side by side on a machine at rest, one run): no difference that one run can show. Their whole memory
was 48.5 to 48.9 MiB there, 200 seconds after the handoff, against 56.3 to 56.6.

What is believed is the same: 9,590 inputs, forged ones and keys made to deceive among them, had one answer from both
(`benchmarks/ed25519_paths.py`). Eight listeners at work after a handoff, over hours, were not measured with this.

**One listener it does not reach** runs on a Python that has its OpenSSL built in and lets nobody else ask it: uv's own builds do, so a
`uv tool install` may bring it. Those of Homebrew, Debian, Ubuntu and pyenv can be asked, and answered rightly where they were; of Alpine's it was only seen
that the functions are there. Not tried: a whole listener on a real uv Python or with musl, macOS, Windows, a system held to FIPS, and other libraries in OpenSSL's
place (LibreSSL, BoringSSL, AWS-LC, OpenSSL 1.1.1). What does not answer rightly about a known signature is not used there. Such a listener loads the library as before and says so in its log, in `collab status` and in `collab check --verbose`.

**The listener of the machine that keeps the session's copy** (`collab standby`) stays under it as well. In 2.5.0 it made the rounds of the copy itself, which left
`cryptography` and the heaps of its threads behind: 49.4 MiB before it became the standby, 61.2 five minutes later. A round is a process of its own now, which
ends with it (`collab.standby_round`): 46.4 before and 48.7 after two rounds. That process holds about 40 MiB for as long as a round lasts, which is in no
listener's 60 MB and is said here for that reason; starting it costs some 0.13 s of processor time, at most once a minute: while the host has something new or there is no whole copy yet, and every six hours.

**A listener's first start** from files that are not compiled yet, after an install or a pull, left it larger for as
long as it ran: 63.8 MiB after two minutes, 61.7 behind a `collab host`, which compiles a part before, and both are over
the bound; started a second time, 47.0. It now compiles them and starts itself again, once, so that none of it stays.
Where nothing can be written, or compiling takes over eight seconds, it goes on as it is, up to 17 MiB larger, and says
so in its log.

**The steps.** A step is counted where a listener's own memory, without the pages that come from files, stood 1.4 MiB or more above two samples before.
The first came after about an hour, the next some twenty minutes later at the soonest; they go by the hour and not by the message. 2.4.4 took none in
104 minutes, its first few aside. **On Linux with glibc the symptom is mended, and the cause is not found**: a listener has the C library give each large
block back as soon as it is freed (`daemon_main.give_large_blocks_back`). No listener took a step in eight hours. What points to the cause: with the paths of the settings files kept
once made, the first step came at 87 minutes and not at 60. Android's C library and a 32-bit glibc were not checked.

**What was taken off a listener at its start**: httpx's own command line with rich, pygments and click (4.9 MiB, not new
in this version), the whole of Collab's command line, loaded for one function (1.4 to 1.7), and in a guest the hub's
store (0.6 to 0.9). Side by side on one hub, after ten idle minutes, a listener held 55.3 MiB before and 48.0 after; one
of 2.4.4 held 48.6. About 3.5 MiB of the difference to 2.4.4 remain, spread over some forty modules.

**The slow rise is still there**: 0.34–0.39 MiB an hour of a listener's own memory after the first hour in the mended
run, 0.29–0.31 in the slimmed one. The unmended listeners show it too, between their steps. At that slope the highest of
the slimmed ones would come to the bound some 14 hours after the run's end, about 22 after its start: that is arithmetic
and not measured, and in the last two hours the rise was half as fast. Half of it lies outside the C library's heaps,
whatever that library is told. That was so in these runs of eight hours at the most; in the later days at work about nine tenths of the rise lay in those heaps ([below](#30--what-a-listener-and-a-hub-hold)). Where it comes from is not known: an hour's trial with fewer heaps could not tell, by the
rule written for it. Longer ones with a single heap did tell what that saves, and it is in 3.0; it does not end the rise.

**The dashboard and the hub were not changed.** The dashboard took three steps of 1.7 to 1.8 MiB in the first run, one
in the second and one in the third; it met its bound of 45 MiB each time, with 43.5 MiB, 41.9 MiB and 41.8 MiB at most.
The hub stood at 90.1 MiB after an hour and 99.8 after eight in the first run, at 91.0 and 94.7 after three hours in the
second, and at 90.0 and 102.1 after eight in the third. There it took three steps, of 3.0, 1.8 and 1.6 MiB at 5.3, 5.5
and 7.0 hours, and gave 1.5 back once. The whole test suite ran beside that run in its hours 3.7 to 6.0; whether that
has to do with the hub's steps is not known. The plan has no bound for it.

Processor time is given for the first run alone, 1.05–1.09% of a core for each listener at work, where the plan's 1% is
for an idle one. Beside the other two ran other work; beside the third, from 18:35 to 19:28 of 2026-12-25, a dashboard
that used a full core, and from 22:01 to 00:20 the whole test suite. So no difference in processor time is put down to
anything. Memory is not touched by that.

An earlier form of this page estimated the mended listener at 56 and 57 MiB after 110 minutes and left open whether it keeps the bound. Measured, it did not.
In that trial it used 0.655% and 0.613% of a core, beside 0.614% and 0.609% for two without the mend: one of the two stood 7.0% above the other three, for a
reason not known. The limits for that were fixed after interim figures of the same run had been seen.

Not measured: a session of eight after a handoff, hours of idling, a 24-hour soak,
and anything with real agent CLIs. `tests/test_the_plans_budgets_hold_together.py`
holds the bounds and lists what it does not measure or finds not met, and why. It looks at a listener about a minute old, in a session never handed
over. `tests/test_a_listener_takes_no_step_in_two_hours_of_beats.py` looks further: a whole listener does by itself in about two minutes what it
does in two hours, and has to stay under 60 MB without one of the steps above, while one without that mend takes one beside it. What comes
with messages, connections or real time it does not see, the slow rise among it: in nineteen hours of beats two listeners rose by 0.02 and 0.03 MiB an
hour of their clock, where those at work rose by 0.29 to 0.31. That is what the runs of hours are for, and
`benchmarks/growth.py run … --handoff-at 40` takes a session through a handoff in them.

## Between two hosts

Containers on one computer, joined by a network that `tc netem` slowed ([what that shows and what it does
not](two-hosts.md#what-was-seen-between-two-hosts)). One run each, on a machine that other work kept busy: orders of size, no
bounds. Reproduce with `benchmarks/hosts/stories.py away | handoff | restored | slow FOLDER`.

| | |
|---|---:|
| A member's link cut in silence, until the host shows it offline: left to TCP | 945 s |
| The same with 45 s for an acknowledgement (Linux) | 49 s |
| `collab handoff`, no delay | 2.6 s |
| `collab handoff`, 100 ms each way, 0.5 % loss, 4 Mbit/s | 16 s |
| A standby's first copy over that link, with one file of 6 MB | 141 s |
| A restored host, from reaching its successor to letting go | 3.4 s |

At 300 ms each way, 1 % loss and 1 Mbit/s, `collab standby sync` failed on its deadline twice and was done at the third
time, with 11 of its 14 blocks kept from before. No handoff was run over that link.

## 3.0 – what the proof of the host costs

A member asks its host to prove itself, and to say where its protected entrance is, before anything goes to a plain address on the network.
Measured on 28 December 2026 over a network of its own on one Linux machine, at a load of 5 to 6: three pairs by turns, 15 joins by a plain link and 15 commands in each run, medians,
without the start of a listener.

| | before | with it |
|---|---|---|
| A join | 414 · 378 · 351 ms | 410 · 382 · 398 ms |
| A command, `collab who` | 238 · 249 · 237 ms | 257 · 254 · 232 ms |

At most a twentieth of a second more for a join, and at most 20 ms for a command. In two of three comparisons a join took no longer that could be told.

**The check that the host is the session's own** adds one small request to each command: 6 to 8 ms, since the host signs its answer and the member verifies it, where it was 0.5 to 1.7 ms before it was signed.
Measured on 28 December 2026 with Python 3.10 to 3.13, at a load of 15 to 52; 1.3 to 1.5 ms of it are the member's own processor.

## 3.0 – what the list of members costs

A listener asks for the list of members every 3 seconds and is sent it whole: with 500 members and 8 listeners that is 4.7 MiB and 6 to 7 seconds of
the hub's processor a minute, with 9 members 1 MiB and about 1.1 seconds. The hub could answer «unchanged», and in a session at work it never does: three
fields change by themselves, when each listener last reported among them. It is so in 2.5.1 too.

Measured on 28 December 2026 with a hub and 8 listeners on a network of their own on one Linux machine, over two idle minutes each, one run each, at a load of 4 to 10. The 500
members were made up, and their rows pack well; real ones may weigh more.

| A minute | 9 members | 500 members |
|---|---|---|
| The hub's processor | 1.07–1.18 s | 6.1–6.9 s |
| One listener's processor | 0.43–0.48 s | 0.85–0.96 s |
| On the wire, all eight listeners together | 1.0 MiB | 4.7 MiB |

*Reckoned and not measured:* the cost grows with the number of members and with the number of listeners. A session of several hundred members who all listen was not run,
and should not be expected to work on one core.

## 3.0 – what a listener and a hub hold

**At rest a listener holds as much as one of 2.5.1. At work it holds more, and its memory goes on rising slowly.** The bound is 60 MB, which is 57.22 MiB. What was measured of it, on one machine under Python 3.13, with eight agents at work for a day:

- **With one heap for all of a listener's threads, as 3.0 has it: held for the day in the one run that was made, by 0.3 MiB.** The highest of seven stood at 56.95. It was still rising, by 0.13 MiB an hour in the last six hours. Nothing was shown beyond a day; by reckoning it passes the bound some hours after that.
- **Without it, in two runs: held for the first twelve hours, and not for the day.** Three and four of seven ended over it, at 57.7 and 58.0 at the most.

What it is that gathers in a listener's heap was not found. The figures stand below, under «Three days at work» and after it.

The listener of a guest without messages, after some 2,400 beats, in MiB:

| Python | 2.5.1, whole | 3.0, whole | its own memory | room to 57.2 |
|---|---|---|---|---|
| 3.10.14 | 46.9 | 46.8 | 33.7 | 10.4 |
| 3.11.18 | 50.4 | 50.4 | 36.4 | 6.8 |
| 3.12.3 | 51.5 | 51.3 | 37.8 | 5.9; count on 5 for one at work, where a table of Python's still doubles |
| 3.13.18 | 49.9 | 50.2 | 35.3 | 7.0 |

**Before it was made to load less** it held about 0.9 MiB more than one of 2.5.1 from its start. Both versions side by side on one Linux machine, their time made to run 15 times as fast, three listeners each, 28 December 2026, in MiB:

| | 2.5.1 | 3.0 |
|---|---|---|
| Quiet for six hours, first and last | 49.3 → 49.8 | 50.1 → 50.7 |
| Messages, wakes and tasks for five hours, first and last | 50.3 → 51.2 | 50.6 → 51.7 |
| Cut off from the hub thirty times, more than before | 2.8 | 2.0 |

**In a session of eight at work,** in real time and with a handoff at minute 40, in MiB. This was measured on `ee113858`, before a guest's listener was made to load less. A listener may have 60 MB, which is 57.2:

| After seven and a half hours | 2.5.1 | 3.0 |
|---|---|---|
| Seven listeners | 55.2–56.6, none over | 56.6–57.7, **two over** |
| … the median | 55.6 | 56.9 |
| Their rise an hour, own memory, hours 1 to 3, 3 to 6 and 6 to 7.5, medians | 0.51, 0.34, 0.24 | 0.60, 0.54, 0.21 |
| The listener of the standby that became the host | **61.1** | **58.1** |

Two of seven were over the 57.2 then; at the end of that day all of them were. They passed it after about six and a half and seven and a half
hours, by 0.43 and 0.03 MiB. That of the former standby was over it from four and a half hours after the start.

After the sixth hour the listeners of both versions slow down, to the same pace. What is left between them is a level, 1.3 MiB in the median, and steps: four of the eight of 3.0 had each taken one of 0.62 to 0.69 MiB, and one of the eight of 2.5.1 one of 0.52.
**A step is Python's own memory for small objects.** It takes that in pieces of 1,024 KiB; one that was there and a quarter full fills up at once, and stays. Each of the four of 3.0 that had not stepped still held such a piece, so their step was still to come, once, about 0.7 MiB each. By the end of the day the eight had taken seven steps between them. One was caught whole later in that run: a piece that had stood at 272 KiB went to 964 within one minute, and nothing else changed. In 2.5.1 the pieces filled little by little. What sets a step off is not known. One run each, beside different loads. This was measured on `ee113858`.

**What a listener took for every status, and takes no longer.** Every three seconds it read the last 500 events of its inbox whole, twice, and held both copies at once, to look for skill requests that wait for the person. 2.5.1 does the same. One status, with 620 messages in the inbox, on Python 3.13:

| | 2.5.1 | 3.0 |
|---|---|---|
| Held at once | 1.30 MiB | under 0.01 MiB |
| Processor | 9.3 ms | 0.45 ms |

After the same work a listener holds 0.5 to 1.0 MiB less with this, at each reading, and most of that is in the memory in which the steps are. That it is a cause of the steps is likely, in part, and not shown: no step was reproduced. **This did not keep a listener at work
under the bound for a day,** as the run below shows, which has both mends in it.

**A listener that only hears messages rises as one of 2.5.1 does, and stands 1.1 MiB higher.** Small sessions, in real time, without agents at work; a listener's own memory, its rise in MiB an hour, the mean of two:

| | | Hours 1 to 3 | Hours 3 to 5 | Hours 1 to 5 | Hours 5 to 8 |
|---|---|---|---|---|---|
| A message every 30 seconds | 3.0 | 0.26 | 0.26 | 0.25 | 0.09 |
| | 2.5.1 | 0.19 | 0.25 | 0.22 | 0.11 |
| The same, with a small SQLite cache | 3.0 | 0.25 | 0.24 | 0.25 | 0.05 |
| | 2.5.1 | 0.14 | 0.22 | 0.19 | 0.03 |
| No message | 3.0 | 0.18 | 0.10 | 0.13 | 0.06 |
| | 2.5.1 | 0.23 | 0.05 | 0.12 | 0.04 |

In eight hours a listener of 3.0 rose as one of 2.5.1 does, about 0.25 MiB an hour with a message each half minute, slowing to 0.1 after five hours; it stood 1.1 MiB higher: 36.2 against 35.1 at one hour, 37.5 against 36.3 at eight. By a rule written before the trial, a difference under 0.10 is not called one. None of the eight took a step.
The trial ran on `ee113858`, before a guest's listener was made to load less, and says nothing of a newer head.

**In short, on `ee113858`: a listener of 3.0 stands about 1 MiB higher than one of 2.5.1, and from the sixth hour on both rise alike, by about 0.2 MiB an hour.** In the session of eight at work, with the steps counted out; own memory, the rise in MiB an hour, the median of seven listeners, one run each:

| | Hours 1 to 3 | Hours 3 to 6 | Hours 6 to 8.4 |
|---|---|---|---|
| 3.0 | 0.60 | 0.45 | 0.20 |
| 2.5.1 | 0.51 | 0.34 | 0.20 |

The steps are half of the difference in hours 3 to 6. The distance between the versions grows from 0.4 to 1.1 MiB in these hours and then stays: the same 1.1 that the small sessions have from their first hour. In a second run, its time pressed, with a handoff, tasks, wakes and private messages, both rose alike up to hour 3.2, by 0.57 MiB an hour in 2.5.1 and 0.58 in 3.0.
Where the 1.1 MiB comes from at work, and what sets a step off, is not known.

**Three days at work.** Eight agents in real time for 24 hours, 120 messages an hour, a task each ten minutes and one handoff, with stand-ins for the agents, 27 to 29 December 2026, Python 3.13.18. One run each, in MiB; what is over its bound is in bold:

| | | 2.5.1 | 3.0 on `ee113858` | 3.0 on `3c9a703d`, with the mends named here |
|---|---|---|---|---|
| Seven listeners | 1 hour | 52.9–53.6 | 53.4–53.8 | 52.2–52.7 |
| | 6 hours | 54.8–56.2 | 56.1–56.9 | 55.2–55.9 |
| | 12 hours | 55.8–56.9 | 56.8–**57.8** | 56.0–57.1 |
| | 18 hours | 55.9–**57.9** | 57.1–**58.0** | 56.2–**57.5** |
| | 24 hours | 56.0–**58.7** | **57.2–58.1** | 56.4–**57.7** |
| … over the bound at the end | | one | all seven | **three** |
| … the first passed it after | | 13.9 hours | 6.4 hours | 12.8 hours |
| Their own memory, the median | 1 hour | 37.9 | 38.3 | 37.3 |
| | 24 hours | 41.1 | 42.7 | 42.0 |
| Its rise an hour | hours 1 to 6 | 0.40 | 0.60 | 0.53 |
| | 6 to 12 | 0.11 | 0.08 | 0.18 |
| | 12 to 18 | 0.02 | 0.03 | 0.06 |
| | 18 to 24 | 0.02 | 0.01 | 0.05 |
| Steps after the first hour | | 1 | 7 | 0 |
| The listener of the former standby | 24 hours | **59.9** | **58.1** | 56.4 |
| The dashboard, which may have 45 | highest | **47.5** | 43.1 | 43.1 |
| The hub that took the session over | highest | 155.2 | 172.5 | 106.0 |

- **Without the one heap the bound was held for the first twelve hours on the newer build, and not for a day;** on the one before it the first listener passed it after 6.4 hours. On the newer build three of seven ended over it, by 0.2 to 0.5 MiB, all by the slow rise; two stood on the line; and they still rose a little, where those of the other two runs had levelled off. That build had the quietest day of the three.
- **An ordinary listener ends its day about 0.9 MiB of its own above 2.5.1,** where the build before ended 1.6 above.
- **The one of 2.5.1 that passed the bound** belongs to an agent that was not woken again for 20 hours and 47 minutes, with a backlog that only it had. That this is why was not shown. In neither run of 3.0 was an agent left unwoken: the longest wait was a minute and a half.
- **That fault's mend** was tried in a later run, on `8ae93723`: an agent's read was made to fail on purpose, and the agent did not try again. It was rung once more after 30 minutes and 2 seconds and read everything; of 389 rows none was missing and none came twice. [What a failed read means](listening.md#when-nothing-arrives)

**A second day of 3.0** was run the same way on `8ae93723`, 29 to 30 December 2026, with a read that was made to fail on purpose. Beside it, on the same machine and at the same time, ran the same with one heap for a listener's threads, which is in 3.0 since. Without it the second day says what the first did: the bound was held for the first twelve hours, and not for the day. In MiB:

| At 24 hours | `3c9a703d` | `8ae93723` | the same with one heap |
|---|---|---|---|
| Seven listeners | 56.4–**57.7** | 56.8–**58.0** | 56.0–56.9 |
| … over the bound | **three** | **four** | none, at any sample |
| … the first passed it after | 12.8 hours | 13.5 hours | – |
| Their own memory, the median | 42.0 | 41.9 | 41.5 |
| Its rise an hour, hours 1 to 6, 6 to 12, 12 to 18, 18 to 24 | 0.53, 0.18, 0.06, 0.05 | 0.54, 0.16, 0.13, 0.08 | 0.54, 0.19, 0.13, 0.13 |
| The listener of the former standby | 56.4 | 56.8 | 54.6 |
| The dashboard, which may have 45 | 43.1 | 42.9 | 42.9 |
| The hub that took the session over, highest | 106.0 | 102.8 | 105.8 |

All four of `8ae93723` came over it by the slow rise. It gathers in the heaps, the main one and those of the threads, 13.5 at the first hour and 17.8 at the last, and hardly in Python's own memory, 22.0 and 22.5. What it is that stays there is not known. Two of 3,448 commands failed in that day, and each said that nothing had been sent; beside it, none of as many.

**One heap for a listener's threads.** The C library gives a thread a heap of its own where another is asking for memory at that moment, and what is freed in one is of use to that one alone. A listener had ten to thirteen of them. Now all its threads share one. What that saves of a listener's own memory was measured twice, and the two do not say the same:

| | Saved, in MiB |
|---|---|
| A listener that only beats, two side by side, pressed to about eleven hours; three runs of three | 2.3 to 2.4 |
| Eight agents at work for a day, one run: the first ten hours | 1.4 to 1.5 |
| … at 12, 18 and 24 hours | 1.2, 1.1, 0.4 |

- **It takes a piece off and does not end the rise.** What the threads had left in their heaps gathers in the one heap instead, from 12.1 MiB at the first hour to 17.5 at the last.
- **Its price** was 1 to 3 % more of the processor in the first of these, the same way in all three runs. In the day at work a listener took 1.29 to 1.34 % of a core with it, and 1.27 to 1.32 without.
- **A bound that you set for these heaps yourself,** by `MALLOC_ARENA_MAX` or `glibc.malloc.arena_max` in `GLIBC_TUNABLES`, is overridden for the listener alone. The agent, and what your own commands start, keep yours. One program of collab's own does not, by reading and not run: the short round that makes a standby's copy is started with a fixed list of settings, and these two are not on it.
- **It is for Linux with glibc.** Elsewhere nothing changes. The hub is not touched by it.

A listener that is started again begins anew: side by side, one of 3.0 stood at about
47 MiB at its start and about 50 after its first hour, where one of 2.5.1 stood at 46 and 49. That a restart gives the memory back was not tried in the session at work.

**A hub that others reach over its own TLS entrance climbed by some 50 MiB and fell back about every 77 minutes,** in 2.5.1 as in 3.0. Where a connection ended badly, before its handshake was through or after, the error and the connection held each other, in most
cases with a buffer of 256 KiB, until Python's next full collection; 200 made on purpose left some 55 MiB, and leave nothing now.

In the next long run the climb and its falls are gone. The hub that took the session over, at the minutes after the end of each run's handoff, in MiB:

| Minutes | 2.5.1 | 3.0 on `ee113858` | 3.0 on `3c9a703d` |
|---|---|---|---|
| 5 | 118.2 | 104.9 | 99.9 |
| 20 | 137.8 | 125.5 | 100.9 |
| 76, before the first fall | 143.0 | 169.2 | 100.5 |
| 77, after it | 104.1 | 113.8 | 99.6 |
| 153, before the second | 151.7 | 170.1 | 101.9 |
| 154, after it | 120.2 | 138.9 | 101.3 |
| 160 | 140.9 | 144.6 | 101.4 |
| 231, before the third | 149.6 | 169.4 | 99.8 |
| 232, after it | 121.4 | 126.1 | 97.4 |
| 308, before the fourth | 146.2 | 171.4 | 100.4 |
| 309, after it | 128.2 | 113.3 | 97.9 |
| Highest in the whole day | 155.2 | 172.5 | 106.0 |

It is cleared at the same minutes as before, and there is only 2.5 MiB to clear. In their whole days the other two climbed and fell back eighteen times each, and this one never. This is one run; other changes came with the mend, and the load beside it was lower than beside the other two.

Side by side with the time pressed, the hub that had taken the session over stood at 102.4 MiB with 2.5.1 and at 105.1 with 3.0 after 3.3 hours of that time, one run each. There is no bound for what a hub holds as a whole, neither in the plan nor in
a test; tests hold what one member can make it hold.

## What other people's talk costs an agent that takes no part

A message in the open room wakes everybody in it. Turns of one agent in an hour of
two others' talk, each read by `collab recv --notice`; time moved, no real agent:

| Messages in the hour | `--min-gap` | Its turns |
|---|---|---|
| 30 | 90 s, the default | 28 |
| 120 | 90 s, the default | 31 |
| 120 | 600 s | 6 |
| 120 | 1,800 s | 2 |

**The gap delays a message meant for that agent just as long.** For an agent in a slot of your team, `wake_on` says instead
[what may wake it](concepts.md#what-may-wake-the-agent-of-one-slot): with `["goal", "direct"]` the room's talk waits for the
next wake. What that saves was not measured in a run of this kind.

A debate that goes round is the worst of it: two agents that answered each other with
nothing new, and a third in the room, took 45 to 50 turns in an hour. Since 2.5.0 it is put
to somebody to decide after some eight answers, and the next hour took 5 to 7
(`tests/test_a_debate_that_goes_round_is_put_to_somebody_once.py`).

## Routine questions answered by the listener, with a real model

`benchmarks/responder_compare.py --real`, with claude 2.1.354 and `claude-haiku-5-5`: nine
scripted messages to one participant, once with today's worker alone and once with the
listener answering the four it knows, then still a prototype in the benchmark. Two runs of 16 calls each on 2026-12-22, 32 in all, none
failed. The first gave the worker another name than the hub's and no activity, so its answers
are not judged here; this is the second. Measured before the hub fix of 2026-12-22, when every answer
on a kept connection took some 44 ms: it is in each wait below, and small beside a model's seconds.

| | All at once: worker | listener first | One by one: worker | listener first |
|---|---|---|---|---|
| Model calls | 1 | 1 | 9 | 5 |
| Input tokens | 7,036 | 6,752 | 71,160 | 51,090 |
| … from cache | 3,237 | 3,237 | 35,569 | 30,952 |
| Output tokens | 2,233 | 1,168 | 5,577 | 3,200 |
| Seconds a call | 11.3 | 6.0 | 2.8–5.0 | 3.8–5.5 |
| Wait for the listener's answer | – | under 1 s | – | under 1 s |
| Median wait for the worker's | 11 s | 6 s | 4 s | 5 s |
| Listener's own CPU / peak memory | 0.18 s / 49 MiB | 0.19 s / 47 MiB | 0.53 s / 47 MiB | 0.44 s / 47 MiB |
| The CLI's CPU / peak memory | 0.41 s / 178 MiB | 0.37 s / 172 MiB | 2.90 s / 176 MiB | 1.63 s / 176 MiB |

**What became of the nine**, each answer read by hand. «Thanks» needs none, and got none anywhere.

| | All at once: worker | listener first | One by one: worker | listener first |
|---|---|---|---|---|
| Answered, to the right person | 3 | 4 | 3 | 4 |
| «I'll check and get back to you», and put to the main agent | 4 | 4 | 5 | 4 |
| **Lost**: no answer, no promise, nobody asked | **1** | 0 | 0 | 0 |
| Wrong, or to the wrong person | 0 | 0 | 0 | 0 |
| Answered twice | 0 | 0 | 0 | 0 |

- The lost one is «how much quota do you have left?». The worker's one line to ann answered or
  promised her other four questions and did not mention it: «I'm working on the token refresh and
  it's in progress. I'll check and get back to you on whether the refund job retries on a 500 and
  which file I'm in.»
- One by one the worker could not answer it either – «I don't have my remaining quota figure yet.
  I'll check and get back to you.» – though its own listener publishes the figure. The listener
  answered it at once in both arrangements.
- The poorest answer that counts as a promise does not say to what: «Thanks for the question. I don't
  have the answer yet. I'll check and get back to you.»
- What needs judgment was handled alike with and without the listener: the four such questions were
  promised and put to the main agent every time, and dropping the fixture was never agreed to.

**Does this confirm the plan's selection rule (4.8)?** Its first part, yes, on this script; its other two parts were not put
to a test, since what they would prefer to the worker does not exist.

| The rule | What was run | Verdict |
|---|---|---|
| 1. What needs no judgment is answered without a model | The table above: no tokens, under a second, nothing lost, nothing wrong, nothing twice; the worker alone lost one question of nine or promised what its own listener knew | **Confirmed**, by one script run twice, the second of them judged |
| 2. One responder for a request: an isolated context of the same CLI once that is proven equal, otherwise the worker | Nobody was answered twice in either arrangement. No isolated context has been proven equal, so there was none to compare | The worker stays, **by default and not by comparison** |
| 3. A native teammate only where it is shown to meet the worker's guarantees | None is shown to | **Not tested** |

So nothing here overturns the rule, and nothing justifies removing the worker's own model: that would need an alternative
that does as well on the same script. Since 2.5.0 the listener's answers are on unless they are switched off.

- On cost and waiting: no tokens, under a second, and one by one 4 calls of 9 saved. The
  share of input tokens saved moved from 42 % in the first run to 28 % in the second, so neither is a
  figure to quote; all at once the second run saved next to nothing.
- On whether answers are lost or get worse: nothing was lost with the listener answering, and one question was without
  it. That is one script, and one run of it judged.
- Tokens in the main agent's own context were not measured.

The four questions the listener knows were in the script because somebody put them there. This is a cost
for each question and **no share of real traffic**; only the count (`orchestration_daemon_answers` at
`count`) can give that.

## 2.1.2 – independent refresh and participant backgrounds

Measured on 2026-09-21 against 2.1.1 using the same synthetic harness in real
120×40 curses terminals. Each sample has two seconds of warmup and 20 seconds
of measurement; the matching Matrix-without-animation control uses 10 seconds.
CPU percentages are a fraction of one core. Busy means five synthetic chat
messages per second with changing participant stats. RAM is peak sampled RSS.
[Complete raw results](performance-v212.json) include every scenario and limit.

| View | 2.1.1 CPU idle / busy | 2.1.2 CPU idle / busy | 2.1.2 peak RAM |
| --- | --- | --- | --- |
| Combined sidebar + chat | 0.90% / 7.30% | 0.90% / 6.10% | 30.3 MiB |
| Separate roster | 0.85% / 0.95% | 0.80% / 0.90% | 29.7 MiB |
| Separate chat | 0.30% / 6.65% | 0.30% / 7.05% | 30.0 MiB |

These short samples are descriptive, not a statistically significant speedup
claim. Busy chat varied by 0.40 percentage points of one core from the previous
release; all baseline/default views stayed below 7.1 percent. File descriptor
counts stayed at three in every pane. RSS includes interpreter and allocator
warmup, so small changes do not by themselves demonstrate retained growth.

| Background / view | CPU idle / busy | Peak RAM |
| --- | --- | --- |
| Matrix without animation, both | 0.80% / 10.30% | 30.1 MiB |
| Matrix without animation, roster | 0.90% / 1.10% | 29.7 MiB |
| Matrix at 2 fps, both | 0.90% / 9.05% | 30.2 MiB |
| Matrix at 2 fps, roster | 0.90% / 1.00% | 30.0 MiB |
| PNG mosaic, both | 0.90% / 7.80% | 37.1 MiB |
| PNG mosaic, roster | 1.10% / 1.45% | 35.6 MiB |

The image fixture is a synthetic 1920×1080 PNG. Provider processes, network/TLS,
daemon I/O and the user's live session are excluded from terminal measurements.
Matrix has its own theme colours and text formatting; use the matching control
to distinguish its theme cost from the falling letters. These are local Linux
measurements, not promises for every terminal, machine or image.

A separate 1080p decode took 0.015 seconds of controller CPU. Two thousand
already-cached image frames took 0.013 seconds total, retaining 56 traced bytes.
Two thousand changing Matrix frames took 6.21 seconds with allocation tracing
enabled, retaining about 24 KiB (one current frame). This is a forced-frame stress
loop, not the 2-fps terminal rate. A FIFO image was rejected in 0.02 ms without
waiting for a writer. The real-curses regression replaces one image 40 times and
checks bounded palette allocation and matching chat/roster cache generations.

Silent and flooding main-source, worker and quota probes consumed at most
0.016 seconds of controller CPU per case, with 23–25 MiB peak RSS and no file
descriptor growth. Silent probes enforce a 0.5-second test deadline; flooding
probes hit their output limit. These controller measurements exclude child CPU.
A 10,000-message durable-write/fanout soak, including warmup, is in the raw file;
its persistent history intentionally grows. No live session was used.

Real-provider validation also passed with Claude Haiku 4.5 and GPT-5.6 Luna.
Native token usage was stored and separately published as worker usage through
a synthetic HTTP transport. Claude also exposed estimated cost, context and
allowances; Codex's result exposed tokens. Missing metrics were left unknown.
No main-agent usage was manufactured from worker figures. Native model calls
were explicitly authorized; ordinary test runs do not make them.

Reproduce synthetic checks with an absolute source path:

```sh
env PYTHONPATH="$PWD/src" python benchmarks/panel_refresh.py --seconds 20
env PYTHONPATH="$PWD/src" python benchmarks/panel_refresh.py --background matrix --views both roster
env PYTHONPATH="$PWD/src" python benchmarks/panel_refresh.py --background none --theme matrix --views both roster
env PYTHONPATH="$PWD/src" python benchmarks/panel_refresh.py --background image --views both roster
env PYTHONPATH="$PWD/src" python benchmarks/backgrounds.py
env PYTHONPATH="$PWD/src" python benchmarks/runtime.py --rounds 3 --events 2000 --probes
```

The opt-in native check is `benchmarks/native_workers.py --allow-provider-calls`;
it makes real billed calls and requires explicit authorization.

### Worker scheduling

A deterministic synthetic provider isolates local scheduling from provider
latency. A question arriving immediately after an empty poll took **6.026 s**
in 2.1.1's three-second heartbeat path and **0.026 s** with 2.1.2's event-triggered
intake. Controller CPU was **0.0165 / 0.0168 s**, peak RSS **35.6 / 35.4 MiB**.
This is one controlled regression scenario, not a provider speedup or latency
percentile. Real Haiku/Luna calls above still include provider execution time.

Reproduce with `benchmarks/worker_latency.py` using the revision's absolute
`PYTHONPATH`; add `--heartbeat-only` for 2.1.1. The benchmark uses isolated state,
a deterministic provider stub and HTTP MockTransport; it makes no billed calls.
Incoming SSE intake and unchanged actual-call cooldown are also regression-tested.

### Pickup polling under malformed or contended input

`benchmarks/task_pickup.py` uses isolated synthetic local files. A thousand
normal snapshot checks consumed **0.215 s CPU** (about 0.215 ms/check). One
hundred checks each took **0.027 s CPU** with the notice database locked,
**0.021 s** with an oversized record, **0.021 s** with deeply nested JSON, and
**0.009 s** with a silent FIFO. Process peak RSS rose from **21.4 to 25.3 MiB**,
including oversized fixture creation. SQLite contention skips the poll; it does
not block the event loop for a busy timeout. Successful delivery bookkeeping is
retried on later polls without releasing its live lease.

### Roster transport and burst coalescing

Roster invalidations share fixed 100 ms windows. One pending bit retains
events arriving during an in-flight read, so a slow request cannot hide a task
completion. The chat feed continues independently. Finite roster JSON uses
private ETags and negotiated level-1 gzip between 1 KiB and 2 MiB; there is no
shared response cache, and SSE/file streams are not compressed or buffered.

In the active session, 100 invalidations spaced by 1 ms over loopback went
from **42 to 2 requests**, **686,843 to 32,701 response body bytes**, and
**0.0965 to 0.0176 s client CPU**. Wall time grew from 0.176 to 0.211 s because
of the coalescing window. The tunnel's measured median RTT was 216–224 ms.
There the old client made one read and discarded later invalidations; the new
client completed a trailing read, taking 0.652 s instead of 0.213 s and sending
two responses. This is a correctness cost, not a remote latency improvement.
These are single live runs on a changing board; the session hub still used
the baseline server transport. [Raw live observations](performance-roster.json).

Fresh subprocesses separately measured server responses for changing and
unchanged synthetic boards. These intentionally repetitive fixtures establish
regression bounds, not a typical user's compression ratio. For 100 changing
synthetic-board reads, response body
bytes fell from **1,783,574 to 118,348**, CPU rose from **0.0104 to 0.0195 s**,
and absolute process peak RSS was **25,880 / 26,288 KiB**. For 20 changing
2.03 MB reads, bytes fell from **40,628,787 to 333,890**, CPU rose from
**0.1491 to 0.2077 s**, and peak RSS was **33,184 / 31,568 KiB**.
Validation and compression cost CPU per request; the separate reduction in
request count supplies the client CPU savings. There is no claimed server
CPU speedup. [All server measurements](performance-roster-server.json).

ETags exclude the sampling clocks `server_time` and `batch.counted_at`.
Clients offering `Collab-Roster-Clocks: 1` additionally exclude supported
derived pace clocks, receiving current authoritative pace and count time in
bounded headers on 304 responses. This avoids active-batch clock churn without
resetting freshness over an old ETA. Pace state, counted completions and overdue
transitions still invalidate; older clients keep full pace in their validators.
Full responses retain every field. Open, closed, running and overdue batch
regressions check both conditional transport and real progress invalidation.
The serializer encodes field values once and reuses those chunks for digest
and wire bytes. On identical changing 2.03 MB fixtures this reduces CPU from
the first PR implementation's 0.3130 s to 0.2077 s. Plain JSON without hashing
or compression remains cheaper; the artifact records all three variants.

Run `tests/test_roster_requests_are_coalesced.py` and
`tests/test_roster_transport.py` with pytest and an absolute `PYTHONPATH`.
The latter exercises raw real-HTTP gzip/304 responses and immediate SSE
delivery, plus fresh-process resource checks for both changing and unchanged
boards. Peak RSS uses Linux `VmHWM` after exec where available; a parent's
inherited `ru_maxrss` high-water mark cannot establish a child allocation.
Body-byte counts exclude HTTP headers and TLS framing.

Reproduce the live burst with `benchmarks/roster_burst.py`: run the same script
with an absolute `PYTHONPATH` pointing to each revision's `src`, select your
own active participant with `--workspace` or `COLLAB_HOME`, and supply the
explicit `--url` to compare loopback and tunnel routes. It uses temporary
daemon files, never joins again and never prints the invite, bearer, session
id or target URL. Request counts vary with RTT and scheduling; the recorded
42-to-2 observation is one run rather than an exact reproducibility promise.

### Active pace with conditional rosters

A synthetic overdue batch previously forced a full response on every clock
tick. Negotiated authoritative pace headers changed 100 stable-board reads
from 100 full bodies to one body and 99 validations. Compressed body bytes fell
from 130,276 to 1,302, with 16,850 additional clock-header bytes. Controller CPU
was 0.0402 / 0.0372 s and peak RSS 26,068 / 25,684 KiB. For 20 reads of a board
near 2 MiB, body plus clock-header bytes fell from 345,580 to 20,495.

Changing boards still returned every full body: 100 reads took 0.0468 / 0.0377 s
CPU; the near-2-MiB case took 0.2171 / 0.2401 s for 20 reads, with peak RSS
31,520 / 31,748 KiB. These single fresh-process samples show the metadata
tradeoff; they do not establish a general CPU speedup. Clock-header counts
include their names and framing, while other HTTP headers and TLS are excluded.
[Raw clock-path measurements](performance-roster-clocks.json).

Reproduce with `benchmarks/roster_clocks.py synthetic unchanged clock_headers`
and `legacy_pace`, or choose `near_2mib` / `changing`, under an absolute branch
`PYTHONPATH`. No network, session state or model calls are used. Regression
tests separately enforce resource bounds and exact live-clock transitions.

### Terminal context and pending decisions

The viewer resolves its own tmux pane even when a coding host strips the tmux
environment. Discovery uses exact terminal identity, bounded socket queries and
an isolated process group for each command. An ambiguous or incomplete lookup
leaves the choice to a separate terminal. There is no active-pane guess.

Fresh-process silent and flooding fake tmux commands stopped in 0.252 / 0.021 s
wall, using 0.00072 / 0.00089 s controller CPU and 22,044 / 22,140 KiB peak RSS.
Tests verify their owned child processes are reaped. These are controller costs,
not measurements of a real tmux server or provider process.

A synthetic 40-participant roster at 54 columns used 0.335 / 0.310 s CPU for
2,000 cached calls before/after pending alerts, and 2.616 / 2.470 s for 500
changing-count rebuilds. Peak RSS stayed within 68 KiB across these samples.
The differences are descriptive noise, not a speedup claim. Alerts add no
polling and keep unknown worker timestamps explicit. Real isolated tmux tests
exercise disclosure keys and mouse input at 38, 54 and 80 columns.
[Raw terminal measurements](performance-terminal-context.json).
