"""An answer that gives rows and a counter together, «as of 12», is asked again from 12. Read after its rows, the counter had what was written between the
two, and the rows had not: whoever was given it never asked for that again. Each test writes exactly between the two."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from collab.client import capabilities
from collab.compatibility import request_headers
from collab.server import hub as hubs

EXT = "/ext/collab/v1"


def _after(monkeypatch, store, name, write):
    """The store's `name` as it is, and `write` once, as soon as it has read."""
    real, once = getattr(store, name), []

    def reads(*a, **k):
        found = real(*a, **k)
        if not once:
            once.append(1)
            write()
        return found
    monkeypatch.setattr(store, name, reads)


def test_the_whole_list_of_skills_names_no_revision_that_it_has_not(client, session, monkeypatch):
    """A client is told to page on from the revision that stands beside the list."""
    store = session["store"]
    bob = store.add_participant("bob", "bob-token", meta={"skills": [{"name": "old"}]})
    inside = session["app"].state.hub
    _after(monkeypatch, store, "capability_rows", lambda: inside.update_identity(bob.id, {"skills": [{"name": "new", "description": "x"}]}))

    def ask(**params):
        return client.get(EXT + "/participant-skills", params=params, headers=request_headers("bob-token")).json()
    whole = ask()
    held = {p["id"]: [s["name"] for s in p["skills"]] for p in whole["participants"]}
    held.update({p["id"]: [s["name"] for s in p["skills"]] for p in ask(since=whole["roster_rev"], limit=50)["participants"]})
    assert store.participant_by_id(bob.id).meta["skills"][0]["name"] == "new" and held[bob.id] == ["new"], (whole, held)


def test_a_board_is_weighed_as_what_it_was_when_it_was_read(session, monkeypatch):
    """The tasks were read, one of them grew, and the weight of the old ones was kept under the number of the change: from then on, and until a task
    changed again, everybody was sent a board past its share by what had grown."""
    store, inside = session["store"], session["app"].state.hub
    monkeypatch.setattr(hubs, "TASKS_BYTES", 1_500)
    for n in range(5):
        store.upsert_task(f"T_{n}", title="t", state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="alice")
    _after(monkeypatch, store, "tasks", lambda: [store.upsert_task(f"T_{n}", title="t" * 190, state="TASK_STATE_SUBMITTED", owner=None, room="r" * 190,
                                                                   created_by="alice") for n in range(5)])
    inside.snapshot()
    shown = inside.snapshot()
    assert hubs._bytes(shown["tasks"]) <= 1_500 and shown["tasks_more"] > 0

# --- a count that goes back ------------------------------------------------------------------------------

@pytest.fixture()
def reader(live_server, tmp_path, monkeypatch):
    """ann's listener, as far as it keeps what everybody published: it has read as far as this store counts, and reads by its own rule."""
    import asyncio
    import time

    from collab.client import daemon, host_term
    from collab.client.hub_client import HubClient, HubError
    store = live_server["store"]
    ids = {name: store.add_participant(name, f"{name}-token", meta={"orchestration": 1}).id for name in ("ann", "bob")}
    folder = tmp_path / "ann"
    folder.mkdir()
    profile, term = SimpleNamespace(dir=folder), [1]
    monkeypatch.setattr(host_term, "known", lambda _dir: term[0])
    real = capabilities.read_all
    asked, fails = [], []

    def read_all(_profile, **how):
        with HubClient(live_server["base"], "ann-token") as hub:
            asked.append(how.get("anew", False))
            if fails:
                raise fails.pop() or HubError("no answer")
            return real(profile, hub=hub, **how)
    monkeypatch.setattr(capabilities, "read_all", read_all)
    one = daemon.Daemon.__new__(daemon.Daemon)
    one.profile = profile

    def roster():
        with HubClient(live_server["base"], "ann-token") as hub:
            time.sleep(0.002)
            return time.monotonic(), hub.participants()

    def looks(got=None, *, busy=False):
        """One roster, as a listener gets it, and what it does with it; `busy`: another reading is under way."""
        due = []
        one._schedule_refresh = lambda _name, what: due.append(what)
        one._roster_as_of, one.snapshot = got or roster()
        one._maybe_read_capabilities()
        for what in () if busy else due:
            asyncio.run(what())
        return capabilities.cached(folder)["participants"][ids["bob"]]["capabilities"]["review"]

    def says(word):
        store.put_capabilities(ids["bob"], {"v": 1, "orchestration": 1, "review": word})
    return SimpleNamespace(store=store, bob=ids["bob"], looks=looks, says=says, term=term, asked=asked, folder=folder, one=one, fails=fails, roster=roster,
                           real=lambda **how: real(profile, **how), base=live_server["base"], host=store.participants()[0].id)


def _put_back(store, to):
    """As a backup has it: every count is what it was at `to`."""
    with store._lock:
        for n, (who,) in enumerate(store._db.execute("SELECT participant_id FROM capabilities ORDER BY rev").fetchall()):
            store._db.execute("UPDATE capabilities SET rev=? WHERE participant_id=?", (-1 - n, who))
        for n, (who,) in enumerate(store._db.execute("SELECT participant_id FROM capabilities ORDER BY rev DESC").fetchall()):
            store._db.execute("UPDATE capabilities SET rev=? WHERE participant_id=?", (to - n, who))
        store._db.commit()


def _begun_and_put_back(reader):
    """ann's listener has read that bob reviews. The host is put back, and bob says «off» under a number that the listener has passed. Its place."""
    for word in ("off", "periodic") * 5:
        reader.says(word)
    assert reader.looks() == "periodic"
    place = reader.store.roster_rev()
    _put_back(reader.store, place - 5)
    reader.says("off")
    return place


def _others_publish(reader, up_to):
    while reader.store.roster_rev() < up_to:
        reader.store.bump_roster(reader.host)


def test_a_host_put_back_from_a_backup_counts_on_and_its_members_read_it(reader):
    """bob stopped reviewing under a number that ann's listener had already: it went on for good believing that he reviews."""
    _begun_and_put_back(reader)
    assert reader.looks() == "off" and reader.asked[-1] is True
    reader.says("periodic")
    assert reader.looks() == "periodic" and reader.asked[-1] is False, "and from there on by what moved"


@pytest.mark.parametrize("past", [-1, 0, 1, 20])
def test_also_where_the_count_has_come_to_our_place_or_past_it_before_we_look(reader, past):
    """The total says nothing any more. The number that a member's own row has does."""
    place = _begun_and_put_back(reader)
    _others_publish(reader, place + past)
    assert reader.looks() == "off"


@pytest.mark.parametrize("why", ["it fails", "another is under way", "it is put back again"])
def test_a_reading_that_did_not_come_about_is_not_forgotten(reader, why):
    """A hub that has just come back is slow. The minute was noted as the reading was asked for, the count passed our place meanwhile, and the sign was gone."""
    place = _begun_and_put_back(reader)
    if why == "it fails":
        reader.fails.append(None)
        reader.looks()
    elif why == "another is under way":
        reader.looks(busy=True)
    else:
        assert reader.looks() == "off"
        reader.says("periodic")
        assert reader.looks() == "periodic"
        _put_back(reader.store, reader.store.roster_rev() - 3)
        reader.says("off")
        reader.looks()                                      # within the minute
        place = max(place, reader.store.roster_rev() + 3)
    _others_publish(reader, place + 1)
    if why == "it is put back again":
        reader.looks()
        reader.one._anew_at -= 61
    assert reader.looks() == "off", "at the next look, and for a second time once the minute is over"


def test_another_host_counts_for_itself(reader):
    """The one after a host that was put back: its count may be past ours, and has had other changes under the numbers that we have."""
    place = _begun_and_put_back(reader)
    _others_publish(reader, place + 1)
    reader.term[0] = 2
    assert reader.looks() == "off"


def _other_words_under_the_same_number(reader):
    """What no number shows: only that another host counts."""
    reader.says("periodic")
    assert reader.looks() == "periodic"
    with reader.store._lock:
        reader.store._db.execute("UPDATE capabilities SET doc=replace(doc, 'periodic', 'off') WHERE participant_id=?", (reader.bob,))
        reader.store._db.commit()


def test_the_listener_asks_for_the_term_by_itself(reader):
    _other_words_under_the_same_number(reader)
    assert reader.looks() == "periodic", "the same host: this is what is not told"
    reader.term[0] = 2
    assert reader.looks() == "off"
    looked = len(reader.asked)
    reader.looks()
    assert len(reader.asked) == looked, "once for each term"


def test_so_does_whoever_reads_without_a_roster(reader):
    """`collab join`, into a folder that has what was read before."""
    from collab.client.hub_client import HubClient
    _other_words_under_the_same_number(reader)
    reader.term[0] = 2
    with HubClient(reader.base, "ann-token") as hub:
        assert reader.real(hub=hub)["participants"][reader.bob]["capabilities"]["review"] == "off"


@pytest.mark.parametrize("kept", ["0", "none"])
def test_a_term_that_was_not_known_at_the_reading_hides_no_other_host(reader, kept):
    """At the first reading behind a join it is 0, and a copy from before this has none."""
    import json
    reader.term[0] = 0
    place = _begun_and_put_back(reader)
    if kept == "none":
        path = reader.folder / capabilities.CACHE
        path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != "term"}))
    _others_publish(reader, place + 1)
    reader.term[0] = 2
    assert reader.looks() == "off"


def test_two_hosts_in_turn_do_not_have_everything_read_at_every_look(reader):
    """Two programs at one address, one counting behind the other: each look was a reading from the start."""
    _begun_and_put_back(reader)
    reader.looks()

    def turn():
        _put_back(reader.store, reader.store.roster_rev() - 1)
        reader.looks()
    for _ in range(4):
        turn()
    reader.one._anew_at -= 50
    turn()
    assert reader.asked.count(True) == 1, reader.asked
    reader.one._anew_at -= 11
    turn()
    assert reader.asked.count(True) == 2, "and it is not forgotten: once the minute is over it is read"


def test_a_member_that_the_new_count_does_not_know_is_held_no_longer(reader):
    """It joined after the backup was made, and nobody else has moved. Kept, it stood among those who may be asked, of a session that has no such member."""
    reader.says("periodic")
    reader.looks()
    eve = reader.store.add_participant("eve", "eve-token", meta={"orchestration": 1}).id
    reader.looks()
    assert eve in capabilities.cached(reader.folder)["participants"]
    with reader.store._lock:
        for table, column in (("capabilities", "participant_id"), ("participants", "id")):
            reader.store._db.execute(f"DELETE FROM {table} WHERE {column}=?", (eve,))
        reader.store._db.commit()
    assert reader.looks() == "periodic" and eve not in capabilities.cached(reader.folder)["participants"]


def test_a_number_that_one_had_who_is_gone_now_is_another_members(reader):
    """eve joined last, behind the backup. It knows no eve, and bob publishes under what was her number: the count is as high as ours, and his row alone,
    at the very top, tells."""
    reader.says("periodic")
    eve = reader.store.add_participant("eve", "eve-token", meta={"orchestration": 1}).id
    assert reader.looks() == "periodic"
    place = reader.store.roster_rev()
    with reader.store._lock:
        for table, column in (("capabilities", "participant_id"), ("participants", "id")):
            reader.store._db.execute(f"DELETE FROM {table} WHERE {column}=?", (eve,))
        reader.store._db.commit()
    reader.says("off")
    assert reader.store.roster_rev() == place and reader.looks() == "off"


def test_one_host_never_sends_us_back_to_the_start(reader):
    """Rosters out of order too: one that was asked for before the last reading shows less than we have, and other numbers."""
    reader.says("periodic")
    old = None
    for n in range(60):
        (reader.says(("off", "periodic")[n // 2 % 2]) if n % 2 else reader.store.bump_roster(reader.host))
        if n % 7 == 0:
            old = reader.roster()
        reader.looks()
        if n % 5 == 0:
            reader.looks(old)
        reader.one._anew_at = float("-inf")
    assert True not in reader.asked and reader.looks() == "periodic"


@pytest.mark.parametrize("off", [-7200, 7200])
def test_a_clock_that_was_set_changes_nothing(reader, monkeypatch, off):
    """By the wall clock a lower count was passed over until the clock had caught up, and the count was past us by then."""
    import time
    real = time.time
    place = _begun_and_put_back(reader)
    monkeypatch.setattr(time, "time", lambda: real() + off)
    assert reader.looks() == "off" and reader.store.roster_rev() < place
