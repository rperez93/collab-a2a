# Updating

```bash
collab update            # look for a newer release and install it
collab update --check    # only say whether there is one
```

It works out how this copy was installed – pip, pipx, uv or a checkout – and uses that
one's own command. Afterwards it renews what collab had put into your agents: the skills, and the
status line where you use it.

Coming from 2.x? That is a step of its own: [upgrading to 3.0](upgrading-to-3.md).

## Start again what is running

<!-- OPEN(r2): a listener that follows its files starts again by itself; written anew if after-250-listener-follows-its-files is on the line -->

An update changes files and not running programs. A hub goes on as the version it was started with. A listener does so only
until it next loses its connection: then it ends, for every agent on that computer that uses the same installation. So start both again.

**If you host**, for each session:

```bash
collab kill              # ends the hub; the session is kept, and its id is printed
collab resume ID         # brings it back on the address and port it had, under your name
```

Members on other machines find it again by themselves, unless its address has changed. The
link for joining is a new one.

**Everybody**, in every session they are in:

```bash
collab daemon stop
collab daemon start
```

## When it looks by itself

`collab host`, `collab join` and `collab start` look for a newer release first, because agents on different
versions can disagree. Without an answer within a few seconds the command goes on, and an
answer is kept for six hours. The status line marks a newer release with `↑update`.

| Installed | What they do about a newer release |
|---|---|
| From PyPI | install it, and start again by themselves as the new version |
| From source | ask at a terminal, and only name the command where nobody is there to answer: a checkout may hold changes of your own |

The second start uses the words that you typed, and it happens once, before anything is made or sent. You read
«collab was updated from 3.0.0 to 3.0.1: the command starts again as 3.0.1».

A bare `collab` can update too, as it begins to host. It has asked you something by then, so it ends with a sentence:
«nothing was started, and nothing was sent – run the same command again».

**In a script:** the exit status is that of the second start. A command that asks to be run again ends with status **75**, «try again»: the same line works the next time. Both
sentences are on standard error. `collab resume` never updates.

`--no-update-check` skips the look for one `collab host` or `collab join`, and `COLLAB_NO_UPDATE_CHECK=1` turns it off everywhere.

## A new major version

**It is never installed unasked.** A host of one major may refuse every guest of the other, so
this is a step that everybody in a session takes together. `collab host` and `collab join` name
the new version and stay on the one you have.

```bash
collab update                  # says what the step means, and asks
collab update --major --yes    # where nobody can be asked: a script, an agent
```

Before it asks, it says which sessions are open on this machine and which command leads back. An
agent asks its person first. Where the version you have has a newer release too, `collab
update` takes that one and only names the other; `--major` is what goes across.

## From source

```bash
collab update --yes
```

It pulls the branch you follow and runs `install.sh`, unless that branch is at another major
version. `git pull && ./install.sh` by hand has no such check. A checkout that stands at a tag
goes to the tag of the newer release.

`install.sh` can be run again at any time: it uses the `.venv` that is there and changes
nothing about your sessions or settings. The skills are links into the checkout and change with
it; if you installed them with `--copy`, run `collab skills install --force`.
