"""The names that a hub's opening made rooms of (`Store._make_the_rooms_in_use`), told once to its host.

AN OLD SLIP IS A ROOM AFTERWARDS: «plnas» for the private «plans», with one file in it, is an open room from then on, and the same slip goes to
everybody again without a word. No command takes a room away. So the host is told which there are.

A FILE BESIDE THE STORE, written before the rooms are: whoever opens the store first makes them, and that may be `collab url`, long before
a hub starts whose words anybody reads. The first command that somebody reads takes the file and says it; moved away before it is read, it is said
by one of two commands and never by both."""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path

NAME = "rooms-made.json"
#: So many are named; a session may have had thousands.
NAMED = 10


def note(folder: Path, names: list[str]) -> None:
    """Keep them, with those that were not told yet. Raises OSError."""
    kept = list(dict.fromkeys([*waiting(folder), *names]))
    beside = folder / f".{NAME}.{os.getpid()}"
    try:
        with open(os.open(beside, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            json.dump(kept, f)
        os.replace(beside, folder / NAME)
    finally:
        with contextlib.suppress(OSError):
            beside.unlink()


def _read(path: Path) -> list[str]:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [one for one in found if isinstance(one, str)] if isinstance(found, list) else []


def waiting(folder: Path) -> list[str]:
    return _read(folder / NAME)


def take(folder: Path) -> list[str]:
    """Those that nobody was told of, and nobody will be told of again."""
    if not (folder / NAME).exists():
        return []
    mine = folder / f".{NAME}.{os.getpid()}.told"
    try:
        os.replace(folder / NAME, mine)
    except OSError:
        return []
    names = _read(mine)
    with contextlib.suppress(OSError):
        mine.unlink()
    return names


def words(names: list[str]) -> str:
    """NOT A WORD OF PRIVATE ROOMS: whoever reads this may be in none of them, and a likeness would tell that there is one."""
    from .protocol import one_line
    many, listed = len(names) > 1, ", ".join(repr(one_line(name)) for name in names[:NAMED])
    more = f", and {len(names) - NAMED:,} more (`collab rooms` lists them)" if len(names) > NAMED else ""
    return (f"{f'{len(names):,} names were' if many else 'a name was'} used for a room that nobody had made: {listed}{more}. "
            f"{'They are open rooms' if many else 'It is an open room'} now, and everybody in the session reads what is said there, as before. "
            f"{'One' if many else 'If it'} {'that ' if many else ''}looks like the name of a private room{' was' if many else ', it was'} most likely mistyped: "
            "what went there went to everybody, and would again")


__all__ = ["NAME", "NAMED", "note", "take", "waiting", "words"]
