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
import re
import sys
import tokenize
import warnings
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
    assert not {str(f.relative_to(ROOT)): why for f in files if (why := refused(f.read_text(encoding="utf-8")))}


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


def test_a_time_that_ends_in_z_is_read_by_the_oldest_python_too():
    """`datetime.fromisoformat` takes the «Z» that every hub's stamp ends in from 3.11 on. Two places gave it one as it
    came and took the refusal for «no time»: on 3.10 an offer to work here was dropped for good where two clocks lay
    30 seconds apart, and the host could not read what became of its own. On a later Python both are right, so no test
    of what they do sees it there: the call itself is looked at. A place that makes the zone in another way is named."""
    by_another_way = {"src/collab/stats.py"}
    bare = []
    for path in sorted((ROOT / "src").rglob("*.py")):
        name = str(path.relative_to(ROOT))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "fromisoformat"
                    and ast.unparse(node.func.value).endswith("datetime") and name not in by_another_way
                    and not re.search(r"\.replace\('Z', '\+00:00'\)", ast.unparse(node.args[0]))):
                bare.append(f"{name}:{node.lineno}")
    assert not bare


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
