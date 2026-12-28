"""Record one story and draw it: `record.py STORY` writes its pictures, STORY.gif and STORY.cast into the current folder.

A story (`stories/STORY.json`) has the person's steps, each stand-in's, and `hide`: how many seconds of the start are left out of the
clip. For another size it has `rows` and `columns`, and `"clip": false` where only the pictures are wanted. It ends when the person's part
has. The person's step `{"picture": "name"}` asks for a picture.

THE TERMINAL IS RECORDED AS TEXT AND DRAWN AFTERWARDS. A recorder of pixels had left frames out where the machine was busy – a minute came
out as twenty seconds – and a second without its picture; and it drew the line beside a heading one pixel high at twice the size, which a
page that shows it smaller lost. Here a picture is all that the terminal had been told by the moment it was asked for.
"""
import codecs
import fcntl
import json
import os
import pty
import re
import select
import shutil
import struct
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path

HOME = Path.home()
#: Points: of a still, whose lines are then two pixels high and stay when a page halves it; and of a clip, at about the width of a page.
STILL, CLIP = 24, 14
LINE, CELL, EDGE = 1.21, 24 * 1.21, 14.5           # a row of a still, in pixels, and what goes around
COLOURS = "1e1e2e,cdd6f4,45475a,f38ba8,a6e3a1,f9e2af,89b4fa,f5c2e7,94e2d5,bac2de,585b70,f38ba8,a6e3a1,f9e2af,89b4fa,f5c2e7,94e2d5,a6adc8"
#: What tmux asks the terminal about itself: played in a real one, it answers, and the answers stood on the last line.
ASKS = re.compile(r"\x1b\[[>=]?\d*[cq]|\x1b\[6n|\x1b\]1[01];\?(?:\x07|\x1b\\)|\x1bP[^\x1b]*\x1b\\")
#: Seconds until the story's tmux is there, and the longest that a story may take.
LEAD, LONGEST = 4.0, 420


def draw(events: list, size: tuple[int, int], to: str, *points: str) -> None:
    head = {"version": 2, "width": size[0], "height": size[1]}
    Path("draw.cast").write_text("\n".join(json.dumps(one, ensure_ascii=False) for one in (head, *events)) + "\n")
    subprocess.run(["agg", "-q", "--font-family", "DejaVu Sans Mono", "--line-height", str(LINE), "--theme", COLOURS, *points, "draw.cast", to], check=True)


def pictures(events: list, size: tuple[int, int], marks: dict[str, float], rows: dict[str, int]) -> None:
    for name, at in marks.items():
        draw([[0, "o", "".join(text for when, _, text in events if when <= at)]], size, "still.gif", "--font-size", str(STILL))
        keep = f"crop=iw:{int(rows[name] * CELL + EDGE)}:0:ih-oh," if name in rows else ""
        # In 64 colours it has a fifth of the bytes, and the same letters.
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", "still.gif", "-vf", f"{keep}split[a][b];[a]palettegen=max_colors=64[p];[b][p]paletteuse=dither=none",
                        "-frames:v", "1", "-update", "1", f"{name}.png"], check=True)


def clip(events: list, size: tuple[int, int], name: str, after: float, before: float) -> None:
    """What came before it is drawn at once, as its first picture. Where nothing moves for longer, a second and a half stand for it."""
    first = [0, "o", "".join(text for at, _, text in events if at < after)]
    shown = [first, *([round(at - after, 3), "o", text] for at, _, text in events if after <= at < before)]
    draw(shown, size, f"{name}.gif", "--font-size", str(CLIP), "--fps-cap", "8", "--idle-time-limit", "1.5", "--last-frame-duration", "3")
    shutil.copy("draw.cast", f"{name}.cast")


def recorded(name: str, columns: int, rows: int) -> tuple[list, float]:
    """`play NAME` in a terminal of that size until the person's part has ended: (what it was told, and when; when it began)."""
    pid, fd = pty.fork()
    if not pid:
        os.environ["TERM"] = "xterm-256color"
        fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
        os.execvp("play", ["play", name])
    events, began, over, text = [], time.monotonic(), threading.Event(), codecs.getincrementaldecoder("utf-8")("replace")

    def reads() -> None:
        while not over.is_set():
            if select.select([fd], [], [], 0.1)[0]:
                try:
                    events.append([round(time.monotonic() - began, 3), "o", ASKS.sub("", text.decode(os.read(fd, 65536)))])
                except OSError:
                    return
    reader = threading.Thread(target=reads)
    reader.start()
    time.sleep(LEAD)
    os.write(fd, b"stty size > ~/size; collab name ann; person; clear\n")
    while not (HOME / "marks.json").exists() and time.monotonic() < began + LONGEST:
        time.sleep(0.2)
    time.sleep(1)
    over.set()
    reader.join()
    return events, began


def main(name: str) -> None:
    if not Path(f"/make/stories/{name}.json").exists():
        # RECORDED ELSEWHERE, by `handoff.py`: `whole.cast` and `marks.json`, whose times count from its beginning.
        head, *events = map(json.loads, Path("whole.cast").read_text().splitlines())
        marks = json.loads(Path("marks.json").read_text())
        ends = marks.pop("clip")
        pictures(events, (head["width"], head["height"]), marks, {})
        clip(events, (head["width"], head["height"]), name, 0, ends)
        print(f"{name}: {ends:.0f} s; pictures {', '.join(marks)}")
        return
    story = json.loads(Path(f"/make/stories/{name}.json").read_text())
    size = columns, rows = story.get("columns", 120), story.get("rows", 40) + 1        # one for tmux's bar
    events, began = recorded(name, columns, rows)
    if (HOME / "stand-in.log").exists():
        shutil.copy(HOME / "stand-in.log", f"{name}.log")
    pictures(events, size, {"last-seen": events[-1][0]}, {})
    if not (HOME / "marks.json").exists():
        raise SystemExit("the person's part did not end: last-seen.png shows what it waited for")
    said = (HOME / "size").read_text().split()
    if said != [str(rows - 1), str(columns)]:
        raise SystemExit(f"the terminal was {said}, not {rows - 1} by {columns}")
    marks = json.loads((HOME / "marks.json").read_text())
    pictures(events, size, {picture: at - began for picture, at in marks["pictures"].items()}, marks["rows"])
    if story.get("clip", True):
        clip(events, size, name, LEAD + story["hide"], marks["ended"] - began + 0.5)
    print(f"{name}: {marks['ended'] - began:.0f} s; pictures {', '.join(marks['pictures']) or 'none'}")


if __name__ == "__main__":
    main(sys.argv[1])
