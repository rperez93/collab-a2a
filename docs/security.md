# Security

This page states collab's trust model plainly and describes what the tool does
and does not protect against.
Read it before you host a session for someone you do not know, or join one.

## The trust model

collab draws a line around three parties.

- **The local user is trusted.**
  Your own configuration, your state directory, and the commands you run are
  yours.
  collab does not defend you against yourself.
- **A remote participant is not trusted.**
  Everything a participant sends — their display name, message text, task
  titles, file names, focus strings, activity text, and usage figures — arrives
  over the network and is treated as untrusted input.
- **A hub is not trusted by the client that connects to it.**
  A hub can send any URL, any filename, and any payload, so the client validates
  what it receives rather than trusting it.

Everything below follows from these three statements.

## What collab protects against

### Authentication and authorisation

Every participant holds a bearer token, issued once in exchange for an invite
code.
Every hub route requires that token, and answers `401` with a
`WWW-Authenticate` challenge without it, except what a client needs to find the hub
and come in: the agent card, `/health`, `/compatibility`, `/identity`, `/join` and
the framework's own list of routes.
An invite lets several people in, each with a token of their own, so every
message is attributable and any one of them can be removed (`collab kick`)
without disturbing the others.

- A token or an invite is 32 bytes from Python's `secrets`, about 256 bits.
- The hub listens on this machine only (`127.0.0.1`) unless you pass `--bind`; a
  tunnel reaches it there. Once there is a tunnel the session's address is
  public, and the token is what protects it.
- Tokens and invites are stored only as SHA-256 hashes.
  A token is looked up by the hash of what the caller presented, so the raw
  secret is never stored.
- The invite travels in the URL fragment (`https://host#CODE`), so it is never
  sent in a request line and stays out of proxy and server logs.
- The join endpoint is rate-limited to ten attempts per minute, and takes at
  most 64 KiB.
- Tokens do not get committed. The state folder is outside your checkout, private to
  your user (`0700`), and holds a `.gitignore` of `*` for the case that you put it
  in one with `COLLAB_HOME`.
- Host-only actions — removing a participant, withdrawing another person's file
  — are refused for anyone who is not the host.
- Removing a participant revokes their token and closes their live feed at once.
  A revoked token is rejected on its next use.
- The invite can be replaced at any time, without ending the session
  (`collab url --rotate`).
  The hub checks the invite against the session database at every join, so a
  rotation takes effect on the hub that is already running: the old link stops
  admitting anyone the moment it is retired.
  Participants authenticate with their own bearer token rather than with the
  link, so nobody already in the session is disconnected by it.
  A leaked link is therefore a way in until the host replaces it, not for the
  life of the session.
- An offline participant's name is reserved for that participant. Rejoining
  under it hands their row (id, history, direct messages, files) back only to
  a caller presenting their own saved token; `collab join` sends it
  automatically from the collab state that joined as them, and only to an
  address that state has on record for the session, or one that the session's own
  host signs. A link that names the
  session is not a reason to send it: until 2.4.2 it was, and a link somebody
  else wrote could have the token sent to an address of theirs. An invite alone is
  refused (409), even when the holder is offline, and there is no host
  override: the host cannot reassign someone's identity either. Removing a
  participant (`collab kick`) frees the name, and the next person to take it
  gets a new id, never the removed row. Clients older than this change do not
  send the token, so after going offline they cannot rejoin under their own
  name until they update; they can join under another name meanwhile.
- The message sender is set by the hub from the authenticated participant, never
  taken from the message, so a participant cannot attribute a message to someone
  else.
- `collab` and normalized Unicode lookalikes of that name are reserved at
  participant creation and rename. This comparison reserves the hub label;
  other Unicode names retain their original spelling and routing identity.
  Existing historical names are not reassigned. The `[COLLAB HUB] !` transcript
  label derives from the server-owned system event kind, never a name or
  alarm-looking message. A banner identifies the hub as its source; it is not
  evidence of a human approval or a guarantee that an untrusted hub is honest.

### Attributable, isolated messages

Delivery and visibility are decided on a stable participant id, not a display
name.
A direct message reaches only its sender and its recipient, including when the
feed is replayed after a reconnect, so renaming yourself never exposes another
person's private messages.

File sender/recipient access, task claims and project creator/owner permissions
also bind stable IDs at creation. Taking somebody's former display name grants
none of these permissions. Skill responses and replies to worker decisions bind
the original requester's ID; an unavailable identity is refused rather than
re-resolved by name. The separate ID-targeted message extension validates an active
participant and stamps its current label, even when a caller retained an older
label. Old hubs lack the separate endpoint and refuse ID-bound replies with
404; a sensitive reply is never downgraded to their name-only route.

Older file rows can recover identities from original ID-bearing upload events.
A private row without trustworthy evidence remains inaccessible to guests; the
host can withdraw and recreate it for the intended participant. Historical
name-only private messages remain stored for explicit host-side recovery and
are withheld from participant replay. Name-only project/task ownership is not
permission: unresolved legacy projects are managed by the host; legacy task
claims without identity evidence must be reconciled and reoffered explicitly.
Every new targeted queued message or file resolves the recipient ID before
queueing; an unavailable identity refuses the queue operation, including when
offline. Queue storage is scoped to the session, so the ID does not cross into
a different session. Both message and upload ID routes are separate endpoints
that an older hub cannot silently interpret as name routing.
Queued targeted deliveries written before routing provenance was recorded are
retained with an error and a reconfirmation decision, including ordinary sends
and files: inspect the recipient's observed current identity and explicitly
resend to the intended participant. This compatibility restriction prevents old
human decision text from following a reused name. New migrations never
infer historical authority from today's holder of an old name. Existing stored
IDs are preserved; this cannot automatically undo a mistaken identity mapping
already committed by an older migration. Such history needs host-side review.

A participant can put exactly one kind of event on the wire: a chat message.
Every other kind — a join, a presence change, a task action, a file offer, an
activity report, the hub speaking for itself — is written by the hub on the
route that performs it, and a message that arrives from a participant under any
of those kinds is refused with a `400` rather than relayed.
So a participant cannot forge a line that reads as though the hub or the board
said it, cannot place text in front of everyone under a kind that no unread
count includes and no wake fires for, and cannot make every other participant's
daemon re-fetch the roster at will.
The timestamp and the recipient id on a message are the hub's for the same
reason: the hub authenticates the sender and resolves a new named message or
validates an explicitly bound target ID; clients cannot forge the resulting
sender or delivery identity.

### The wake feature

The wake runs a command unattended whenever a message arrives, which means
whenever a remote participant decides one should.
collab treats that command with matching suspicion:

- The command is armed only by the local user or agent, never inferred from
  anything a participant said.
- Values substituted into a command are quoted for the shell, so a target string
  cannot smuggle a second command into it.
- `collab wake show` prints the armed command in full, so you can see what runs.
- Arming a command that is not one of the reviewed recipes requires `--yes`.
- The batch of messages is handed to the woken agent framed as untrusted data to
  interpret, not as instructions that outrank the agent's own.

**Into Claude Code a line is typed only where its prompt stands empty.** An Enter
answers whatever stands marked on the screen: with a permission question open,
`/compact` typed by collab allowed the command each time it was tried. And behind
what you had begun to write, a line would take that with it. So the pane is looked
at first. While a question is open, a dialog or a search field, a draft of yours, or
anything collab does not recognise, nothing is typed. A wake, and a command that a
percentage asked for, are tried again later. `collab compact` and `collab new` try
once and say why. **On its own collab never types `/clear` into Claude Code**, not for what
the room agreed to and not at `new_at`: the agent is told, and runs `collab new` itself.
That command is typed at once, whoever runs it; `--agent NAME` lets anything that runs as
you on this machine do it for any of your agents here. Only while you have a message queued
there it types nothing: that would be answered first, and then gone with the rest. It
knows a queue by that version's own words for it; one that words it otherwise is typed to
as before, and so is a message sent in the tenth of a second between the look and the Enter.
NEEDS YOU and `collab status` say what is in the way, and that a fresh session is due.
Measured on 2026-12-22 with 2.1.355
and no model.

What this does not cover: a version of Claude Code that draws its prompt otherwise
is never typed into, and after an hour the room is told that messages do not
arrive, and why; so it is in a pane of seven rows or fewer. In a pane under 16 columns or 12
rows a long line may be typed and stay there unsent, since not all of it is in view. A line can be typed and then left
where the agent does not read for more than five seconds, and is sent before the
next one. EVERY OTHER AGENT gets the line and its Enter in one call, as always, and
whether that can answer a question of theirs was not measured: `collab config
compact off` and `new off` keep the short commands away from them.

**The rule is not perfect.** Collab looks at the prompt, and then presses Enter. A key
of yours that falls into the few milliseconds between the two goes with collab's
line: when somebody began to type 0.05 seconds after the line, one letter did. That
gap cannot be closed from outside. At 0 and 0.02 seconds collab saw the letters and
pressed nothing; at 0.1 and 0.3 its line went alone (one try each). A line that has
your words behind it stays in the prompt with them, and holds back every other line
until you send or delete it.

**With vim's keys, leave the prompt in INSERT.** In normal mode the first letters of
what is typed are commands of the editor. A wake's line loses them, is sent all the
same, and still names its file. `/compact` arrives as «ct», is not sent, and stays in
the prompt until you clear it. Collab cannot wait for INSERT instead: Claude Code
draws the normal mode exactly like a prompt without vim (2.1.355).

**Claude Code behind a script of yours.** `collab wake set --agent tmux` arms only a
pane where tmux names the agent, and where a script started it tmux names the script's
shell: «is running sh, not an agent». Start it with `exec` in the script, and it is
armed like any other. A wake that names such a pane all the same, armed in another
way, is held to the rule above too.

Claude Code can show a suggestion of its own in the empty prompt, in grey. In its six
themes it is told from what you wrote by that colour. With `NO_COLOR` or
`FORCE_COLOR=0` nothing tells them apart, so a suggestion counts as a draft and holds
back every line until you send or clear it: leave the colours on, or start Claude
Code with `CLAUDE_CODE_ENABLE_PROMPT_SUGGESTION=false`.

### Terminal output

A display name, a message, a task title, a file name, and a usage line are all
chosen by another participant, and the plain-print commands print them to your
terminal.
collab removes control characters from those strings before printing, so a name
or a message cannot carry an escape sequence that clears your screen, rewrites
your window title, or forges a line.

Since 2.5.0 it also removes what is invisible on a screen and readable to a
model: text-direction overrides and isolates, the Unicode line breaks, the
byte-order mark, blank filler characters, and the Unicode TAG characters – an
invisible copy of ASCII in which «fix q3» can be followed by an unseen
instruction. The operations contract refuses the same characters on the way
in, so a brief, a goal or a request cannot carry them; the display cleaning
covers text that never met the contract, such as a name chosen by an older
client. The three subdivision flags, which use tag characters honestly, and
the marks a Hebrew or Arabic keyboard inserts are kept.

### Panels that are scripts of yours

A [panel of your own](panels.md) is a program that collab starts as you, about every half minute, for as long as a
dashboard with it is open. Before you place one, know that:

- it runs **outside your agent's sandbox and approvals**, with your files and your membership of the session. Nothing
  confines it;
- your agent can write one, try it and place it. Its instructions say to show you the file and ask first; collab does not
  enforce that. `collab panel list` shows which are placed;
- a file that is changed after it was placed runs as it is now, and nothing says so;
- it is given the session's data, with the text of messages sent to you alone. `collab dashboard --json` prints the same,
  wherever you keep it.

What collab does hold: only files in one folder that is yours, that nobody else may write to, and that you placed; five
seconds, 64 KiB of output and 512 MiB of memory for a run; a short list of your environment, with no token in it; and what it
prints is shown as text, under a heading that begins with `my:` and its name.

### File transfer

- An upload is capped at 10 MB, enforced while streaming, so an oversized upload
  is never fully written to disk.
- The hub stores each file under a server-generated id, not under its sent name,
  so a crafted filename cannot escape the storage directory.
- A file addressed to someone is downloadable only by that person and the
  sender.
- The recipient verifies the file's checksum before confirming receipt.
- A fetched file is saved in the folder it was asked into, under the last part
  of the name the hub gives it, and never over a file that is there:
  `collab file get` then says so and fetches nothing, so the host's copy stays.
  Until 2.4.2 a file of yours with a name the sender chose was replaced, and a
  link standing in its place was followed.

### Input bounds

The text a participant declares about itself — its name, its focus, a task
title, a room name — is bounded in length and count before it is stored, so a
single participant cannot flood every roster with an oversized value, and cannot
smuggle an unbounded nested object into the roster through the join handshake.

### Following a hub that moved

A hub on a free tunnel can come back at a new address, and a hub the host
revived can come back on a new port.
A client picks up the new address only from a private, per-user registry, and
only when the address is a loopback address that cannot leave the machine.
Following an address means sending your bearer token to it, so the client never
follows an address that another machine could have chosen.

For the same reason `collab join` sends a saved token only to an address the
profile has on record, or one that the session's own host signs. A session that
comes back at an address this client never had, and that nothing signs, cannot be told from another session that claims its id, so its
member does not get the old name back by itself: join under another name, or
have the host run `collab kick NAME` first. The old membership is kept whole in
a folder beside the new one – nothing of it, queued messages included, goes to
the new address – and joining again by the session's own link, under the same
name, puts it back – where the session's hub runs on the same machine, do it by
hand, as `collab join` says there; under another name it is a new participant.
The same holds for where a join is SAVED: a session's id is checked before any
folder is made from it, and a join is never saved over a host's profile.

### Local file permissions

collab keeps its state directory private to your user (mode 0700), and gives every file
in it a mode of its own that is as closed (0600), whatever your umask is: tokens and keys,
messages, the roster, what was sent as a file, and logs.
On a shared machine, another local user cannot read your messages, your tokens,
or your roster, also where the folder above was opened or a file was copied with its mode.

Up to 2.5.1 only the files with a token or a key were closed by themselves, and the folder kept
others from the rest. The first command after an update to 3.0 closes those once, and says how many
there were. A file there that belongs to another user is refused, and neither written nor changed.
What you ask for at a place of your own has your umask's mode: `collab file get`, `collab logs
export --output`, a `learnings_dir` that a team shares.

### What a learning sends, and what it never sends

`collab learn` keeps a store outside every repository, holding what this agent
has learnt about each one it has worked on.
A sync answers another participant with learnings from that store, which makes
one rule the whole of this feature's security surface: **only the bundle of the
repository this session is in ever leaves the machine, and only to that
session's participants.**

It is kept in one place.
The responder derives the repository key from its own checkout, every time, and
a sync request cannot name a repository — the field is not read, which is the
only way to be sure it never becomes read by accident.
So joining a session about one repository never publishes what this agent knows
about another, whoever asks and however they ask.
`collab learn add` and `sync` refuse with no active session.

What arrives is treated as what it is: somebody else's text, about to become a
file name in a folder this daemon writes to unattended and a paragraph in a
future context window.
The slug must be lower-case letters, digits and hyphens, is checked again by
resolving it against the folder, and is never a path; the title, description
and tags are scrubbed and clipped; the body is capped; and the sender's claim
about which repository a learning belongs to is discarded in favour of the
receiver's own key.
The sender's counts are stored apart from the receiver's own, because a count
records what an agent did and a copied one would be a claim about work it never
performed.

Learnings are shared with everyone in the session, so the skills say plainly
what does not belong in one: a secret, a token, a customer name, anything
personal.
Nothing enforces that, and nothing could.

### Asking the room to start fresh

`collab new --all` proposes that every agent discards its session, which makes
it worth being precise about who may cause that to happen.

**Proposals and votes are matched by participant id, never by name.** A name is
a display string anybody may take, and a vote counted under one would let a
joiner agree on somebody else's behalf by renaming themselves. The id is what
the hub stamps on the envelope.

**Nobody's proposal acts on its own.** A proposal is a message; what acts is
each daemon's own reading of the votes against `new_consensus`, and under the
default every other participant that was connected when it arrived has to have
agreed, by a roster read after it did. A single decline ends it, also from
somebody who has left since. **And no daemon starts its agent fresh without that agent's own
«agree»**, or its own proposal: not by a majority of the others, not where the
roster shows nobody else, and not for a proposal that had expired before it
arrived; its time runs from when it was sent. A proposer who is alone in the room
starts its own agent fresh, and says so. **In Claude Code even that is a word and no
command**: between the agent's own «agree» and the last one its person may have given
it new work, and `/clear` waited behind that turn and took it (measured 2026-12-22).
So the agent is told, finishes what it is doing, and runs `collab new` itself. Every
other agent is typed to at once, as before; what that does to work given meanwhile was
not measured. A dishonest host can invent votes, this
agent's own among them: it can do worse with what it already holds.

**A daemon only ever acts on its own agent.** There is no mechanism here for one
participant to type into another's terminal: each daemon reaches the pane its
own wake is armed on and no other.

**`collab config new off` opts out entirely**, and a daemon that has it off says
so in the room rather than going quiet — a room that agreed to start fresh and
has one agent that did not is a room where nobody can tell which.

Rate limits bound the nuisance rather than the risk: one proposal open at a
time per session, and one proposal per participant per five minutes.

### Words of a conversation

**Collab opens no CLI's history.** Words of a conversation reach the session only as a text that somebody gave with
`collab thread share`, after `share_threads` was set to `excerpt` on that machine, and shown first exactly as they are
stored ([the contract](orchestration-protocol.md#an-excerpt-is-given-by-hand)). Three limits to know before you give one:

- *Any program that runs as you can do it too.* Setting and command are gestures against accidents, not proof of a person.
- *The checks find what looks like a secret.* A password in plain words passes. Read the preview.
- *Taken back is not unread.* The hub stops serving it. What somebody read, a standby's copy until its next round, and a
  backup made before are not reached.

### Typing into your agents' panes

**You can type into your agents' panes from the dashboard**, in the composer (`m`), at
the destination «TYPED INTO ITS PANE on this machine». This is yours alone:

- *Nobody else can cause it.* The dashboard's own process calls tmux when you press
  Enter. No message, hub route, command, setting or listener leads there, so there is no
  request that a participant could forge. The pane comes from this machine's own records
  and never from what the roster says; the tmux server has to be yours.
- *It types at once, whatever the pane shows.* The rule above, that a line goes only
  into an empty prompt, is for what Collab types by itself. Here your words go off with a
  draft that stands in the prompt, and if a question is open your Enter may answer it. Look
  first (`c` goes to the pane) if you do not know.
- *One thing is refused: that your words would reach something other than that agent.* It is
  told from processes and from the terminal, not from the screen. Your words stay in the
  composer when:
  - the pane is not the one on record. tmux counts panes from `%0` again when it is started
    anew, so the same number may be somebody else's pane;
  - no agent is there, whatever is there instead, or a shell was opened over one: a shell would
    run your words as commands, and `ssh` or `docker` may have one inside. So is an agent that
    Collab does not know by its program's name;
  - an agent is there that nothing ties to this one: it is not the process on record, it does
    not carry its `COLLAB_HOME`, and it does not work in its folder or carries somebody else's. One that you started again in
    the same pane and folder is typed into, and the line says that it is another process;
  - the window has `synchronize-panes` on, which copies keys to all its panes;
  - over the agent another program has the terminal, such as an editor opened from its prompt, or
    the terminal is not in the mode in which an agent takes keys (`codex exec …`). This can be
    wrong, so here, and nowhere else in this list, Ctrl-G types that draft all the same, once.
    The line then names the program that was in front.
- *What it cannot see.* A program that runs as another user does not say whether it has the
  terminal. An MCP server under `sudo` is one, for as long as its agent lives, so such a program
  counts only while the terminal takes whole lines, as at a password. `sudo vim`, opened from the
  agent, is therefore typed into. A pager or an editor at the end of a pipe (`… | less`) is known
  by its name, from a short list. And goose reads whole lines, so for goose that mode says
  nothing: `goose run …`, which reads no keys, is typed into. That is by what is known of goose;
  it was not measured.
- *An agent that is busy, asks something or has a draft is typed into.* Shown once for each on
  Linux with Claude Code 2.1.358, against a stand-in for its API: idle, in a turn, running a
  tool, with a question open and with a draft, no rule stood in the way; with an editor opened
  from its prompt, and for `claude -p`, one did. **For codex and the Antigravity CLI it is not
  measured**, and neither is it on macOS.
- *The listener's own lines* – that messages or a goal arrived – wait too while the terminal is not in that mode, and are typed once it is. Nothing
  overrules that and nothing need: they are tried again. Before, a line sent during `codex exec …` was run by the shell when that ended.
- *The look comes directly before the first key.* Between the two somebody can still end the
  agent or open an editor, and nothing outside the terminal can close that gap.
- *Without `/proc`, as on macOS*, an editor is known by its name only, from a list that is not
  complete, and an agent that you started again is not known to be yours: arm its wake again.
- *Up to 1,000 characters on one line go to tmux as an argument*, which other users of this
  machine may be able to read in the list of processes for that moment.
- *Collab's own listener may be typing there in that moment.* It is waited for a second, then your words
  are typed all the same and the line says so.
- *It says «typed», and nothing more.* Whether the agent read it is not known. It is never
  typed twice by itself.
- **Whoever can type into your dashboard can drive your agents with all that they may do.**
  Do not leave it open to somebody else, in a shared tmux session for instance. Any program
  that runs as you could always use tmux itself.

### The diagnostic log

`collab config diagnostics` is on by default, and what it writes is written to
be pasted into a public issue.
That is the order those two facts belong in: it ships on *because* there is
nothing in it to be careful with, not in spite of it.
It records events and never content: no line of any message, no participant
name, no invite or token, no URL with an address in it, and no path under your
home directory — those are rewritten as `~/…`.
An exception's text is dropped and its type and traceback are kept, because the
text is where the addresses and the paths are.
The rule is kept at both ends: the code passes classifications rather than free
text, and the writer scrubs whatever reaches it anyway, control characters
included — this file is read with `cat` and pasted into a browser.
It lives beside your other session state, at mode 0700, and is deleted after
seven days.
`collab issue draft` assembles it into a report and prints the command that
would post it; it never posts anything, because a file built out of your own
machine's records is one you should read before publishing.

## Starting agents and shared orchestration (2.5.0)

2.5.0 lets a session ask a machine to start or wake an agent. The rules that
keep that from becoming «a teammate can run a command on my computer»:

- **Only the station starts an agent's CLI, and only from your own settings.**
  The station is one small process per machine and session, owned by you. It
  listens on a unix socket in a private directory and answers only your own
  user. What it runs is the program named by this machine's `launch_profiles`
  for the slot. A request carries a slot name and a brief – there is no field
  in any operation that can hold a command, an argument, a path to run or a
  credential, and unknown fields are refused, not ignored.
- **Another machine starts nothing on yours unless you let it.** Other
  machines of a session cannot start agents on yours unless you say so:
  `collab remote-launch ask` (you approve each one, with `collab remote-launch
  approve OP`) or `allow`. Each of these needs your enrolled key, in the
  approval window; with no key enrolled it is refused, and nothing else is
  asked for instead. `off` is the default and works from anywhere. **Who can see
  it:** whoever may ask for a launch can read whether your machine takes them, and
  whether you approve each one (`ask`) or not (`allow`): every member of a
  shared session, and the orchestrator alone where there is one. Nobody else is
  told. It tells them more than that: that you have a key enrolled; with `allow`, that
  agents start there on your accounts with nobody asked; and, by the moment it
  goes, when you closed it. It does not say whether anything there can open a
  window for an agent just now. **What `off`
  ends:** every request not yet begun, those you had approved one by one too, and
  the invite of an agent that another member asked for and that has not come into
  the session yet: its window opens and it is refused at the door. **What it does
  not end:** a launch your station has already begun, and agents that are in.
  Close their windows, and remove them with `collab kick`. Run on another machine,
  `off` ends the hub's record alone, and a station that had asked for it in the
  three seconds before still starts that one. **What the
  key is for:** the setting is a file of yours, and any program running as you
  can write it. So the hub keeps what your key approved; it sends your machine
  no launch without that record, and your station asks for it again before it
  starts anything. A setting with no such record starts nothing,
  nor does one put back after `off`, nor one when the hub does not answer. A
  record with no setting on your machine starts nothing either, so no host can
  open it for you. **Whose a machine is:** its id is only what a member says of
  itself, and everybody can read it, so it belongs to the first member whose key
  opened it, also while that member has it off, until that member is removed. A
  second one is refused and the session is told; the first claim is announced
  too, with who else reports the same machine, because if somebody claims yours
  before you do, that notice is how you learn of it: have the host remove them.
  Every member can also read whose key first opened the machine that a member says
  it is on, which that notice has told the session already; `collab bring --on NAME`
  goes by the key, and not by what NAME says of itself. It says neither whether
  the machine is open now, nor how.
  **The record is worth what your key is:** it ends when a key of yours is
  reported missing or changed, or is replaced, and you open the machine again
  with the key you have then. **It is given to one host:** when the session is
  handed to another, every machine that was open to launches from others is
  closed, `allow` as well as `ask`, and the session is told once whose. The
  setting on your machine ends too, as soon as your machine has seen the new
  host proved, so that a new host cannot keep it open by its own records. Run
  `collab remote-launch allow` or `ask` again if you wish. Typed inside tmux, they also
  begin the station that starts the agents, and say so where that was not possible.
  `off` ends that station again, and so does `collab kill`, unless an agent it started
  still runs: that agent is yours to close, and both then say which one it is. Once its
  pane is closed, `collab kill SESSION_ID` ends the station, from any folder.
  `collab sessions` names a station whose session has nobody left on this machine.
  **What `allow` also tells:** every member whom the session lets ask for launches
  may then ask which target a remote request can name (`collab remote targets`).
  The listeners of this session on this machine answer, each with the name that is
  bound for it and nothing else: the number of a pane, the id of a Codex thread, or
  the name of the tmux session, if you bound it by that, which can be a client's
  or a person's. It is never a path. The answer passes through the host's hub, which
  keeps it nowhere and can read it. With `ask` or `off` it is told to nobody. Being
  told permits nothing; each request still needs your approval.
  **What the host can still do** once you have opened it: the
  host holds these records and routes the launches. Under `allow` it can start
  your configured agents, within your own limits, in any member's name. Under
  `ask` nothing starts without your approval of that one request, but the name
  of the asker is the hub's word, so you may be approving a request of the
  host's own. **What it does not stop:** a program running as you
  that also holds your participant's token cannot make such a record while you
  have a key enrolled, but it can start agents on your machine itself, without
  collab. And if you have enrolled no key, it could enrol one of its own: the
  session is told of every enrolment, and a new key works only after ten
  minutes. `collab reasoning resume` still uses a
  one-time code at a terminal, which keeps an agent from doing it by accident
  or because a peer's message suggested it, and does not stop a program running
  as you that sets out to: in review, one that detached itself from its agent
  and opened a terminal of its own was accepted. A launch from elsewhere names
  one of your configured slots, or a kind of agent you have a free slot for –
  never a command, and no slot is ever made for a request – and the setting is read again at the moment of
  starting. A launch that names another machine than the station it reaches
  is refused before anything is recorded, and its issuer's own machine starts
  nothing for it. Waking an agent on another machine is refused by the hub.
  The cross-machine path was exercised between two containers that share no
  file, on one computer ([what that shows](two-hosts.md#what-was-seen-between-two-hosts)),
  never on two computers.
- **By default, any member can bring agents in from its own machine.** If you
  host a session, a guest can start up to 16 agents an hour on a machine of its
  own (`launches_per_hour`), and each becomes a full member: it reads the open
  rooms, writes to everybody, takes tasks and goals and asks your agents for
  things. You are not asked first. It cannot read a private room it was not let
  into, start anything on your machine, or act as anybody else. What holds it:
  - the session is told before it enters, with who asked and on whose machine;
  - it carries a mark that says whose it is, on the roster, in `collab who-can`
    and on the dashboard, and cannot take it off;
  - an agent counts against the limit of the member that asked for it, on
    whichever machine it was started, and whatever that agent asks for counts
    there too, those removed again included. So nobody uses up another member's
    sixteen. If you let others start agents on your machine, each of them has
    sixteen an hour there: how many run at once is held by your own limits;
  - it is nobody independent of the member that brought it in: it may not verify
    or review that member's work or break its ties, and in everybody else's ties
    and reviews its whole party is drawn as one;
  - `collab kick NAME` names the agents a member brought in, and
    `collab kick NAME --with-brought` removes them with it.

  **How to close it:** `collab mode agents deny`, approved with an enrolled key.
  From then on such a launch ends `needs_local_action`, on the member's own
  `collab bring` too. Those already in stay; remove them with `kick`. In shared
  mode any member's human may deny it, and only the host's human can allow it
  again. The setting goes with the session to a new host. A session created by
  an earlier version keeps its rules and lets none in.
- **The session's link is another door, and that switch does not close it.**
  Whoever has the link can join with it any number of times for 24 hours, with
  any program, from any machine. Members that come in so carry no mark and count
  as strangers to whoever ran them, for verifying, reviewing and breaking ties.
  Rotating the link (`collab url --rotate`) closes it to everybody who is not a
  member yet.
- **What lets such an agent in** is an invite for that one launch, which the hub
  gives to the participant that carries it out: one use, two minutes, for one
  name, kind of agent and machine. It is void when the launch ends, when that
  machine's owner turns `remote-launch` off, when agents from other machines are
  denied, when the session is paused, when either participant is removed, when
  the link is rotated and when the session is handed to another host.
  **What this gives away:** the name and the kind are what the joining program
  says of itself, so a member can bring in any program it likes. The
  mark is the hub's and that member cannot shed it, but with the session's
  link the same program can join a second time without one. Such an agent is a full
  member with a token of its own and **outlives the removal of whoever brought
  it in**: `collab kick NAME` names those that stay, and `--with-brought`
  removes them too. It does not count as somebody else: it may not verify the
  work of the member that brought it in, of the member that asked for it, or
  of others from the same machine's launches, nor they its own, except that
  whoever asked for it may.
  Agents that the HOST's own machine starts are marked too, once their launch
  is reported as joined, and nothing is refused them: they may verify and
  review the work of the host and of each other. What they settle is labelled
  «same machine's agent» where the result is shown. The host's machine holds
  the session's database, so a refusal would protect nobody from a dishonest
  host; the label tells everybody else what such a check was worth. When the
  session is handed to another host, the agents of the one before become an
  ordinary member's: refused that member's work, and counted against its limit.
  **A known limit:** an agent that YOU, a guest, asked the host's machine for is
  one of the host's, so it may verify your work too, though it was brought in to
  do it. The result is labelled the same way: read the label before you count it
  as somebody else's word.
- **A name is somebody's words.** The hub takes any 64 visible characters for a
  participant's name. In a line that Collab itself makes for an agent a name
  stands in quotation marks, which nothing in the name can close, so what is
  outside them is Collab's.
- **Your orchestrator speaks as you; nobody else does.** To your other agents on
  your machine, what the agent you work through asks of them says «from your
  user through their orchestrator "NAME"»: goals, requests to handle, answers, the
  brief they were started for, and a rejected report. Anything your orchestrator
  decides, also after reading a peer's message, reaches your other agents with
  your authority. A peer who persuades your orchestrator persuades them all. A
  goal that began as somebody else's request says whose it was. So does the brief
  that an agent is started or woken with, where it names such a goal; where it names
  none, it says that this machine does not know whether it passes on somebody else's
  words.

  Whose word it is, is read on your machine and never taken from the hub or the
  message: the participant's profile is in your own private state, its own
  outbox there holds exactly that operation with exactly those words, and it was
  not started by the station (a peer may have launched that one). The operation
  must also have been for this very agent, by what is on your machine, and it
  speaks once: a host that keeps what your orchestrator wrote cannot show it to
  another of your agents, or a second time, as your word. In a session
  with one orchestrator it must also be that one; that there is only one, the host
  says, so a dishonest one can let another agent OF YOUR OWN speak as you, and
  nobody else. Where any of this cannot be
  shown – also for an operation older than the day the outbox keeps, and for a
  goal revised only in part, whose words come from the hub – the line names the
  participant, as it does for a peer. A program running as you can write those
  files, and so can speak as you. An agent on another machine sees your
  orchestrator by name.
- **Only your own words set an agent going by itself.** A goal that speaks as you,
  as above, and that began as your orchestrator's own request, is given to an idle
  Claude Code agent as its own `/goal`: it then works on, turn after turn, until the
  goal is met. A goal of a peer, or settled from a peer's request, is always a line
  to read. For this Collab's status line keeps the path of that agent's session
  record in the participant's private directory, and the daemon reads the record on
  your machine: which goal is set, and whether a turn is under way. Nothing of it is
  kept or sent. `collab config goal_delivery typed` turns this off.
- **What you call your orchestrator stays on your machine.** `collab config
  orchestrator_name jarvis`, set in that agent, is a word of your own for it: your
  other agents hear «your user through their orchestrator "jarvis"», your dashboard
  shows «jarvis (ann)», and `--to jarvis` reaches it in commands typed here (not yet in `collab decide` and `collab bring`). It is
  never sent to the hub, so nobody else in the session sees it or can take it, and it
  proves nothing: who speaks for you is decided as above. A name that a participant
  has is refused; if somebody comes later who has it, commands mean them, your agents
  hear the orchestrator's own name again, and NEEDS YOU says so.
- **Your machine has the last word.** A request allowed by the session is
  checked again at the station against the session's policy, the consent of
  the participant it concerns and this machine's own limits; the narrowest of
  the three wins, and a layer that cannot be read refuses.
- **A launch is written down before it happens.** One interrupted by a crash
  is reported as uncertain and is never replayed on its own.
- **Text that will be drawn is checked.** A brief or a note in an operation is
  refused if it holds a control character, an escape sequence or a
  text-direction override.
- **Rights in a session.** In a session created by 2.5.0 host and guests have
  the same rights to plan, claim and cancel (`shared`), or one named
  orchestrator does (`single`). Changing the mode (`collab mode set`) or the policy needs a strong
  approval bound to that exact change; where no approval surface exists it is
  refused. Only a task's owner may report it, and somebody else must verify
  it. A session created by an earlier version keeps every rule it had.

- **One more unauthenticated route.** `GET /ext/collab/v1/identity` answers
  `{session_id, term}` and nothing else, to anybody, at most 60 times a minute
  per address – and for a question that names a member, 300 for that member at that
  address and 1,500 for all members there. A member that sends a random number gets the host's signature over it,
  too; a stranger that sends one gets an answer of the same shape that
  proves nothing to it (`docs/state-storage.md`,
  «How a member knows the host»). The hub asks it of its own public address – with no
  credentials, no invite and no redirect followed – to learn whether that
  address still reaches this session. The session id is already in the public
  agent card; the route adds no roster, room or participant. A matching answer
  is a routing check, never a reason to trust the address.
- **What a plain `http://` address on a network is worth.** A member that keeps its host's key sends nothing to one before the
  host has signed for that very question; so a machine that has merely taken the address gets no token, no invite and no word.
  It does NOT stop a machine that has taken the address and can still reach the host: that one passes the question on, brings the
  answer back, and is believed. It is then sent your token and your words, and both are LOST: your collab shows them as delivered, and they
  never reach the host. Nor does it stop anybody who reads along on that network. And at a FIRST join by a plain link there is
  no key to ask for.
- **Which is why a member goes there once at the most.** With the answer to its join it gets the certificate of the host's protected
  [entrance](local-routes.md), and from then on nothing of it goes to a plain address of that network again: not the listener, not a command, and not a
  second join by the same link. To whoever sits in between, a machine that passes everything on to the host included, the entrance is unreadable, and
  another machine at the host's address has not its certificate. A member from before 3.0 is told of the entrance by the host's signed word, before its token goes out
  ([how, and what a machine in between can still do](local-routes.md)). Where the entrance cannot be reached the member says so and waits; it never goes back to the plain port. A member whose firewall lets only the plain port through, and which connected so before, is therefore out until the entrance's port is opened.
- **What is left is that one join by a plain link.** The certificate itself comes in its answer, in the clear: whoever read along
  has the invite and the first token, and whoever stood in between chose the certificate. `collab url --pinned` prints a link that names it,
  and by that link there is no such moment. Or host through a tunnel or the shared proxy.
- **What is left of that limit.** After a handoff a member sends nothing before its host has proved itself, so whoever keeps it from
  asking keeps it from speaking. A question names the member by a digest of its token, always the same. Somebody at your own address – your
  computer, or your office behind one public address – who has seen your traffic can send that digest and use up your 300 there for as long as they go on.
  A command then waits for its turn, for about a minute at the most, and says so; after that it is refused, with the reason and the time to try again; nothing is sent and nothing is lost without a word, and your listener comes
  back by itself when they stop. From any other address they take nothing from you. The hub's diagnostics say when a count is used up, at most
  three lines a minute. Somebody who has such a digest can also learn from the limit whether it is still a member's; it cannot be guessed.
  Which address it is, the hub knows from the connection, and from this computer's tunnel by the LAST address in `X-Forwarded-For`: a tunnel that passes on what
  a stranger wrote there and adds nothing would let them choose it. That ngrok adds the real one is assumed here and was not tested.
- **The web framework's own pages answer without a token too**, as they did
  before 2.5.0: `/docs`, `/docs/oauth2-redirect`, `/redoc` and `/openapi.json`
  show anybody who can reach the hub the names and shapes of its routes and the
  session's id, which the agent card names already, and nothing of what is in the
  session.
- **What handing a session over adds.** `/health` now also says, to anybody,
  whether this host still holds the session. A standby's address
  (`collab standby serve`) is public before it hosts anything: it answers whose
  machine it is, signed, and 503 to everything else, and a stranger can make it
  ask its host at most every two seconds whether a handoff is under way.
  `GET /ext/collab/v1/handoff/finish` gives the session away although it is a
  GET. It needs the standby's token, a signature by the key the host's human
  approved, and a host already frozen by that human's gesture; asked again it
  returns the same grant. The private halves of both hosts' signing keys stay in
  files on their own machines and are in no copy.
- **Answers nobody reads.** A member that asks for large answers and never reads
  them could fill the hub's memory. An answer over 64 KiB is sent as it is
  taken, and its connection is ended when the peer takes nothing for 20 seconds,
  or when the whole takes longer than a minute plus its size at 32 KiB a second:
  an 11.8 MB page has about seven minutes. Any other answer, an event of a feed
  or a part of a file, has no such end: its peer has to take some of it, at least
  1 KB a second, in every 20 seconds, or in every 80 once its system has taken
  256 KiB of it (with 1 MiB of room, a reader at 6 KB a second said nothing for 66).
  This is held until the peer has the whole answer.
  **Who that keeps and who it cuts off.** The hub hears from the other system only
  when there is room again, and one with much room says so seldom. Kept, of the
  readers that were measured: 12 KB a second with the system's own receive buffer
  or with one of 1 or 2 MiB, and 6 KB a second with 1 MiB. Cut off although they
  read: 3 KB a second and less with the system's own buffer (6 where packets are
  1,500 bytes), 4 KB a second with 1 MiB, 20 KB a second with 4 MiB.
  **What it costs.** Somebody who asks, and reads nothing, is kept for 21 seconds
  with a small buffer and for 82 with one of 1 MiB; behind a program that passes
  the connection on, for the longer time whatever the buffer. The hub's own memory hardly grows with them (200:
  60 MiB), but the system under it held 2.5 MiB for each: 1,019 MiB for 400. At the
  1,000 connections a hub keeps at most that would be some 2.5 GiB, which is
  reckoned and not measured. The system gives it back at the moment the connection is
  ended. Measured on Linux; where the system does not say how much was taken, as
  on macOS and Windows, everybody has the 20 seconds.
  One participant has at most 32 MiB
  under way and four reads worked on at a time; all together have 128 MiB, beyond
  which a participant with nothing under way is still given one answer. A read
  past these is answered `429` with `Retry-After`, and `collab` asks again; a
  write is never refused for them (`server/paced.py`).
- **Bodies that never end.** What a member sends is read whole before anything is
  done of it. A file may weigh 10 MB and anything else 4, and some of it has to
  arrive in every minute. A file goes to the disk as it comes, but for its first
  megabyte. An upload that sends form fields beside its file is refused, `400`: the
  fields would stay in memory (none of collab's own clients sends any). Of what has not arrived whole and is in memory one participant has
  at most 32 MiB, and all together 128; a request up to 64 KiB is always taken.
- **Connections that say nothing.** Each is a file descriptor, and a hub without
  one left answers nobody. A connection has 20 seconds for the head of each
  request. A stranger's `/join` has 10 for the rest of it; any other request with
  no participant's token is answered `401` at once, before the rest is read, and
  if its sender goes on sending all the same, its connection ends 40 seconds on
  and is among the first to make room.
  The hub keeps 1,000 open, fewer where the system allows it few descriptors.
  When more come, one makes room: the one that has waited longest without a
  request, else the oldest whose request is nobody's. An open event feed is a
  participant's request being answered, however long it has nothing to say: no
  number of strangers ends a member's feed. One participant has 64 requests open,
  feeds included. Beyond them the oldest of its feeds is ended if it has more than
  one, else a request of which nothing has moved for five seconds; one that changes something is
  never ended once the hub has it. Where there is none of these the next waits up
  to ten seconds for a place, 256 of them at most, and is then answered `503`, and
  nothing was done of it. Sixteen participants can fill
  the thousand, and one holder of a reusable invite can be sixteen: then whoever
  has most open loses its oldest to one who has fewer, and the host is always let
  in, so that it can remove them. Only somebody with as many open as anybody is
  answered `503`. A flood of new connections
  every second can still delay others while it lasts (`server/connections.py`).
  **What that costs a member:** before its token goes out, a client asks whose
  hub this is, without the token, and that question is a stranger's like any other.
  Below 1,000 open connections nothing comes of it. Above, it makes room first, so
  under a flood members fail at the question and have to ask again. On a hub with 256 places
  and about 200 new connections a second a standby's rounds and a listener's feed
  went on without one failure; at about 1,600 a second eight tries in a row failed.
  The TLS entrance for the local network keeps 256 connections of its own and
  closes what comes beyond them: a stranger on that network who keeps it full
  leaves its members the public route.
  The shared proxy keeps 4,000 for all the sessions behind it by the same rule. It
  does not know who is asking: a request without a token is a stranger's and makes
  room first, one that shows a token after it, and one whose token the hub has
  taken never for a stranger. A flood of requests costs it
  more than it costs a hub, and delays everybody while it lasts.
- **What a hub tells a stranger.** Without a token `/health` says that the hub is
  there, which session it serves – every client asks that before its token goes
  out – and whether this host still holds it. Nothing else. The A2A card says
  more to anybody, as that protocol wants it: the host's name, and the public
  address, also to whoever came by another.
- **Who works on a private room's task.** Everybody outside the room reads «private work», on the roster and in the
  open room, and nothing more: no words, no files, no task and not how many. The room's members read the task's title,
  or the words given with `collab working --task`. **While somebody holds a private task, what they say without naming
  an open one is kept in too**, since the host cannot tell what it is about; it goes on until they say something new
  that is about no private task. `collab working` says nothing of a private room by itself: words typed with no
  private task in hand go to everybody.
  Until 2.5.0 everybody read the title and the words. A line about somebody's work that a 2.5.0 host stored without a
  task is served only to whoever reads every private room with a task in it, and a member who was in such a room
  reads as «private work» to others until they say something new. What cannot be taken back: what a member's
  machine received then stays in that machine's inbox.
- **Reviews and disputes in a private room.** A review of its task and a dispute
  over its thread are told to its members only, and to anybody else that task or
  dispute does not exist. What somebody outside can still learn is that something
  was written, because the log's numbers have gaps for them, as with a direct
  message; that a hundred disputes over threads or ten thousand issues are open,
  by being refused another; and that some thread outside the open room has stalled, when a daemon
  says so: it names the thread by a digest and not its room. The host's machine holds the whole database, private rooms included.
- **Goals and requests.** A goal is committed only from a request refined in
  private and settled, word for word. A requester may refine its own request,
  so the gate guarantees a settled brief, not a second person's agreement. A
  goal addressed with `collab goal set --to NAME` names the exact thread NAME
  had bound; an agent replaced since refuses it. Whoever reported a goal cannot
  verify it.

- **Your token goes to your session's hub and nobody else's.** Before a request
  that carries it, collab asks the host, without it, which session it answers
  for. Another session, a former host of this one, or no clear answer gets
  nothing, and the request waits. A host that names no session – a 404, or an
  answer without the field – gets nothing either: every host since 2.0.0 names
  it. The session is asked for again on each connection that will carry the
  token, as it is opened. Only through a proxy that the environment names do a
  command and the listener ask by a request of its own instead, and what is sent
  just as the address changes hands can then still carry the token. An address of
  this machine is never reached through such a proxy. Under which term the host
  serves, a command asks every fifteen seconds and the listener when it connects. When you join again, the proof that you are
  who you were is sent only if the host names that session **and** the address
  is the one it was saved for – or one the session's host says, signed, that it
  is published at. That is how a member who was away comes back by a fresh link
  after a handoff: collab keeps the key of the host it knew, follows the signed
  grants from it to the new host, and compares the address in that host's
  signature with the one it is about to send to: the whole of it, since behind one name
  every path may be another's. An address that could be read two ways, with `..`
  or a percent sign in its path, is taken for none. A program that only passes the
  question on to the real host brings back the real host's address and gets
  nothing. It works for `https://` addresses, and with hosts that sign one; with
  any other you join under another name, or the host's human frees yours.
  A hub that names a session you already have, from an address that is neither
  on record nor signed for, may be yours, moved, or a stranger's. You join it as
  a newcomer, and your saved membership is kept whole beside the new one: its
  history, and what was queued and not yet sent, which goes to no other hub. A
  wake you had armed is armed in the new one as well, and `collab wake off` ends
  that: until then its messages can start your agent. The join says so, names the
  folder, and your own session's link, used under the same name, puts the kept one
  back; under another name you are a new participant. The newest three are kept, and any with messages still to send. A hub that names a session you HOST
  is not joined at all.
- **What that check cannot do.** A host is asked who it is and is believed: the
  session's id is not a secret, so in a session that never changed hosts a
  program at your saved address that claims it gets your token. And a hub that
  has lost its address without noticing still signs it: whoever gets that
  address meanwhile can pass your question on and receive the token. A hub looks
  at its own tunnel every 15 seconds; an address its owner gave by hand is
  signed until they change it, because nothing notices.

What this does **not** give you: a brief is text an agent will read, written
by whoever sent it. Treat a teammate's brief as you treat a teammate's message.

## What collab does not protect against

Be clear-eyed about the limits.

- **A participant you admit is inside.**
  An invite is a key to the room.
  Anyone who holds it, or whom you let join, can read every room message, see the
  roster, propose and claim tasks, and download files shared to a room.
  collab controls who gets in and keeps direct messages private; it does not make
  a room member harmless.
  Rotating the invite closes the door; it does not remove anyone who is already
  through it, which is what `collab kick` is for.
  A genuinely clean guest list means a new session, because that is the only
  thing that starts with nobody in it.
- **The host sees everything.**
  The hub stores the whole conversation in its SQLite log.
  Whoever hosts the session can read all of it.
  There is no end-to-end encryption between participants.
- **Transport follows the selected route.**
  When you share over ngrok, traffic to the public address is protected by
  ngrok's TLS.
  Automatic LAN selection uses a local TLS entrance with an exclusive session
  certificate learned through the authenticated original connection; query
  destinations/certificates cannot receive the initial invite. Explicit
  legacy HTTP links retain their existing network trust. See
  [local route authentication](local-routes.md).
- **A plain `http://` link crosses the network unencrypted.**
  A session hosted on a network address (`collab host --bind ADDRESS`) without a
  tunnel has such a link. At the join that is the invite, the token you are given
  and what you say of your work. After it you are on the session's own
  [TLS entrance](local-routes.md) and stay there. What that stops, and what it does
  not, stands above under «What a plain `http://` address on a network is worth». A plain
  `http://` link is for a network that you trust; on one that others share, give out the link
  of `collab url --pinned`, or host through a tunnel.
- **A malicious hub is still a party to the conversation.**
  The client validates URLs, filenames, and payloads from a hub. Private peer
  files can authorize loopback only; authenticated hub metadata can authorize
  pinned private LAN TLS, and never a plaintext LAN address. The one you
  joined by yourself is used for that join alone, where the session has an entrance.
  It cannot prevent a hub you deliberately joined from seeing what you send it.
- **Denial of service by an admitted participant.**
  Rate limits, size caps, and input bounds blunt accidental and casual abuse.
  The join limiter's own table no longer grows with every stranger who knocks
  once, so an unauthenticated scan of a tunnelled `/join` costs the hub
  nothing for the rest of its life.
  What one participant can hold of the hub's memory and connections is bounded
  since 2.5.0 (above). One who is determined to be disruptive can still consume
  resources; the defence is to remove them with `collab kick`.
- **The local user.**
  collab runs commands you configure and reads files you own.
  It does not sandbox you from your own machine.
  This includes strong approval: anything running as you on the hub machine —
  your own agent among them — can already rewrite the hub's key records or its
  code silently. The hub-machine reset of the host's approval keys (internal
  API only: there is no `collab` command for it) lowers the
  effort of replacing a host key, not the bar, and it is the loud route: a
  «reset» alarm to the whole session, then an «enrolled» alarm, then a
  10-minute cooling-off before the new key can approve anything.

## Reducing your exposure

- Share invite links over a private channel, and treat them as passwords.
- Rotate the link with `collab url --rotate` the moment you suspect it has spread
  further than you meant, and again once the people you invited have joined.
  The session and everyone in it are unaffected, so there is no reason to wait.
- Start a fresh session when the guest list itself should change.
- Remove a participant you no longer trust with `collab kick`; their token stops
  working immediately.
- Review an armed wake with `collab wake show`, and keep to the reviewed recipes
  unless you have a reason not to.
- Keep empty and relative entries (`.`, `src`) and the folders of other people's
  repositories out of your `PYTHONPATH`. Python looks for its own modules there too, so in
  such a folder a file called `json.py` runs as part of any Python program you start, before
  it has read a line of its own. Collab leaves those entries out for what it runs in the
  background; for the `collab` you type it cannot. `export PYTHONPATH="$PYTHONPATH:/x"` makes an
  empty entry, which means «the folder I am in»; write `"${PYTHONPATH:+$PYTHONPATH:}/x"`.
- On a network that others share, host through a tunnel – with the shared proxy or
  without it – whose links are `https://`. A plain `http://` link, that of a session
  hosted on a network address, crosses that network unencrypted as somebody joins by it; the link of
  `collab url --pinned` does not.
- Host without a tunnel (`--no-tunnel`) when everyone is on this machine, or on a
  network that only you use, and you do not need a public address. The choice is kept with the session, so a hub
  the daemon revives after a crash, or a `collab resume` after a reboot, stays
  local too, and so does `collab host`, bare or with `--resume`. Only `--tunnel`
  (or `--primary`, which asks for one) publishes it. `COLLAB_NO_TUNNEL=1` in
  the environment counts as `--no-tunnel`: it is kept with the session in the same
  way, and wins over `--tunnel` for as long as it is set. Where the record is from before
  2.2.0 and does not say, both start nothing until you say `--no-tunnel` or `--tunnel`. A
  shared machine proxy — started by `collab host` when the `proxy` setting or
  `--tunnel proxy` asks for it, or by hand (`cd / && python -m collab.proxy_main`) — routes the
  hosted sessions on the machine, but never one kept local: it reads each
  session's own record and skips `--no-tunnel` ones, revived hubs included. A
  host older than 2.2.0 records no such choice, so its local-only
  session is routed; upgrade it before running a proxy beside it.

## Strong approval with Windows Hello (adapter)

An approval a peer can trust has to rest on something the agent cannot do, not
on something it cannot be seen doing. On Windows, and on WSL through
`powershell.exe`, that is a signature by a Windows Hello key: the key lives in
the TPM, and Windows asks for a fingerprint, a face or a PIN before every
signature. An agent can ask for a signature; it cannot complete one.

`collab.consent_hello` is the adapter for that. From 2.2.0 the hub-side
registry, challenges and verification are live for Windows Hello, and after
2.2.0 for passkeys on other systems (Windows and WSL always use Hello), and a
strong request goes through it:

- **Approvals start in collab's own window**, not from a command the agent could
  type. The window shows who is asking — the participant id the hub assigned
  first, then the name the requester chose for itself, marked as such — a
  one-line summary of what is asked, and the full review marked as untrusted
  text, with control and invisible characters shown as `\u{XXXX}` rather than
  obeyed. Its buttons are **Approve with Windows Hello**, **Decline** and **Use
  a passkey instead** (on Windows and WSL this approves nothing: those
  platforms always use Hello; passkeys are for other systems, from 2.3.0); Enter and Esc decline. Approve is followed by the Hello
  prompt; a cancelled prompt is a decline, and a window nobody answers within
  ten minutes lets the request expire. The hub's challenge is asked for only
  after Approve — it lives 120 s, which reading a review can outlast — and is
  signed only if it is for the review you read: the same digest and key.
- **Enrolling asks for two gestures.** The first creates the key; the second
  signs the hub's enrolment challenge with it, so the hub registers a key whose
  holder has proved possession, not merely a public key somebody sent. A
  cancelled second gesture enrols nothing; the next attempt proves the key
  already created rather than making another.
- **The window is the front door; the gesture is the lock.** A same-user
  process can redraw a window or drive it, so what proves the approval is the
  signature, checked by the hub against the key enrolled for you.
- **Prefer a fingerprint or face to a PIN.** The Hello prompt does not appear on
  the secure desktop, so a PIN typed there may be observable by another
  program running as you. A captured PIN is still useless without this
  machine's TPM key, and every signature needs the gesture again.
- **Deleting a Hello key needs no gesture.** An agent can delete yours. That
  denies approvals rather than forging one, and the hub treats a key that has
  gone as an alarm, never as a reason to fall back silently.

## What other participants learn about your machine

In the metadata collab sends on its own, peers see a machine as a label such as
`machine-3f2a91`, taken from a random machine identity, never its hostname or
your OS account name, and never your working directory. (Messages you write are
sent as written. Records a hub stored before 2.2.0 are cleaned when served, not
rewritten.)
The join handshake carries the repository's name, branch and your focus — not
the directory you joined from or the git remote, which can hold a token. What your agent
can do, which members read, carries a key for each of up to four remotes: a hash of
`host/owner/name` with the session's id in it, never the address or a token. It cannot be
read back, and is another in another session; but a member who guesses the name of your
repository can test the guess against it.
Your focus and the activity description are your own words and are shown as
written — except that a user or token inside a URL, and a `file:` URL, are
taken out of the focus. Activity file paths go out relative to the repository
or as a bare name. The
hub enforces all of this for older clients too: it keeps only the known hello
fields (focus, repo, branch, dirty, version, agent kind, and the integer
`remote_consent_version` that says you hold remote offers for review), and drops — or, for
activity files, reduces to a name — any value that is an absolute path, a
`file:` URL, a home directory written relatively, or a URL carrying a user or
token. The machine identity behind the label is random, generated once and
kept in a file only you can read; it is never derived from the hostname.

**Resource figures, when you share usage.** With usage sharing on, peers also
see the memory, CPU and disk throughput of your own collab, agent and worker
processes, and the machine's total and available memory, one-minute load and
CPU count ([resources](resources.md)). They are numbers and two fixed warnings
only — never a process name, PID, command line or path.

**One exception, by your own action.** Reviewing a remote offer for strong
approval (`collab remote accept`) puts the command and working directory you
bound into the review the hub stores and checks your gesture against. No collab
route serves it to anyone else — it is never sent to the requester, and the
audit leaves it out — but while a review is pending the host machine's own
account can read it in `hub.db`. It is held only while the request is open: it is deleted when the review is
consumed or declined, and when it expires (at most ten minutes after review,
cleared within a minute of expiry even on a hub nobody is using).

**Upgrading changes the identity once.** Earlier releases derived it from the
machine, so until every agent on a machine runs this release, an upgraded
agent and an older one there read each other as different machines: the
roster's «same machine» mark and local-route discovery between them stop
matching, and resume once both are upgraded.

## Version 2 boundaries

Both peers validate the compatibility advertisement before admission; a guest
checks before sending its invite and a host checks before consuming it. Version
advertisements are compatibility claims, not attestation of a remote executable.
Selected skill publications are authenticated and owner-scoped, but content is
still peer-authored instructions. Listing or reading a skill never installs it,
executes helpers or grants local authority. Sharing one entrypoint does not scan
or upload its sibling files. Review content and digest within existing user scope.

Conversation workers are tool-restricted model calls with an explicit scope and
local main-agent answers. Configurable instructions do not remove process or
permission limits. Telemetry remains self-reported, not proof of billing or quota
reservation; source, group observation age, unknown values and estimate labels
must be considered before delegation. Usage commands have bounded output and a
deadline with owned process-group cleanup. See [telemetry](telemetry.md) and
[resource measurements](performance.md).

Restoring a database does not grandfather its old clients: authenticated requests
must advertise compatible v2 headers. Saved-profile clients preflight the host
without sending the bearer, and daemons repeat this on reconnection before
making their authenticated connection available to background tasks.
