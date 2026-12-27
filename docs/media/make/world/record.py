"""Record one story: `record.py STORY` writes STORY.gif and its pictures into the current folder.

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


def main(name: str) -> None:
    story = json.loads(Path(f"/make/stories/{name}.json").read_text())
    columns, rows = story.get("columns", 120), story.get("rows", 40) + 1        # one for tmux's bar
    tape = [f"Output {name}.gif", "Set Shell bash", 'Set FontFamily "DejaVu Sans Mono"', f"Set FontSize {FONT}",
            f"Set Width {int(columns * CELL[0]) + MARGIN[0]}", f"Set Height {int(rows * CELL[1]) + MARGIN[1]}",
            "Set Padding 20", 'Set Theme "Catppuccin Mocha"', "Set TypingSpeed 5ms",
            "Hide", f'Type "play {name}"', "Enter", f"Sleep {LEAD}s",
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
    marks = json.loads((Path.home() / "marks.json").read_text())
    for picture, at in marks["pictures"].items():
        shot = round(at - story["hide"] + 1.5)
        if not 0 <= shot < story["show"]:
            raise SystemExit(f"{picture} was {at:.0f} s in, outside of what is shown")
        # ON A BUSY MACHINE A SECOND HAS NO PICTURE (one of 60 at a load of 20): the ones beside it fall into the same four seconds.
        taken = next((path for one in (shot, shot + 1, shot - 1) if (path := Path(f"shot-{one:03d}.png")).exists()), None)
        if taken is None:
            raise SystemExit(f"the recorder took no picture of {picture}, {at:.0f} s in")
        shutil.copy(taken, f"{picture}.png")
    if marks["ended"] > story["hide"] + story["show"]:
        raise SystemExit(f"the story ended {marks['ended']:.0f} s in, after the clip")
    if not story.get("clip", True):
        Path(f"{name}.gif").unlink()
    print(f"{name}: ended {marks['ended']:.0f} s in; pictures {marks['pictures']}")


if __name__ == "__main__":
    main(sys.argv[1])
