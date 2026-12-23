"""`collab url` prints a link. It does not open the hub's database for writing.

For one release candidate it did: to repair a rotation that had crashed between
the database and `hub.json`, the plain command opened a `Store` on every run —
which runs the schema, migrates and commits. So the command people run against
a LIVE hub, sometimes a hub started by another version, was a schema upgrade
from outside; a session whose database had been moved got an empty one created
and an invite minted into it; and a lock held by the hub turned a printed link
into a traceback. The repair is kept for the one state it is for, and that
state is asked about through a connection that cannot write.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import sqlite3

import pytest

from types import SimpleNamespace

from collab import cli
from collab.server import session as session_mod
from collab.server.session import (HubConfig, create_session,
                                   invite_state_unwritten, rotate_invite)
from collab.server.store import Store


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    return tmp_path / ".collab"


@pytest.fixture
def hosted(monkeypatch):
    cfg = create_session("alice", 9000)
    profile = SimpleNamespace(session_id=cfg.session_id, home=None)
    monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
    monkeypatch.setattr(HubConfig, "load", classmethod(lambda cls, sid, home=None: _load(cfg)))
    return cfg


_REAL_LOAD = HubConfig.load.__func__


def _load(cfg):
    return _REAL_LOAD(HubConfig, cfg.session_id)


def _url() -> tuple[int, str]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = cli.cmd_url(argparse.Namespace(session=None, rotate=False))
    return code, out.getvalue()


def _no_store(monkeypatch):
    def opened(*args, **kwargs):
        raise AssertionError("`collab url` opened the hub's database for writing")
    monkeypatch.setattr(session_mod, "Store", opened)


def test_a_live_link_is_printed_without_opening_the_store(hosted, monkeypatch):
    _no_store(monkeypatch)
    code, said = _url()
    assert code == 0 and hosted.invite in said


def test_a_database_that_is_gone_is_not_created_and_no_invite_is_minted(hosted):
    """An empty database made by the command that prints links, with a fresh invite nobody serves."""
    for path in hosted.db_path.parent.glob(hosted.db_path.name + "*"):
        path.unlink()
    assert invite_state_unwritten(hosted) is None
    code, said = _url()
    assert code == 0 and hosted.invite in said
    assert not hosted.db_path.exists()
    assert _load(hosted).invite == hosted.invite


def test_a_database_it_cannot_read_is_cannot_tell_and_the_link_is_still_printed(hosted, monkeypatch):
    hosted.db_path.write_bytes(b"this is not a database, and may be one from another version")
    _no_store(monkeypatch)
    assert invite_state_unwritten(hosted) is None
    code, said = _url()
    assert code == 0 and hosted.invite in said


def test_an_expired_or_spent_link_is_left_as_it_is(hosted, monkeypatch):
    """An old link going out of date is what links do; a new one is the host's decision."""
    store = Store(hosted.db_path)
    try:
        store.replace_invite(hosted.invite, ttl_seconds=-5, max_uses=0)
    finally:
        store.close()
    assert invite_state_unwritten(hosted) == "expired"
    _no_store(monkeypatch)
    code, said = _url()
    assert code == 0 and hosted.invite in said


def _crash_after_the_database(monkeypatch, cfg):
    def dies(*args, **kwargs):
        raise OSError("killed between the database and hub.json")
    with monkeypatch.context() as patched:
        patched.setattr(session_mod, "update_fields", dies)
        with pytest.raises(OSError):
            rotate_invite(cfg)


def test_the_one_state_the_repair_is_for_is_still_repaired(hosted, monkeypatch):
    """`hub.json` names an invite the database deleted: printing it would print a link that opens nothing."""
    old = hosted.invite
    _crash_after_the_database(monkeypatch, _load(hosted))
    if invite_state_unwritten(_load(hosted)) != "absent":
        pytest.fail("the crash did not land between the database and hub.json")
    code, said = _url()
    fresh = _load(hosted).invite
    assert code == 0 and fresh != old and fresh in said and old not in said
    assert invite_state_unwritten(_load(hosted)) == "live"


def test_a_rotation_in_progress_prints_the_link_and_says_so_instead_of_failing(hosted, monkeypatch):
    """2.4.0 printed here; a script calling `collab url` must not start getting exit 1."""
    _crash_after_the_database(monkeypatch, _load(hosted))
    # cmd_url imports the function from the module when it runs, so this is the one it calls.
    monkeypatch.setattr(session_mod, "reconcile_invite",
                        lambda cfg: (_ for _ in ()).throw(session_mod.InviteBusy("held")))
    code, said = _url()
    assert code == 0 and hosted.invite in said and "rotation is in progress" in said


def test_a_locked_database_during_the_repair_is_said_not_raised(hosted, monkeypatch):
    _crash_after_the_database(monkeypatch, _load(hosted))
    monkeypatch.setattr(session_mod, "reconcile_invite",
                        lambda cfg: (_ for _ in ()).throw(sqlite3.OperationalError("database is locked")))
    code, said = _url()
    assert code == 0 and "collab url --rotate" in said


def test_a_session_that_names_no_invite_is_cannot_tell_and_nothing_is_minted(hosted):
    """No invite in hub.json or the config: «cannot tell» (None), never «absent».

    As «absent» – the hash of an empty string, found nowhere by construction –
    it sent `collab url` into the one repair that writes, minting an invite into
    the database for a session that had never named one (review U1, 2026-12-17).
    """
    import json
    hub_json = hosted.dir / "hub.json"
    data = json.loads(hub_json.read_text())
    data["invite"] = ""
    hub_json.write_text(json.dumps(data))
    hosted.invite = ""
    before = hosted.db_path.read_bytes() if hosted.db_path.exists() else None
    assert invite_state_unwritten(hosted) is None
    after = hosted.db_path.read_bytes() if hosted.db_path.exists() else None
    assert before == after
