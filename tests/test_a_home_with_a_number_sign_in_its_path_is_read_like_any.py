"""A project in a folder called «c#» has its home there, and SQLite takes what stands behind a `#` for no part of the file's name. Fourteen places opened a store to
read it by an address with the path as it is: each was told that there is no such file, and said «nothing waits» for good.

A listener asked by such a line whether a former host had given words back, and never asked the session about them (2026-12-28)."""
from __future__ import annotations

import ast
import contextlib
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import collab
from collab.atomic import to_read
from collab.client import given_back, kept_reports, operations

FOLDERS = ["plain", "c#", "what?", "100%25", "a b", "ñ"]


@pytest.mark.parametrize("folder", FOLDERS)
def test_what_is_there_is_found_and_nothing_is_made(tmp_path, folder):
    path = tmp_path / folder / "one.db"
    path.parent.mkdir()
    with pytest.raises(sqlite3.OperationalError):
        sqlite3.connect(to_read(path), uri=True)
    assert not list(path.parent.iterdir()) and [p.name for p in tmp_path.iterdir()] == [folder]
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE here (n)")
    with contextlib.closing(sqlite3.connect(to_read(path), uri=True)) as db:
        assert db.execute("SELECT name FROM sqlite_master").fetchall() == [("here",)]


@pytest.mark.parametrize("folder", FOLDERS)
def test_an_outbox_says_which_rare_tables_it_has_and_what_waits(tmp_path, folder):
    """THE TABLE IS ASKED FOR BEFORE ITS MODULE IS LOADED: a wrong «none» here is a question that nobody asks any more."""
    me = tmp_path / folder
    me.mkdir()
    box = operations.Outbox(me)
    assert box.rare() == frozenset() and not box.path.exists()
    kept_reports.keep(SimpleNamespace(dir=me), "goal.progress", {"goal_id": "g_1", "revision": 1})
    with box._db() as db:
        db.execute(given_back._TABLE)
    assert box.rare() == {"kept_reports", "former_host_words"}
    assert [row["goal_id"] for row in kept_reports._rows(me)] == ["g_1"] and len(box.figures()["reports"]) == 1


def test_a_store_that_is_locked_has_none_for_now_and_ends_nothing(tmp_path):
    """The look runs in front of all that waits to be sent. It gives up after two seconds, and the next one finds the table."""
    box = operations.Outbox(tmp_path)
    with box._db() as db:
        db.execute(kept_reports._TABLE)
    with contextlib.closing(sqlite3.connect(box.path, isolation_level=None)) as other:
        other.execute("PRAGMA locking_mode=EXCLUSIVE")
        other.execute("BEGIN EXCLUSIVE")
        began = time.monotonic()
        assert box.rare() == frozenset() and time.monotonic() - began < 10
        other.execute("ROLLBACK")
    assert box.rare() == {"kept_reports"}


def test_every_store_that_is_opened_by_an_address_has_its_path_quoted():
    """THE NEXT ONE TOO. In the source: whatever builds an address for SQLite by hand puts nothing into it that is not quoted."""
    found, bare = 0, []
    for path in sorted(Path(collab.__file__).parent.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.JoinedStr) and isinstance(node.values[0], ast.Constant) and str(node.values[0].value) == "file:"
                    and any(isinstance(part, ast.Constant) and str(part.value).startswith("?") for part in node.values)):
                continue
            found += 1
            if not ast.unparse(node.values[1].value).startswith("quote("):
                bare.append(f"{path.name}:{node.lineno}")
    assert found >= 8, "this no longer sees them"
    assert not bare, bare
