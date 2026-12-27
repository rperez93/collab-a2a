"""Record one story: `record.py STORY` writes STORY.cast and its pictures into the current folder.

A story (`stories/STORY.json`) has the person's steps, each stand-in's, and three numbers of seconds: `hide`, how
much of the start is left out of the clip; `show`, how long the clip is; for another size, `rows` and `columns`; and
`"clip": false` where only the pictures are wanted. The person's step `{"picture": "name"}` asks for a picture and holds still for four seconds.

vhs has a command that waits for words on the screen. Here it stopped seeing the screen after the first full-screen
program had ended, and timed out in front of the words. So a picture is taken every second, and the one that falls
into the four seconds is kept.
"""
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

#: Twice the pixels of the size it is shown at, or the letters blur when a page scales the picture. A cell of DejaVu
#: Sans Mono at 28 points in this recorder, in pixels, and what goes on both sides: the padding, and across a scroll bar too.
FONT, CELL, MARGIN = 28, (16.86, 33.78), (88, 40)
LEAD = 4.0          # seconds from the first key until the story starts


def cast(whole: Path, to: Path, after: float, seconds: float) -> None:
    """The same clip as text, which a terminal plays (`asciinema play`): what came before it is drawn at once, as its first picture."""
    said, *events = map(json.loads, whole.read_text().splitlines())
    before = "".join(text for at, kind, text in events if at < after and kind == "o")
    shown = [[round(at - after, 3), kind, text] for at, kind, text in events if after <= at < after + seconds and kind == "o"]
    first = {key: said[key] for key in ("version", "width", "height")}
    to.write_text("\n".join(json.dumps(one, ensure_ascii=False) for one in (first, [0, "o", before], *shown)) + "\n")


def head(name: str, columns: int, rows: int) -> list[str]:
    return [f"Output {name}.gif", "Set Shell bash", 'Set FontFamily "DejaVu Sans Mono"', f"Set FontSize {FONT}",
            f"Set Width {int(columns * CELL[0]) + MARGIN[0]}", f"Set Height {int(rows * CELL[1]) + MARGIN[1]}",
            "Set Padding 20", 'Set Theme "Catppuccin Mocha"', "Set TypingSpeed 5ms"]


def drawn(name: str) -> None:
    """A story that was recorded elsewhere as text, `whole.cast`, with `marks.json` (`handoff.py`): its pictures and its clip, from the same screen as
    the others'. A picture is all that the terminal had been told by then, so none falls between two seconds."""
    first, *events = map(json.loads, Path("whole.cast").read_text().splitlines())
    marks = json.loads(Path("marks.json").read_text())
    clip = marks.pop("clip")
    tape = [*head("none", first["width"], first["height"]), "Hide"]
    for picture, at in marks.items():
        Path(f"{picture}.txt").write_text("".join(text for when, _, text in events if when <= at))
        # WITH NOTHING ADDED TO A LINE'S END, as the recorded terminal had it: tmux goes down a line and stays in its column.
        tape += [f'Type "clear; stty -opost; cat {picture}.txt; read"', "Enter", "Sleep 2s", "Show", f"Screenshot {picture}.png", "Sleep 500ms", "Hide", "Enter", 'Type "reset"', "Enter", "Sleep 1s"]
    Path("it.tape").write_text("\n".join(tape) + "\n")
    subprocess.run(["vhs", "it.tape"], capture_output=True, text=True, check=True)
    Path("none.gif").unlink(missing_ok=True)
    Path(f"{name}.cast").write_text("\n".join(json.dumps(one, ensure_ascii=False) for one in (first, *(e for e in events if e[0] <= clip))) + "\n")
    print(f"{name}: {clip:.0f} s; pictures {marks}")


def main(name: str) -> None:
    if not Path(f"/make/stories/{name}.json").exists():
        return drawn(name)
    story = json.loads(Path(f"/make/stories/{name}.json").read_text())
    columns, rows = story.get("columns", 120), story.get("rows", 40) + 1        # one for tmux's bar
    tape = [*head(name, columns, rows),
            "Hide", f'Type "asciinema rec -q -c \'play {name}\' ~/whole.cast"', "Enter", f"Sleep {LEAD}s",
            'Type "stty size > ~/size; collab name ann; person; clear"', "Enter", f"Sleep {story['hide']}s", "Show"]
    for shot in range(story["show"]):
        tape += ["Sleep 1s", f"Screenshot shot-{shot:03d}.png"]
    Path("it.tape").write_text("\n".join(tape) + "\n")
    done = subprocess.run(["vhs", "it.tape"], capture_output=True, text=True)
    log = Path.home() / "stand-in.log"
    if log.exists():
        shutil.copy(log, f"{name}.log")
    if done.returncode:
        raise SystemExit(done.stdout[-2000:])
    size = (Path.home() / "size").read_text().split()
    if size != [str(rows - 1), str(columns)]:
        raise SystemExit(f"the terminal was {size}, not {rows - 1} by {columns}")
    if not (Path.home() / "marks.json").exists():
        raise SystemExit("the person's part had not ended when the recording did: the last of the shot-*.png shows what was waited for")
    marks = json.loads((Path.home() / "marks.json").read_text())
    for picture, at in marks["pictures"].items():
        shot = round(at - story["hide"] + 1.5)
        if not 0 <= shot < story["show"]:
            raise SystemExit(f"{picture} was {at:.0f} s in, outside of what is shown")
        # ON A BUSY MACHINE A SECOND HAS NO PICTURE (one of 60 at a load of 20): the ones beside it fall into the same four seconds.
        taken = next((path for one in (shot, shot + 1, shot - 1) if (path := Path(f"shot-{one:03d}.png")).exists()), None)
        if taken is None:
            raise SystemExit(f"the recorder took no picture of {picture}, {at:.0f} s in")
        if picture in marks["rows"]:
            high = int(marks["rows"][picture] * CELL[1]) + MARGIN[1] // 2
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", taken, "-vf", f"crop=iw:{high}:0:ih-{high}", f"{picture}.png"], check=True)
        else:
            shutil.copy(taken, f"{picture}.png")
    if marks["ended"] > story["hide"] + story["show"]:
        raise SystemExit(f"the story ended {marks['ended']:.0f} s in, after the clip")
    if story.get("clip", True):
        cast(Path.home() / "whole.cast", Path(f"{name}.cast"), LEAD + story["hide"], min(story["show"], marks["ended"] - story["hide"] + 2))
    Path(f"{name}.gif").unlink(missing_ok=True)             # the recorder's own, with holes in it: `make.sh` draws the clip from the cast
    print(f"{name}: ended {marks['ended']:.0f} s in; pictures {marks['pictures']}")


if __name__ == "__main__":
    main(sys.argv[1])
