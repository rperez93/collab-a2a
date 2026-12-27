# How the pictures are made

The pictures and clips in `docs/media/` are collab running: a real hub, a real
launcher, real listeners, in a real terminal. They are made in a container, by a
script that is in the repository, so that whoever changes the dashboard can make
them again.

```bash
docs/media/make/make.sh /tmp/collab-pictures          # all of them
docs/media/make/make.sh /tmp/collab-pictures start   # one story
```

For a release, `docs/media/make/all.py --src TREE/src --head SHA` makes them all into a new dated folder, goes on where one
fails, and says which did, which picture no page shows, and which page shows one that no story makes. Where that tree has [`benchmarks/hosts`](two-hosts.md)
it makes the handoff between three machines too; `--hosts` names another folder with it.

**Each clip is there twice**: as a GIF, which GitHub shows in a page, and as a cast beside it, which is text and a tenth or less of the size.
`asciinema play docs/media/start.cast` plays it in your own terminal, where its words can be selected. Both come from one recording.

**They are made again for a release, not for a change.** Every remake stays in the
repository's history for good. The whole set stays under 8 MB, a clip under about one,
and none of it goes into the package.

It needs Docker and nothing else on your machine; `DOCKER=NAME` names
another client. The output folder should be a new one. **Look at every picture
before you copy it into `docs/media/`**: is it cut, are the glyphs right, does it
show what its page says?

## What is real, and what is not

- **The agents are stand-ins.** `docs/media/make/world/stand_in.py` is started
  as if it were Claude Code or Codex, and says on its first line that it is not. It
  runs the `collab` commands that a story in `docs/media/make/stories/` gives
  it, and thinks nothing. The real CLIs are not in the image, and no model is
  called.
- **What they do to the session is real**: their messages, tasks and activity go
  through the hub like anybody's. If collab refuses a command of a story, the
  script stops and names it.
- **Figures of usage are invented.** A story gives them to `collab stats --report`, as
  an agent without a source of its own would. Where a story gives none, the picture has a
  «?».
- **The conversation worker is a stand-in too.** collab calls it as it calls `claude --print`, and it answers with the one reply that
  its story has and with invented figures. That collab adds them up and shows them apart from the agent's own is real.
- **The machine is set up as a new person's is after the README's first steps**: a name, a team, tmux, and collab's own defaults for the
  rest. So the conversation workers run, and there is no tunnel because there is no ngrok. Three things are set that a person would
  not set: where the stand-ins' programs lie, that no picture asks GitHub for a newer release, and a tmux bar in quiet colours. Until 3.0
  the tunnel and the workers were switched off beforehand, and the pictures hid what a new person met on the first screen.
- **In the handoff three containers stand for three machines**, on one computer and one private network ([what they are](two-hosts.md)), and **the approval is a stand-in's**:
  no window opens and nobody touches a key. The key's enrolment and the first copy are done before the recording begins. The session that moves, what the
  third member sends meanwhile and what is refused of it are real.
- **Nothing is retouched.** A screen that looks wrong is a fault to mend in
  collab, and then the picture is made again.
- **Nobody's machine is in them.** The user is `demo`, the host is `workshop`,
  the project is invented, and the checkout is mounted read-only.

## The parts

| File in `docs/media/make/` | What it is |
|---|---|
| `Dockerfile` | The terminal recorder [vhs](https://github.com/charmbracelet/vhs), pinned by its digest, with asciinema and its [agg](https://github.com/asciinema/agg) for the clips, tmux and what collab depends on |
| `stories/*.json` | One recording each, a clip or only pictures: what the person types, what each stand-in does at its start and when something reaches it, and where a picture is taken |
| `world/record.py` | Records a story, and keeps the pictures it asks for |
| `world/person.py` | Types the person's part, reading ids off the screen as a person would |
| `world/stand_in.py` | The agents |
| `handoff.py` | The story of three machines: it opens a pane on each and records them as text, and `record.py` draws that |
| `make.sh` | Builds the image and records the stories |
| `all.py` | Runs `make.sh` for each story by itself, and compares what came out with what the pages show |

A clip runs as it was, but for this: where nothing moves for longer than a second and a half, that is all of it that stands there. The start of the team is cut off where a clip is about something else.

The terminal is 120 columns wide. tmux takes one row for its bar, so the dashboard
has 40.

## The pictures of 2.1.2

`assets/*.png` were made by `scripts/capture-docs.py`, which draws the viewer over
invented data and needs `rich` and `cairosvg`. The pages that still show them are
[the participant panel](watch-panel.md), [themes](theme-engine.md) and [the settings
editor](settings-panel.md).
