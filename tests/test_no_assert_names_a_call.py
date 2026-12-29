"""An assert says what it saw."""
import ast
from pathlib import Path


def _named_calls(source: str) -> list[int]:
    return [one.lineno for one in ast.walk(ast.parse(source)) if isinstance(one, ast.Assert)
            and any(isinstance(inner, ast.Call) for name in ast.walk(one) if isinstance(name, ast.NamedExpr) for inner in ast.walk(name.value))]


def test_no_assert_names_a_call():
    """`assert "x" in (said := capsys.readouterr().out)` SAYS SOMETHING ELSE THAN IT SAW, under pytest 9.1.1: for the words of a red it makes
    the call again. The second look at `capsys` finds it empty, and the red says that the command printed nothing; one that asked who is connected
    printed `[True]` for everybody beside `False` (2026-12-29). 9.2.0 calls once, and `pytest>=8` is all that we ask for. The value first, then the assert."""
    assert _named_calls("assert 1 in (said := look()) and said") == [1] and _named_calls("said = look()\nassert not (bad := [a for a in said]), bad") == []
    found = {}
    for path in sorted(Path(__file__).parent.glob("**/*.py")):
        source = path.read_text(encoding="utf-8")
        if ":=" in source and (lines := _named_calls(source)):
            found[path.name] = lines
    assert found == {}, "take the value before it is asserted"
