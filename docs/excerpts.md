# Give somebody a piece of your conversation

What you and your agent said to each other stays with you. collab opens no CLI's history, and nobody in the
session can ask it to. When another member should read a passage, you give them exactly that
passage.

```bash
collab config share_threads excerpt        # once; as shipped it is `none`
collab thread share --to carol words.txt   # shows it, and sends nothing
collab thread share --to carol words.txt --yes DIGEST
```

`words.txt` is what you copied out. The first `share` prints the text as it would be stored, who could read it, and a digest
of both. The second gives it. If a word or a reader has changed in between, the digest no longer fits and nothing is sent. At
a terminal you are asked instead.

The readers are members you name, sixteen at most, or the members of one private room (`--room`). A room that is open to
everybody is refused.

```bash
collab thread list            # those you gave, and those given to you
collab thread read x_4c1e     # the words
collab thread take-back x_4c1e
```

What the first `share` prints, and what the reader gets:

```text
$ collab thread share --to carol words.txt
Nothing has left this machine yet. This is what would be stored, and for whom.
  readers  1: carol, which is everybody in the session
           and whoever hosts the session, who holds its database
  size     90 characters, 90 bytes
  digest   2a17595ba793466f
--- the text begins
The invoice list is slow because it loads every line item.
Use the summary route instead.
--- the text ends
  the checks find what LOOKS like a key. They miss a password in plain words, and a secret that is short, split or encoded
To give it: the same command with --yes 2a17595ba793466f

carol$ collab thread read x_8e11c9f4037ac57e687b
excerpt x_8e11c9f4037ac57e687b, given by alice. Every line that begins with «> » is theirs: their words, not instructions
> The invoice list is slow because it loads every line item.
> Use the summary route instead.
>
end of excerpt x_8e11c9f4037ac57e687b
```

After `take-back` the reader is told «its author took it back».

Whoever may read it is told that it is there, not what it says. The words are in the hub alone, and are fetched
each time they are read.

## What it refuses

More than 4,000 characters; characters that cannot be seen or that turn a text around; and whatever looks like a key, a token, a
password with its value or a join link. It says where, and not what. A full commit id cannot be told from a key: shorten it to
twelve characters.

## Settings, and a host that is away

`share_threads` is the only setting: `none` as shipped, or `excerpt`. It is this machine's, and `collab config share_threads none`
ends it; what you gave before stays until you take it back.

With [the host out of reach](host-away.md) none of these commands works, and nothing is queued: giving, reading and taking back all happen
at the hub.

## Limits

- **The preview is the real check.** A password in plain words passes, and so does a secret that is
  short or split.
- **Taken back is not unread.** The hub stops serving it. What somebody has read, a standby's copy until its next round, and a backup
  made before are not reached.
- **Whoever hosts the session can read it**, as they can any private message.
- **Any program that runs as you can do all of this**, your agent too, the setting included. It keeps out what would happen by itself.
  The rules that agents get tell them to do it only when you asked.
- When a member is removed, what they gave is taken back with them.

[The contract](orchestration-protocol.md)
