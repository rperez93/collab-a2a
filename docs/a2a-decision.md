# A2A in Collab: keep it, as one narrow entrance

*Written for 2.5.0, 2026-12-24. What the hub answers was asked, and the three ways were measured, on 2026-12-24.*

## Recommendation

**Keep A2A, and keep it small.** A hub goes on offering the agent card and one call, `SendMessage`, which puts one message into a session. Everything else a session has – the feed, the board, goals, files – stays in the Collab extension, and no bridge is built between the two. The REST form of the same calls (`/rest/…`) is removed in the minor release after 2.5.

The reason is practical. **Every released Collab client that was looked at sends its ordinary messages by A2A.** Taking it away would cut all of them off from a new hub, to save about a millisecond a message.

## What A2A does here today

| | |
|---|---|
| Offered | the card; `SendMessage` over JSON-RPC 1.0, the 0.3 spellings as well |
| Refused, saying where to go instead | every call about tasks: the board is `/ext/collab/v1/tasks` |
| Deprecated | `/rest/…`, and the same under any first segment, which the SDK adds: answers in 2.5, one line in the hub's log for each participant that uses it |
| Needed beside a token | two Collab headers, named on the card; without them the answer is `426` |

A client that is not Collab's can **speak in a session and not listen**. Held by a test with the A2A SDK's own client (1.1) over loopback.

## Who would be affected

| | Keep (recommended) | Remove `/rest` | Remove A2A |
|---|---|---|---|
| Collab 2.0.0, 2.1.2, 2.2.0, 2.3.0, 2.4.0 and 2.4.4, and the present branch | no change | no change: none of them uses it | **cannot send an ordinary message** to such a hub: `HubClient.send` posts to `/a2a` in each |
| A direct message to somebody known by id | no change | no change | works: it has its own route |
| A foreign A2A client | speaks, with the two headers | the same, by JSON-RPC only | finds nothing |
| Somebody using `/rest` | – | has to move to `/a2a` | – |

Whether anybody outside uses `/a2a` or `/rest` is **not known**. The hub counts no such calls except the line for `/rest`, and that line stays on the host's machine.

## What it costs to keep

- A message by `/a2a` takes about a millisecond longer than by Collab's own route, and twice the hub's processor time:

  | 2,000 messages, one sender | median | 95th percentile | hub's processor time a message | hub grew by | lost or doubled |
  |---|---|---|---|---|---|
  | `/a2a` | 4.04 ms | 5.54 ms | 2.17 ms | 1.8 MiB | none |
  | Collab's own route, `/ext/collab/v1/messages` | 3.20 ms | 4.36 ms | 1.09 ms | 1.5 MiB | none |
  | `/rest` | 4.07 ms | 5.60 ms | 2.20 ms | 1.9 MiB | none |

  Each figure is the median of three rounds. Every round had a hub process of its own, over loopback, after 200 messages that were not
  counted, and the order of the ways changed from round to round. Other work was running on the machine: its load was 1.9 to 3.1.
  At one message a second the difference is about a thousandth of a core.
- Loading the SDK takes the hub 0.16 s and 13 MiB, once. A listener loads none of it.
- `a2a-sdk` is held below 1.2 (a newer one was tried, see below): the hub closes each answered call through one internal function of the SDK. Without that the hub grew by 20.6 MiB in ten minutes at one message a second. A test measures this, and would fail if the function were renamed.
- A message sent twice by A2A is two messages: its `messageId` is not looked at.

## The alternatives, and why not

- **Move our own client to Collab's route, keep A2A for others.** Saves about a millisecond a message, and half of what the hub spends on it. The A2A path would then be used by nobody we know, and tested by nobody's daily work. It is the first step of a removal, and worth taking only together with one.
- **Remove A2A.** Drops one dependency, its pin and the card. It breaks every released client's ordinary messages, so it belongs in a new major version, after at least one minor in which our own client no longer uses it.
- **Bridge the board into A2A tasks.** A task on the board has a room, an owner, a revision and a verifier; an A2A task has none of them. A bridge would drop what keeps the board safe, or be a second way to change it with rules of its own.
- **Move to a newer SDK.** Tried on 2026-12-24, and worth doing as the next change after 2.5: see below. Not done here, because this review changes no dependency.

## A newer SDK, tried

Two candidates beside the version in use, each in an environment of its own in which every other package was the same: 1.1.5, the newest that our pin allows, and 1.4.1, the newest there is.

| | 1.1.2, in use | 1.1.5 | 1.4.1 |
|---|---|---|---|
| Fifteen test files about A2A, the hub's messages and its memory | 228 passed | 228 passed | 228 passed |
| The SDK's own files, without caches | 1.3 MiB | 1.3 MiB | 1.6 MiB |
| Everything installed | 110.7 MiB | 110.8 MiB | 111.3 MiB |
| Loading its parts that the hub uses | 0.10 s, 12.2 MiB | 0.10 s, 12.3 MiB | 0.10 s, 12.7 MiB |
| Loading the hub's app, whole | 0.33 s, 51.3 MiB | 0.34 s, 51.3 MiB | 0.31 s, 52.7 MiB |
| `/a2a`: median, two runs | 4.12 and 4.17 ms | 4.35 and 3.96 ms | 4.23 and 4.75 ms |
| `/a2a`: hub's processor time a message | 2.33 and 2.43 ms | 2.50 and 2.09 ms | 2.49 and 2.71 ms |
| Collab's own route in the same runs: median | 3.09 and 3.11 ms | 3.22 and 2.70 ms | 3.15 and 3.31 ms |
| Messages lost or doubled | none | none | none |
| The hub grows by, a message | 0.8 KiB | 0.7 KiB | 0.7 KiB |
| **The same without what we do about answered calls** | **36.6 KiB** | **37.0 KiB** | **1.0 KiB** |
| Calls kept open then, of 1,300 | 1,300 | 1,300 | none |
| A refused message then stays in memory | yes | yes | yes |
| A 0.3 call about tasks is refused with | `-32603` | `-32603` | `-32004`, the right code |

**No difference in speed is shown.** The versions differ by less than two runs of one version do. A run is two rounds of 2,000 messages by each way, and the versions took turns. The timings were taken beside other work on the machine, at a load of 3.1 to 6.3.

What 1.4.1 brings:

- **It closes an answered call by itself.** That was the leak for which the hub uses an internal function of the SDK, and the reason for the pin. The SDK's own notes name the release: 1.2.3, «release the ActiveTask after a direct Message response».
- **The 0.3 names get the right error code**, since 1.3.0: «return A2A error codes from the v0.3 JSON-RPC adapter». The hub does this by itself since 3.0, with the version in use (`server/a2a_old_names.py`); with 1.3.0 or later that module goes.
- The internal function is still there under its name, so today's hub runs on it unchanged.
- **It does not let us drop that function altogether.** A message that is refused is still kept as a failed task, with its whole text, until the hub removes it.

Nothing in the notes from 1.1.3 to 1.4.1 is marked as breaking.

**What the change would be:** the pin to `>=1.4.1,<1.5`; the closing of answered calls taken out and the removal of refused ones kept; the memory test as it is. **Rollback:** the old pin in a patch, with the code from before.

To take the figures again: `benchmarks/a2a_sdk_versions.py` in each environment, and `benchmarks/a2a_ways.py` for the messages.

## The one change that follows: removing `/rest`

1. **Before:** 2.5.0 is out with the deprecation in SPEC.md and in its notes.
2. **The change:** the hub no longer mounts it, under any first segment. SPEC.md 3.1 and its test of routes change with it.
3. **Verification:** the foreign-client test and the released clients' tests pass against that hub; `/rest/…` answers 404, with a token and without; a message by `/a2a` still arrives, directly and through the shared proxy.
4. **Rollback:** mount it again in a patch. No data depends on it, and no stored message changes.

## Approval each step needs

| Step | Approval |
|---|---|
| Keep things as they are in 2.5 | none: this is what 2.5 does |
| Remove `/rest` in the minor after 2.5 | already decided on 2026-12-22; confirm at that release, after looking at the log lines hosts report |
| Move our own client off `/a2a` | the maintainer's, as a change of its own |
| Remove A2A | the maintainer's, for a new major version, with a notice one minor earlier |
| SDK 1.4.1, with a new pin | the maintainer's; recommended as the next change after 2.5 |
| `messageId` against repeats | the maintainer's, by itself |

## What would change this recommendation

- A foreign client in real use that needs to listen: then the feed is the question, and not `SendMessage`.
- An SDK release that breaks the internal function, or one that lets go of refused messages by itself: then it is not needed any more.
- A new major version of Collab: then removal costs least.

## How far to trust this

- One foreign client was tried, the SDK's own, on one machine over loopback. No other client, no real tunnel, not Windows or macOS.
- «Every released client» was read from the source of the six versions in the table and not from each release between them.
- The three ways were measured with one sender, short messages and nobody listening. Many senders at once, long messages and a tunnel were **not measured**.
- The newer SDKs were tried with fifteen test files and not with the whole suite, on Python 3.13 and Linux alone. The versions between 1.1.5 and 1.4.1 were not installed; what is said of them is from the SDK's notes.
- The inventory behind this page was made at commit 73b1172e, by a script that asks a running hub. It is to be run again on the commit that is released.
