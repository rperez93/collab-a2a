"""Every file of collab can be read by the oldest Python that `pyproject.toml` names.

It could not, for a long time and with nobody seeing it: from v1.26.0 to v2.1.2 `cli.py` held an f-string that goes
over two lines inside its braces, which Python reads from 3.12 on. `collab` ended with a SyntaxError on 3.10 and 3.11,
in every one of those releases, while `requires-python` said `>=3.10`.

`ast.parse(…, feature_version=(3, 10))` DOES NOT SEE THAT: on 3.13 it takes v2.0.0's `cli.py` as it is. It refuses new
statements (`except*`, `type X = …`) and reads f-strings as the running Python does. So those are looked at here, by
the tokens of 3.12 and later; where the running Python is older, its own refusal is the answer.
"""
from __future__ import annotations

import ast
import io
import json
import re
import sys
import tokenize
import warnings
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
OLDEST = tuple(int(n) for n in re.search(r'^requires-python = ">=(\d+)\.(\d+)"$', (ROOT / "pyproject.toml").read_text(), re.M).groups())


def _newer_f_strings(source: str):
    """The lines with an f-string that only 3.12 reads. Before that an f-string was found as any other string is, by its
    closing quotes, and what stood in the braces was read afterwards: so there no quotes like those around it, no new
    line unless it has three, and never a backslash or a comment."""
    depth, quotes, row = 0, "", 0
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        kind = tokenize.tok_name[tok.type]
        if kind == "FSTRING_START":
            depth += 1
            if depth == 1:
                quotes, row = tok.string.lstrip("rRfFbBuU"), tok.end[0]
                continue
        if not depth:
            continue
        if kind == "FSTRING_END":
            depth -= 1
            if not depth:
                continue
        text = depth == 1 and kind == "FSTRING_MIDDLE"          # outside the braces: anything goes, as it always did
        if not text and (kind == "COMMENT" or "\\" in tok.string or quotes in tok.string
                         or len(quotes) == 1 and (kind == "NL" or tok.start[0] != row or tok.end[0] != tok.start[0])):
            yield tok.start[0]
        row = tok.end[0]


def refused(source: str) -> str:
    """Why the oldest Python would not read it, or nothing."""
    try:
        ast.parse(source, feature_version=OLDEST)
    except SyntaxError as exc:
        return f"line {exc.lineno}: {exc.msg}"
    if sys.version_info >= (3, 12):
        for line in _newer_f_strings(source):
            return f"line {line}: an f-string that Python reads from 3.12 on"
    return ""


def test_every_file_can_be_read_by_the_oldest_python():
    files = sorted((ROOT / "src").rglob("*.py"))
    assert len(files) > 200, "it looked somewhere else"
    whys = {str(f.relative_to(ROOT)): refused(f.read_text(encoding="utf-8")) for f in files}
    assert not {name: why for name, why in whys.items() if why}


@pytest.mark.parametrize("source, readable", [
    ("f'{a}' f'{b!r:>{c}}'", True),
    ("f'{d[\"k\"]}'", True),
    ("f'it\\'s {a}\\n'", True),
    ("f'one \\\n two {a}'", True),
    ("f'''{a\n}'''", True),
    ("f'''{f\"{a}\"}\n'''", True),
    ("f\"{'#'}\"", True),
    ("f'{a}' + \\\n 'b'", True),
    ("f'{f(a,\n b)}'", False),
    ("f'{f'{a}'}'", False),
    ("f'{d['k']}'", False),
    ("f\"{'\\n'.join(a)}\"", False),
    ("f'''{'\\n'.join(a)}'''", False),
    ("f'''{a # why\n}'''", False),
    ("f'{f(f\"one \"\n f\"two\")}'", False),
    ("try: pass\nexcept* ValueError: pass", False),
    ("type X = int", False),
])
def test_what_the_oldest_python_reads_is_known_on_every_other(source, readable):
    """The table is held against the truth where 3.10 runs it, and the looking at tokens against the table elsewhere:
    a check that takes everything would keep the file above green for ever."""
    if (3, 10) < sys.version_info[:2] < (3, 12) and source.startswith("try"):
        pytest.skip("3.11 reads «except*» itself, and `feature_version` is what is asked about it there")
    assert bool(refused(source)) is not readable, refused(source)


def test_a_time_is_read_in_one_place():
    """`datetime.fromisoformat` takes the «Z» that every hub's stamp ends in from 3.11 on. Two places gave it one as it
    came and took the refusal for «no time»: on 3.10 an offer to work here was dropped for good where two clocks lay
    30 seconds apart, and the host could not read what became of its own. On a later Python both are right, so no test
    of what they do sees it there: who calls it is looked at. (`date.fromisoformat` has no zone to read.)"""
    others = [f"{path.name}:{node.lineno}" for path in sorted((ROOT / "src").rglob("*.py")) if path.name != "instant.py"
              for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
              if isinstance(node, ast.Attribute) and node.attr == "fromisoformat" and ast.unparse(node.value) != "date"]
    assert not others


class _Oldest(datetime):
    """As 3.10 reads: no «Z», and three digits behind the second, or six, or none."""

    @classmethod
    def fromisoformat(cls, text):
        if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{3}|\.\d{6})?([+-]\d\d:\d\d)?", text):
            raise ValueError(f"Invalid isoformat string: {text!r}")
        return datetime.fromisoformat(text)


@pytest.mark.parametrize("fraction", ["", ".5", ".123", ".123456", ".123456789"])
@pytest.mark.parametrize("name", ["remote_requests", "feedback_cli", "goal_evidence", "capacity", "debate", "protocol", "cli",
                                  "stats", "codex_usage, a turn", "codex_usage, its tokens", "daemon", "skill_requests"])
def test_every_reader_of_a_time_reads_one_that_ends_in_z(name, fraction, monkeypatch):
    """Each by its own function, with what the oldest Python would refuse, on whatever Python this is."""
    from types import SimpleNamespace

    from collab import capacity, cli, codex_usage, feedback_cli, goal_evidence, instant, protocol, remote_requests, skill_requests, stats
    from collab.client import daemon, debate
    monkeypatch.setattr(instant, "datetime", _Oldest)
    text, at = f"2026-12-27T14:46:37{fraction}Z", 1798382797 + float(f"0{fraction or '.0'}"[:8])
    said = SimpleNamespace(ts=text)
    monkeypatch.setattr(feedback_cli, "_event", lambda *a: said)
    line = {"type": "turn_context", "timestamp": text, "payload": {"model": "m"}}
    tokens = {"type": "event_msg", "timestamp": text, "payload": {"type": "token_count", "info": {"total_token_usage": {"input_tokens": 1}}}}

    def pending():
        asked = protocol.Envelope(kind="chat", sender="a", sender_id="p_a", to="me", to_id="p_me", seq=1,
                                  ts=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + fraction + "Z",
                                  body={"skill_request": {"id": "sr_0123456789ab", "skill": "x", "args": ""}})
        found = skill_requests._skill_requests(SimpleNamespace(history=lambda limit: [asked]), SimpleNamespace(name="me", participant_id="p_me"))
        return at if [one["state"] for one in found] == ["pending"] else found
    got = {"remote_requests": lambda: remote_requests._arrived(said), "feedback_cli": lambda: feedback_cli._event_ts(".", 1),
           "goal_evidence": lambda: goal_evidence._when(text), "capacity": lambda: capacity._stamp(text),
           "debate": lambda: debate._when({"ts": text}), "protocol": lambda: protocol.local_datetime(text).timestamp(),
           "cli": lambda: cli._stamp_seconds(text), "stats": lambda: stats.parse_reset(text).timestamp(),
           "codex_usage, a turn": lambda: codex_usage._turn_model(json.dumps(line).encode())["model_observed_at"],
           "codex_usage, its tokens": lambda: codex_usage._token_usage(json.dumps(tokens).encode())["observed_at"],
           "daemon": lambda: daemon.Daemon._sent_at(said, at + 60), "skill_requests": pending}[name]()
    assert got == pytest.approx(at, abs=1e-5)


def test_no_time_is_read_in_a_place_of_its_own():
    """`datetime.fromisoformat` refuses the hub's «Z» on 3.10, and each who asked it took that for «no time». Written where the
    tests run on a later one, the next such place is found by nobody: the words that a returning host gave back were all dropped."""
    others = [f"{path.relative_to(ROOT)}:{node.lineno}" for path in sorted((ROOT / "src").rglob("*.py")) if path.name != "instant.py"
              for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
              if isinstance(node, ast.Attribute) and node.attr == "fromisoformat" and ast.unparse(node.value).endswith("datetime")]
    assert not others


def test_a_program_in_a_string_can_be_read_by_the_oldest_python_too():
    """Ours start small programs that stand in a string, and so do the tests: the file around one is read without it.
    The stand-in agent of `test_a_line_typed_into_an_agent_is_submitted` was a SyntaxError on 3.10 and 3.11, never drew
    a prompt, and over fifty cases failed as if nothing could be typed there. What does not parse is passed over as no program: so it
    is 3.12 and later that find one here, and on the older two whoever runs the program does."""
    found, newer = 0, []
    for path in sorted(p for top in ("src", "tests", "benchmarks") for p in (ROOT / top).rglob("*.py")):
        if path == Path(__file__):
            continue                                        # the table above is of what must be refused
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str) and "\n" in node.value):
                continue
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                try:
                    body = ast.parse(node.value).body
                except (SyntaxError, ValueError):
                    continue                                # prose, or a template that is filled in first
                if all(isinstance(part, ast.Expr) for part in body):
                    continue
                found += 1
                if why := refused(node.value):
                    newer.append(f"{path.relative_to(ROOT)}:{node.lineno}, {why}")
    assert found > 100 and not newer
