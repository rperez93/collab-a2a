# How the pictures are made

The pictures and clips in `docs/media/` are collab running: a real hub, a real
launcher, real listeners, in a real terminal. They are made in a container, by a
script that is in the repository, so that whoever changes the dashboard can make
them again.

```bash
docs/media/make/make.sh /tmp/collab-pictures          # all of them
docs/media/make/make.sh /tmp/collab-pictures docs/media/make/start.tape   # one
```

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
- **Nothing is retouched.** A screen that looks wrong is a fault to mend in
  collab, and then the picture is made again.
- **Nobody's machine is in them.** The user is `demo`, the host is `workshop`,
  the project is invented, and the checkout is mounted read-only.

## The parts

| File in `docs/media/make/` | What it is |
|---|---|
| `Dockerfile` | The terminal recorder [vhs](https://github.com/charmbracelet/vhs), pinned by its digest, with tmux and what collab depends on |
| `world/` | A scratch project, a team of two, the stand-ins |
| `stories/*.json` | What each stand-in does at its start, and what it does when a message matches |
| `*.tape` | One recording each: what is typed, the waits, the moments a picture is taken |
| `make.sh` | Builds the image and runs the recordings |

The terminal is 120 columns wide. tmux takes one row for its bar, so the dashboard
has 40.

## The pictures of 2.1.2

`assets/*.png` were made by `scripts/capture-docs.py`, which draws the viewer over
invented data and needs `rich` and `cairosvg`. The pages that still show them are
[the participant panel](watch-panel.md), [themes](theme-engine.md) and [the settings
editor](settings-panel.md).
