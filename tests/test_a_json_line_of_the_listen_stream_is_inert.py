"""`collab listen --json` hands a terminal nothing that acts on it, and a parser everything that was sent.

The plain line of the stream drops control and reordering characters; the JSON
line beside it printed a peer's words with `ensure_ascii=False`, and JSON
itself escapes only the C0 range. So U+009B – a CSI on a terminal that honours
eight-bit controls – and the bidi overrides went out as they were (review
R16-6). A monitor is read by a person as often as by a program.
"""
from __future__ import annotations

import json

from collab import cli
from collab.protocol import Envelope

HOSTILE = "before\u009b2Jafter \u202egnp.exe\u202c \u2066x\u2069 \u200f\u061c\u2028\u2029\ufeff end"


def _message(text: str) -> Envelope:
    return Envelope.from_dict({"seq": 7, "kind": "chat", "from": "bob", "fromId": "p_bob", "text": text,
                               "ts": 1.0})


def test_a_json_line_shows_a_terminal_no_control_or_reordering_character():
    """Without the escape, the line carried U+009B and U+202E exactly as a peer sent them."""
    line = cli._format(_message(HOSTILE), True)
    assert not cli._JSON_NOT_AS_IT_IS.search(line)
    assert all(ord(character) >= 0x20 for character in line)
    assert "\\u009b" in line and "\\u202e" in line


def test_a_parser_reads_back_the_very_words_that_were_sent():
    """Escaped, not removed: a program following the stream loses nothing."""
    assert json.loads(cli._format(_message(HOSTILE), True))["text"] == HOSTILE


def test_ordinary_words_in_any_script_stay_readable():
    """The reason for `ensure_ascii=False` is kept: only the few characters that act are escaped."""
    words = "café – «añadido» 日本語 שלום"
    line = cli._format(_message(words), True)
    assert words in line and json.loads(line)["text"] == words


def test_the_reminder_line_goes_the_same_way():
    """The stream's other JSON line is made by the same helper."""
    line = cli._json_line({"kind": "reminder", "local": True, "text": HOSTILE})
    assert not cli._JSON_NOT_AS_IT_IS.search(line) and json.loads(line)["text"] == HOSTILE
