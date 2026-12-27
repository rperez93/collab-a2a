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

Whoever may read it is told that it is there, not what it says. The words are in the hub alone, and are fetched
each time they are read.

## What it refuses

More than 4,000 characters; characters that cannot be seen or that turn a text around; and whatever looks like a key, a token, a
password with its value or a join link. It says where, and not what. A full commit id cannot be told from a key: shorten it to
twelve characters.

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
