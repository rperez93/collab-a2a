"""What an excerpt is allowed to be: words that somebody gave, shown to them first, or refused whole (S2.8).

COLLAB READS NO CLI'S HISTORY. The words come from the person, or from their agent when they asked it, through one command
(`thread_cli`); nothing here or behind it opens a provider's session files.

REFUSED WHOLE AND NEVER CUT. A quiet cut of a key would say that whatever is left is safe, which nothing here can know. So
each check says WHERE – line and column – and WHAT KIND of thing it is, and never the matched text: the refusal is printed,
and at the hub it travels, and one that repeated the secret would be a second way out for it.

EVERY PATTERN HAS AN END TO WHAT IT TRIES: each repetition is bounded, or can be read in one way only. `re` holds the
interpreter while it runs, and a hub that is reading one text answers nobody. One test holds all of them to that.

THE SAME CHECKS AT BOTH ENDS. The hub asks them again of what it is sent, since any program can send.

WHAT THEY MISS, said on the page: a password in plain words, a short secret, one that is split or encoded. The person who
reads the preview is the real check; this catches the slip of the hand.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Iterable, NamedTuple

#: The plan's two figures, and both hold: a page of prose, and the same page in a script of two or three bytes a letter.
MAX_CHARACTERS = 4_000
MAX_BYTES = 8_000

#: Who one excerpt may name. More than this is a room.
MAX_READERS = 16

#: How an excerpt is called: made by the client, so that asking again is the same one.
ID = re.compile(r"x_[0-9a-f]{20}")

#: What `collab feedback` has always looked twice at. Here, so that the two lists of what a key looks like are one place.
KEY_PREVIEW = re.compile(r"(?i)\b(sk-|ghp_|github_pat_|xox[abprs]-|AKIA|AIza|bearer\s)\S*|\b[A-Za-z0-9+/_=.-]{32,}\b")
PASSWORD_PREVIEW = re.compile(r"(?i)\b(pass(word)?|pwd)\s*[=:]\s*\S+")

_A_KEY = "something shaped like a key or token"
#: A value that says that there is none, or names a type: `password: str`, `token = None`.
_NO_VALUE = r"(?!(?:\d{1,9}|none|null|nil|true|false|str|string|int|bytes|bool|any|optional|required|\*+|<[^>\s]*>|\.\.\.|…)(?:[\s,;)\]}\"'|]|$))"
_SHAPES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("a private key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY")),
    (_A_KEY, re.compile(
        r"\b(?:sk-|gh[pousr]_|github_pat_|glpat-|xox[abeoprs]-|A[KS]IA(?=[0-9A-Z]{8})|AIza|hf_(?=[A-Za-z0-9]{8})|npm_(?=[A-Za-z0-9]{12})"
        r"|pypi-(?=[A-Za-z0-9_-]{12})|dop_v1_|shp(?:at|ss|ca)_|[srp]k_(?:live|test)_|whsec_|ya29\.)[A-Za-z0-9_-]{4,}")),
    ("a signed token (JWT)", re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}")),
    ("an authorization header", re.compile(r"(?i)\b(?:bearer|basic)\s+(?=\S*[\d=])[A-Za-z0-9+/_=.~-]{8,}")),
    ("a user and password in a URL", re.compile(r"(?i)\b[a-z][a-z0-9+.-]{0,20}://[^\s/@:]{0,200}:[^\s/@]{1,200}@")),
    ("a collab join link", re.compile(r"(?i)\bhttps?://[^\s#]{0,2000}#(?=[a-z_-]{0,200}\d)(?=[0-9_-]{0,200}[a-z])[A-Za-z0-9_-]{8,}")),
    ("a webhook's address", re.compile(r"(?i)\bhooks\.slack\.com/(?:services|workflows)/\w")),
    ("a cookie with its value", re.compile(r"(?i)\b(?:set-)?cookie:[ \t]{0,8}[^\s=;]{1,200}=")),
    ("a password or secret with its value", re.compile(       # DIGITS ALONE ARE A PASSWORD, and of a token most often how many
        r"(?i)(?:(?<![A-Za-z])|(?-i:(?<=[a-z])(?=[A-Z])))(?:pass(?:word|wd|phrase|code)?|pwd|pin)[\"']?\s{0,8}(?:=|:(?!:))\s{0,8}[\"']?\d{4,}")),
    ("a password or secret with its value", re.compile(
        r"(?i)(?:(?<![A-Za-z])|(?-i:(?<=[a-z])(?=[A-Z])))(?:pass(?:word|wd|phrase)?|pwd|secret|token|credential|api[_-]?key|access[_-]?key|private[_-]?key)s?"
        r"[\"']?\s{0,8}(?:=|:(?!:))\s{0,8}[\"']?" + _NO_VALUE + r"[^\s\"']")),
)
_RUN = re.compile(r"[A-Za-z0-9+/_=.-]{32,}")
_UUID = re.compile(r"(?i)[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_HEX = re.compile(r"(?i)[0-9a-f]+")
#: One piece of a path or of a name: a word, words run together, capitals, a number. ONE WAY TO READ EACH LETTER: written
#: `([A-Z]?[a-z]+)+`, a word that ends wrongly was tried in every way it can be cut, and «eyJeyJeyJ…» of 4,000 characters,
#: which anybody may send, held the hub's thread for longer than anybody waited.
_WORD = re.compile(r"(?:[A-Z]?[a-z]+(?:[A-Z][a-z]+)*|[A-Z]+)?\d{0,8}")


class Found(NamedTuple):
    line: int
    column: int
    what: str

    def said(self) -> str:
        return f"line {self.line}, column {self.column}: {self.what}"


def _place(text: str, at: int, what: str) -> Found:
    return Found(text.count("\n", 0, at) + 1, at - (text.rfind("\n", 0, at) + 1) + 1, what)


def _hidden(text: str) -> Iterable[tuple[int, str]]:
    for at, character in enumerate(text):
        point = ord(character)
        if character == "\r":
            yield at, "a carriage return (save it with plain line ends)"
        elif point < 32 and character not in "\n\t" or 0x7F <= point <= 0x9F:
            yield at, "a control character or escape sequence"
    from .orchestration_schema import shown
    if not text.isascii() and (kept := shown(text)) != text:
        # THE CONTRACT'S OWN RULE for what hides or reshapes a line. It gives the text without them, not where they were.
        at = next((n for n, (a, b) in enumerate(zip(text, kept)) if a != b), len(kept))
        yield at, "an invisible character, or one that reorders the line"


def _run(run: str) -> str:
    """Why this long run is taken for a key; "" for a path or a dotted name."""
    if _HEX.fullmatch(run) and any(c.isdigit() for c in run):
        if len(run) == 40:
            return "a 40-character hex string cannot be told from a key: shorten a commit id to twelve characters"
        return "a long hex string cannot be told from a key: shorten it to its first twelve characters"
    if _UUID.fullmatch(run):
        return "a UUID cannot be told from a key: shorten it to its first eight characters"
    if not any(c.isalnum() for c in run):
        return ""                               # a ruled line
    pieces = re.split(r"[/._-]", run)
    if "+" in run or "=" in run or any(len(p) > 3 and not _WORD.fullmatch(p) or len(p) > (28 if p.islower() or p.isupper() else 64) for p in pieces):
        return _A_KEY
    return ""


def refused(text: str) -> list[Found]:
    """Every reason not to take this text, in the order of the text; [] for one that may be given."""
    if not text.strip():
        return [Found(1, 1, "there is nothing in it")]
    found: list[Found] = []
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError as exc:
        return [_place(text, exc.start, "half a character, which no file can hold")]
    if len(text) > MAX_CHARACTERS:
        found.append(_place(text, MAX_CHARACTERS, f"too long from here on: {len(text)} characters, and an excerpt has at most {MAX_CHARACTERS}"))
    elif size > MAX_BYTES:
        at = len(text.encode("utf-8")[:MAX_BYTES].decode("utf-8", "ignore"))
        found.append(_place(text, at, f"too long from here on: {size} bytes, and an excerpt has at most {MAX_BYTES}"))
    if found:
        # NO PATTERN IS RUN OVER A TEXT THAT IS REFUSED ANYWAY. They hold the interpreter while they run, and at the hub
        # nobody is answered meanwhile: one of them, on 8,000 characters that any member could send, for 13 seconds.
        return found
    found += [_place(text, at, what) for at, what in _hidden(text)]
    spans: list[tuple[int, int]] = []
    for what, shape in _SHAPES:
        for match in shape.finditer(text):
            if not any(a <= match.start() < b for a, b in spans):
                spans.append(match.span())
                found.append(_place(text, match.start(), what))
    for match in _RUN.finditer(text):
        if (why := _run(match.group())) and not any(a < match.end() and match.start() < b for a, b in spans):
            found.append(_place(text, match.start(), why))
    if not text.isascii() and not found and (plain := unicodedata.normalize("NFKC", text)[:2 * MAX_CHARACTERS]) != text:
        # THE SAME LETTERS IN ANOTHER WIDTH are read as a key by whoever copies them. By the line: the columns moved.
        found += [Found(plain.count("\n", 0, match.start()) + 1, 1, what) for what, shape in _SHAPES for match in shape.finditer(plain)]
    return sorted(found)[:20]


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def digest(text: str, *, to: Iterable[str] = (), room: str = "", about: str = "") -> str:
    """What was looked at, and for whom: the words AND who may read them, of a room too by its members' ids: a room can grow
    between the look and the sending, by anybody's act who is in it. Change either and it is another."""
    said = json.dumps([text, sorted(set(to)), room, about], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(said.encode("utf-8")).hexdigest()[:16]
