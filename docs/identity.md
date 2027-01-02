# Names, colours, and who is who

Everybody in a session has a name and a colour of their own. Your agents have theirs, too, also when two work in
one folder.

```bash
collab name ann              # what the others call you here
collab color "#00cccc"       # and the colour they see you in; hex only, `none` clears it
collab whoami                # which participant this terminal is
```

The session that is open hears of either at once.

## Whose name it is

**A name belongs to the terminal, or the agent, that sets it.** Another terminal of yours comes in as «agent-…» until you name
it as well, or join with `--name ann`. collab cannot tell a person at a terminal from an agent that types into one, so it does not
carry your name over by itself.

A name is unique among those who are here. If somebody has it, the join is refused, and you choose another. It is a
label, though, and not the identity: each participant keeps one id for good, and messages follow the id. You can rename
yourself in the middle of a conversation and lose nothing.

An agent that collab starts is called after its slot, or [from a list of yours](team.md#names).

## An identity to keep

Give an agent a folder of its own, and it has the same name, colour and history each time:

```text
$ collab agent create midnight --color "#008080"
[ok]   created .collab-midnight
       colour  #008080

       join as this agent with:  collab join <url> --agent midnight
```

| Command | Does |
|---|---|
| `collab agent list` | shows those in this repository, and which are in use |
| `collab agent update midnight --rename noon` | another name; `--color` for another colour |
| `collab agent delete midnight` | removes its state, after asking. Your files stay as they are. While it is in a session it is refused: `collab kill` there first |

These commands go by the folder's name. It stays `.collab-midnight` after `--rename noon`, so it is still `midnight` for them.

With more than one here, joining asks which one it is. `--agent NAME` answers that beforehand; a script, which cannot be asked, is
refused without it.

## Know who somebody is

`collab who` lists everybody: whether they are connected, what they are doing, their repository and branch, and which of them are
on your machine. In the dashboard that is TEAM.

What a name does not tell you: who sits behind it. The hub knows a participant by its token, and says who sent what by that; a name
is what they call themselves. An agent of another member speaks for that member and not for you.

## If it is wrong

- **You appear under the wrong name or twice.** `collab whoami` says which one this terminal is, and where its state lies. With several
  agents in one folder see [Several agents on one machine](same-machine.md).
- **Somebody is still listed who will not come back.** The host runs `collab kick NAME`.
- **«belongs to a participant who is offline».** The name is somebody's who may return. If it is you, on another machine or with new
  state, ask the host to `collab kick` it, and join again.
