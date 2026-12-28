"""S2.8: what a task in a private room is called is its members' alone.

CLAIMING ONE PUT ITS TITLE ON EVERYBODY'S ROSTER AND IN #general, twice, where neither the room nor the task was to be seen. The hub took the task's id out of the
words and left the words; and with the id gone, nothing that ended the task found them again. Played through a real hub: ann and cal are in the room, bob is not.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from collab import activity, cli
from collab.client.hub_client import HubClient
from collab.config import SessionProfile
from collab.protocol import DEFAULT_ROOM, KIND_ACTIVITY, Envelope

TITLE, ROOM = "buy the rival before the summer", "deals"


@pytest.fixture
def deal(live_server, tmp_path, monkeypatch, capsys):
    store = live_server["store"]
    for name in ("ann", "bob", "cal"):
        store.add_participant(name, f"{name}-token", meta={"orchestration": 1})
    ids = {p.name: p.id for p in store.participants()}

    def as_(name):
        return HubClient(live_server["base"], f"{name}-token")
    with as_("ann") as ann:
        ann.create_room(ROOM, private=True, members=[ids["cal"]])
        ann.task_action("propose", title=TITLE, room=ROOM)
        task = next(t["id"] for t in ann.tasks() if t["title"] == TITLE)
    profiles = {}
    for name in ("ann", "bob", "cal"):
        profiles[name] = SessionProfile(session_id="s_test", url=live_server["base"], name=name, host_name="alice", token=f"{name}-token",
                                        home=str(tmp_path / name), participant_id=ids[name])
        profiles[name].save(make_current=False)

    def types(who, *words):
        for asks in ("_require_profile", "_require_own_profile"):
            monkeypatch.setattr(cli, asks, lambda args: profiles[who])
        args = cli.build_parser().parse_args(list(words))
        status = args.func(args)
        return status, capsys.readouterr().out

    def row(reader, of="ann"):
        with as_(reader) as hub:
            return next(p for p in hub.participants()["participants"] if p["name"] == of).get("activity") or {}

    def told(reader):
        """Everything that a member is served: the roster, the board, the history, and what a listener that joins now is sent of all that was."""
        with as_(reader) as hub:
            return json.dumps([hub.snapshot(), hub.participants(), hub.tasks(), [e.to_dict() for e in hub.history(limit=200)],
                               hub.replay_page(0, limit=200)], ensure_ascii=False)
    return SimpleNamespace(store=store, ids=ids, as_=as_, task=task, types=types, row=row, told=told, profiles=profiles)


def _outside(deal):
    said = deal.told("bob")
    assert TITLE not in said and deal.task not in said and "summer" not in said, said[:2000]


def test_whoever_is_outside_reads_private_work_and_the_rooms_members_what_it_is(deal):
    assert deal.types("ann", "task", "claim", "--id", deal.task)[0] == 0
    _outside(deal)
    assert (deal.row("bob")["state"], deal.row("bob")["what"]) == ("working", activity.PRIVATE_WORK)
    for member in ("cal", "ann"):
        assert deal.row(member)["what"] == TITLE and deal.row(member)["task"] == deal.task
    with deal.as_("bob") as hub:
        assert [e.text for e in hub.history(limit=50) if e.kind == KIND_ACTIVITY] == [activity.PRIVATE_WORK]


@pytest.mark.parametrize("ends", ["release", "cancel", "complete", "handoff"])
def test_the_words_end_with_the_task(deal, ends):
    """THE TITLE STOOD THERE AFTER IT: released, reported or cancelled, the hub looked for a task's id in words that had none."""
    deal.types("ann", "task", "claim", "--id", deal.task)
    deal.types("ann", "task", ends, "--id", deal.task, *(("--to", "cal") if ends == "handoff" else ()))
    if ends == "handoff":
        assert deal.types("cal", "task", "claim", "--id", deal.task)[0] == 0
        assert deal.row("bob", "cal")["what"] == activity.PRIVATE_WORK and deal.row("ann", "cal")["what"] == TITLE
    for reader in ("bob", "cal"):
        assert deal.row(reader).get("state") in (None, "idle") and "what" not in deal.row(reader)
    _outside(deal)


@pytest.mark.parametrize("ends", ["release", "cancel"])
def test_a_client_that_goes_on_about_a_task_it_let_go_is_shown_at_nothing(deal, ends):
    """Its command cleared nothing on its own machine, and its listener renews the words with the task's name: over with the task, for the room too."""
    with deal.as_("ann") as hub:
        hub.task_action("claim", task_id=deal.task)
        hub.task_action(ends, task_id=deal.task)
    _said(deal, "ann", what=WORDS, task=deal.task)
    assert deal.row("bob") == {} == deal.row("cal") and "MARKERWORD" not in deal.told("bob")


def test_a_client_from_before_sends_the_title_and_it_goes_no_further(deal):
    """As 2.4 and 2.5 do at a claim, with the id; and as their listeners do every five minutes, without it, since a 2.5 hub had answered them so."""
    with deal.as_("ann") as hub:
        hub.task_action("claim", task_id=deal.task)
        for words in ({"task": deal.task}, {}):
            answer = hub.report_activity({"state": "working", "what": TITLE, "files": ["deals/rival.md"], **words})
            assert not words or answer["what"] == activity.PRIVATE_WORK and answer["task"] == deal.task, "what it keeps and sends again has no title either"
            _outside(deal)
            assert "rival.md" not in deal.told("bob") and deal.row("cal")["what"] == TITLE
        hub.report_activity({"state": "quiet", "what": TITLE})
    _outside(deal)


def test_a_pull_request_on_it_names_it_to_nobody_outside(deal):
    with deal.as_("ann") as hub:
        hub.task_action("claim", task_id=deal.task)
        hub.report_activity({"state": "idle"})
    deal.types("ann", "task", "pr", "--id", deal.task, "--url", "https://github.com/o/r/pull/12", "--number", "12")
    _outside(deal)
    assert deal.row("cal")["what"] == f"{TITLE} (PR #12)" and deal.row("bob")["what"] == activity.PRIVATE_WORK


@pytest.mark.parametrize("length", [1, 40, 112, 113, 114, 115, 116, 117, 118, 119, 120, 121, 200])
def test_a_title_is_known_however_it_was_cut(length):
    """An activity has 120 characters: of a long title its beginning, and of a pull request behind one of 113 to 119 only a part."""
    title = ("word " * 60)[:length - 1] + "x"
    for what in (title, f"{title} (PR #12)", f"{title} (PR #1234567)"):
        assert activity.shown_title(title) in activity.titles(what.strip()[:activity.MAX_WHAT]), what
    for what in ("something else", f"about {title}", f"{title}.", "", None):
        assert activity.shown_title(title) not in activity.titles(what) or length >= 119, "exactly that title, and nothing like it"


def test_words_of_ones_own_about_it_are_the_rooms_too(deal):
    """`collab working --task` of a private task went to everybody, and nothing said so."""
    deal.types("ann", "task", "claim", "--id", deal.task)
    deal.types("ann", "working", "talking to their bank", "--task", deal.task)
    assert "their bank" not in deal.told("bob") and deal.row("cal")["what"] == "talking to their bank"


def test_what_a_hub_from_before_has_kept_is_served_to_nobody_outside(deal):
    """The member's row, and the lines in #general: written yesterday, with the title and without the id. A member of the room has them as they were."""
    with deal.as_("ann") as hub:
        hub.task_action("claim", task_id=deal.task)
    with deal.store.edit_meta(deal.ids["ann"]) as meta:
        meta["activity"] = {"state": "working", "what": TITLE, "since": 1.0, "updated_at": 1.0, "stated_at": 1.0}
    deal.store.append(Envelope(kind=KIND_ACTIVITY, sender="ann", sender_id=deal.ids["ann"], room=DEFAULT_ROOM, text=TITLE, body={"state": "working", "what": TITLE}))
    _outside(deal)
    assert deal.row("bob")["what"] == activity.PRIVATE_WORK and deal.told("cal").count(TITLE) >= 3
    with deal.as_("ann") as hub:
        hub.task_action("release", task_id=deal.task)
    assert deal.row("bob") == {} or "what" not in deal.row("bob")
    _outside(deal)


def test_nobody_outside_can_try_a_title_and_see_whether_it_is_one(deal):
    """Words are looked at for a title only where their sender reads the room: hidden from others, or changed, they would have said that they are right."""
    with deal.as_("bob") as hub:
        assert hub.report_activity({"state": "working", "what": TITLE})["what"] == TITLE
    assert deal.row("cal", "bob")["what"] == TITLE == deal.row("bob", "bob")["what"]
    with deal.as_("bob") as hub:
        assert TITLE in [e.text for e in hub.history(limit=50)]


def test_an_open_tasks_title_is_told_as_ever(deal):
    """In the open room, and in one with a name that everybody may read."""
    with deal.as_("ann") as hub:
        hub.create_room("web")
    for title, room in (("tidy the page", "general"), ("mend the footer", "web")):
        with deal.as_("ann") as hub:
            hub.task_action("propose", title=title, room=room)
            task = next(t["id"] for t in hub.tasks() if t["title"] == title)
        deal.types("ann", "task", "claim", "--id", task)
        assert deal.row("bob")["what"] == title and deal.row("bob")["task"] == task and title in deal.told("bob")


def test_a_claim_sends_no_title_and_keeps_none_to_send_again(deal, monkeypatch):
    """What leaves this machine, and what its listener will say again in five minutes: a hub from before passes on whatever it is sent."""
    sent, real = [], HubClient.report_activity
    monkeypatch.setattr(HubClient, "report_activity", lambda self, said: (sent.append(said), real(self, said))[1])
    status, out = deal.types("ann", "task", "claim", "--id", deal.task)
    assert status == 0 and "everyone's roster now shows you at private work, and its room's members what it is" in out
    assert [(said["what"], said["task"]) for said in sent] == [(activity.PRIVATE_WORK, deal.task)]
    assert TITLE not in json.dumps(activity.read_local(deal.profiles["ann"]))


@pytest.mark.parametrize("hub_says, sends", [({"what": activity.PRIVATE_WORK}, activity.PRIVATE_WORK), ({"what": TITLE, "private": True}, activity.PRIVATE_WORK),
                                             ({"what": TITLE}, TITLE), ({}, activity.PRIVATE_WORK), (None, activity.PRIVATE_WORK)])
def test_the_command_sends_no_title_that_a_hub_might_pass_on(monkeypatch, hub_says, sends):
    """A 2.5 hub tells everybody what it is sent. It has «private work» in the member's own row by then, and a hub that does not say is sent no title."""
    from collab.client.hub_client import HubError

    class Hub:
        def __enter__(self):
            if hub_says is None:
                raise HubError("nobody there")
            return self

        def __exit__(self, *gone):
            return False

        def participants(self):
            return {"participants": [{"id": "p_ann", "activity": hub_says}]}
    monkeypatch.setattr(cli, "_client", lambda profile: Hub())
    assert cli._words_for_a_claim(SimpleNamespace(participant_id="p_ann"), {"title": TITLE, "room": ROOM}) == sends
    assert cli._words_for_a_claim(SimpleNamespace(participant_id="p_ann"), {"title": TITLE, "room": "general"}) == TITLE


def _line(deal, who, what, **body):
    """A line in the open room as a 2.5 hub wrote it."""
    deal.store.append(Envelope(kind=KIND_ACTIVITY, sender=who, sender_id=deal.ids[who], room=DEFAULT_ROOM, text=what, body={"state": "working", "what": what, **body}))


def _said(deal, who, **words):
    with deal.as_(who) as hub:
        return hub.report_activity({"state": "working", **words})


WORDS = "ringing MARKERWORD bank"


@pytest.mark.parametrize("then", [{"state": "quiet", "decayed": True, "what": WORDS}, {"state": "idle", "what": WORDS}, {"what": WORDS}, {"what": "something else"},
                                  {"what": WORDS, "files": ["deals/MARKERWORD.md"]}, {"state": "quiet", "what": WORDS, "task": True}, {"state": "idle", "what": WORDS, "task": True}])
@pytest.mark.parametrize("ended", [False, True])
def test_what_comes_after_words_of_a_private_task_is_kept_in_too(deal, then, ended):
    """A STATUS THAT DECAYED BROUGHT THE WORDS TO EVERYBODY: it was sent without the task, by our own listener. Every state there is, and whatever a client leaves
    out, until its agent says something new. Also where the task has ended meanwhile and the client goes on with its words."""
    deal.types("ann", "task", "claim", "--id", deal.task)
    _said(deal, "ann", what=WORDS, task=deal.task, restate=True)
    if ended:
        with deal.as_("ann") as hub:
            hub.task_action("handoff", task_id=deal.task, to="cal")
        _said(deal, "ann", what=WORDS)              # before it is taken, and so before the hub has shown her idle
        with deal.as_("cal") as hub:
            hub.task_action("claim", task_id=deal.task)
    _said(deal, "ann", **{**then, **({"task": deal.task} if "task" in then else {})})
    assert "MARKERWORD" not in deal.told("bob") and deal.row("bob").get("what") in (None, activity.PRIVATE_WORK)
    if not ended and then["what"] == WORDS:
        assert deal.row("cal")["what"] == WORDS, "and its room reads it whole"


def test_until_she_says_something_new_that_is_about_no_private_task(deal):
    """THE PRICE, and where it ends: while she holds one, nothing that she says without naming a task goes to everybody."""
    deal.types("ann", "task", "claim", "--id", deal.task)
    deal.types("ann", "working", "reading the docs")
    assert deal.row("bob")["what"] == activity.PRIVATE_WORK and deal.row("cal")["what"] == "reading the docs"
    deal.types("ann", "task", "release", "--id", deal.task)
    deal.types("ann", "working", "reading the docs")
    assert deal.row("bob")["what"] == "reading the docs"
    with deal.as_("ann") as hub:
        hub.task_action("claim", task_id=deal.task)
        hub.task_action("propose", title="tidy the page")
        open_one = next(t["id"] for t in hub.tasks() if t["title"] == "tidy the page")
        hub.task_action("claim", task_id=open_one)
    assert deal.row("bob")["what"] == "tidy the page" and deal.row("bob")["task"] == open_one, "one that names an open task is for everybody"


@pytest.mark.parametrize("who", ["cal", "bob"])
@pytest.mark.parametrize("words", ["a task of that title", "her own words"])
def test_nobody_silences_somebody_with_a_private_task_of_the_same_words(deal, who, words):
    """bob makes a room, lets ann in without asking her, and proposes there what she says that she does: her row was empty for everybody."""
    with deal.as_("ann") as hub:
        hub.task_action("propose", title="tidy the page")
        task = next(t["id"] for t in hub.tasks() if t["title"] == "tidy the page")
    deal.types("ann", *(("task", "claim", "--id", task) if words.startswith("a task") else ("working", "tidy the page")))
    with deal.as_(who) as hub:
        hub.create_room("theirs", private=True, members=[deal.ids["ann"]])
        hub.task_action("propose", title="tidy the page", room="theirs")
    before = deal.row("cal")
    _said(deal, "ann", **{k: v for k, v in activity.read_local(deal.profiles["ann"]).items() if k in ("what", "task")})
    for reader in ("bob", "cal"):
        assert deal.row(reader)["what"] == "tidy the page" == before["what"], reader
    with deal.as_("bob") as hub:
        assert [e.text for e in hub.history(limit=50) if e.kind == KIND_ACTIVITY] == ["tidy the page"] * 2


@pytest.mark.parametrize("how", ["leaves", "is taken out"])
@pytest.mark.parametrize("names", [True, False])
def test_who_is_not_in_the_room_any_more_brings_nothing_out_of_it(deal, how, names):
    """Her machine has the title from a 2.5 hub, and sends it every five minutes: each was a new line for everybody. And leaving is answered, where it was a 500."""
    with deal.as_("ann") as hub:
        hub.task_action("claim", task_id=deal.task)
    _said(deal, "ann", what=TITLE, task=deal.task)
    if how == "leaves":
        with deal.as_("ann") as hub:
            assert deal.ids["ann"] not in str(hub.room_members(ROOM, remove=[deal.ids["ann"]]))
    else:
        deal.store.remove_room_member(ROOM, deal.ids["ann"])
    for words in ({"state": "working", "what": TITLE}, {"state": "quiet", "what": TITLE}, {"state": "working", "what": WORDS, "files": ["MARKERWORD.md"]}):
        answer = _said(deal, "ann", **words, **({"task": deal.task} if names else {}))
        _outside(deal)
        assert "MARKERWORD" not in deal.told("bob") and "task" not in answer or not names
    assert TITLE not in json.dumps(deal.row("ann")), "she reads that room no more"


def test_a_title_that_was_changed_does_not_bring_the_old_one_out(deal):
    with deal.as_("ann") as hub:
        hub.task_action("claim", task_id=deal.task)
    _said(deal, "ann", what=TITLE, task=deal.task)
    deal.store._db.execute("UPDATE tasks SET title='another name' WHERE id=?", (deal.task,))
    deal.store._task_rev += 1
    _said(deal, "ann", what=TITLE)
    _outside(deal)


@pytest.mark.parametrize("whose", ["ann's yet", "cal's, and done", "nobody's"])
@pytest.mark.parametrize("guess", [TITLE, "a wrong guess"])
def test_nobody_learns_from_an_old_line_whether_a_guess_is_right(deal, whose, guess):
    """bob makes a room, lets ann in, and proposes his guess there. The right one made her old line appear to him: his own task was taken for the one it is about."""
    with deal.as_("ann") as hub:
        hub.task_action("claim", task_id=deal.task)
        if whose.startswith("cal"):
            hub.task_action("handoff", task_id=deal.task, to="cal")
        elif whose.startswith("nobody"):
            hub.task_action("release", task_id=deal.task)
    if whose.startswith("cal"):
        with deal.as_("cal") as hub:
            hub.task_action("claim", task_id=deal.task)
            hub.task_action("cancel", task_id=deal.task)
    _line(deal, "ann", TITLE)
    before = deal.told("bob").count("summer")
    with deal.as_("bob") as hub:
        hub.create_room("guesses", private=True, members=[deal.ids["ann"]])
        hub.task_action("propose", title=guess, room="guesses")
        lines = [e.text for e in hub.history(limit=100) if e.kind == KIND_ACTIVITY]
    assert before == 0 and TITLE not in lines
    with deal.as_("cal") as hub:
        assert TITLE not in [e.text for e in hub.history(limit=100) if e.kind == KIND_ACTIVITY], "bob's own room has a task now, and she does not read that one"


@pytest.mark.parametrize("title", ["x" * 119 + " and more", "x" * 200, "  spaces around  ", "y" * 120 + " z"])
def test_an_open_tasks_long_title_is_told_as_it_was(deal, title):
    """One whose 120th character is a space was sent as «private work»: the two sides cut it differently."""
    with deal.as_("ann") as hub:
        hub.create_room("web")
        hub.task_action("propose", title=title, room="web")
        task = next(t["id"] for t in hub.tasks() if t["room"] == "web")
    deal.types("ann", "task", "claim", "--id", task)
    assert activity.shown_title(deal.row("bob")["what"]) == activity.shown_title(title)


@pytest.mark.parametrize("since", ["she holds it yet", "she has let it go", "its title was changed"])
def test_what_a_hub_from_before_kept_of_her_own_words_is_kept_in(deal, since):
    """THAT HUB TOOK THE ID OUT and kept the words: what they were about is not known. The row, the line in the open room, and what her client goes on saying."""
    import time
    with deal.as_("ann") as hub:
        hub.task_action("claim", task_id=deal.task)
    now, words = time.time(), TITLE if since.startswith("its title") else WORDS
    with deal.store.edit_meta(deal.ids["ann"]) as meta:
        meta["activity"] = {"state": "working", "what": words, "since": now, "updated_at": now, "stated_at": now}
    _line(deal, "ann", words)
    if since == "she has let it go":
        with deal.as_("ann") as hub:
            hub.task_action("release", task_id=deal.task)
    elif since.startswith("its title"):
        deal.store._db.execute("UPDATE tasks SET title='another name' WHERE id=?", (deal.task,))
        deal.store._task_rev += 1
    for again in (False, True):
        if again:
            _said(deal, "ann", what=words)
        said = deal.told("bob")
        assert "MARKERWORD" not in said and "summer" not in said and deal.row("bob")["what"] == activity.PRIVATE_WORK
    assert deal.told("cal").count(words) >= 2, "and its room reads the row and the line"
    deal.types("ann", "task", "release", "--id", deal.task)
    deal.types("ann", "working", "something new")
    assert deal.row("bob")["what"] == "something new"


def test_nobody_is_silenced_by_a_room_that_they_were_let_into_afterwards(deal):
    """Words from before are kept in for the rooms that she was in as she said them. bob makes another, with ann in it."""
    import time
    deal.store.remove_room_member(ROOM, deal.ids["ann"])
    now = time.time()
    with deal.store.edit_meta(deal.ids["ann"]) as meta:
        meta["activity"] = {"state": "working", "what": "reviewing the docs", "since": now, "updated_at": now, "stated_at": now}
    with deal.as_("bob") as hub:
        hub.create_room("theirs", private=True, members=[deal.ids["ann"]])
        hub.task_action("propose", title="anything", room="theirs")
    _said(deal, "ann", what="reviewing the docs")
    assert deal.row("cal")["what"] == "reviewing the docs"


@pytest.mark.parametrize("how", ["left_and_holds", "left_with_the_title"])
def test_a_row_from_before_of_somebody_who_is_in_the_room_no_more(deal, how):
    """THE ROOMS THAT SHE IS IN say nothing then: that she holds the task does, or that her words are its very title."""
    import time
    with deal.as_("ann") as hub:
        hub.task_action("claim", task_id=deal.task)
        if how == "left_with_the_title":
            hub.task_action("release", task_id=deal.task)
    now, words = time.time(), WORDS if how == "left_and_holds" else TITLE
    with deal.store.edit_meta(deal.ids["ann"]) as meta:
        meta["activity"] = {"state": "working", "what": words, "since": now, "updated_at": now, "stated_at": now}
    deal.store.remove_room_member(ROOM, deal.ids["ann"])
    for again in (False, True):
        if again:
            _said(deal, "ann", what=words)
        assert deal.row("bob")["what"] == activity.PRIVATE_WORK and words not in deal.told("bob") and deal.row("cal")["what"] == words


def test_nobody_in_particular_reads_no_private_room(deal):
    """The hub asks for itself too, with no reader: what it makes of that goes to everybody."""
    from collab.server.private_activity import served
    deal.types("ann", "task", "claim", "--id", deal.task)
    ann = next(p for p in deal.store.participants() if p.id == deal.ids["ann"])
    assert [served(deal.store, ann, who, open_tasks={}, last_spoke=0.0)["what"] for who in (None, "", "p_nobody", deal.ids["cal"])] == [activity.PRIVATE_WORK] * 3 + [TITLE]


def test_the_decay_names_the_task_that_it_stands_in_for(deal):
    """Both halves: our own listener says what its last words were about, and the hub needs it from none that does not."""
    import asyncio
    import types

    from collab.client.daemon import Daemon
    deal.types("ann", "task", "claim", "--id", deal.task)
    profile = deal.profiles["ann"]
    activity.write_local(profile, {**activity.read_local(profile), "what": WORDS, "updated_at": 1.0, "stated_at": 1.0})
    listener, sent = Daemon.__new__(Daemon), []
    listener.profile, listener._figures_moved_at = profile, 0.0

    async def publish(self, said):
        sent.append(said)
    listener._publish_activity = types.MethodType(publish, listener)
    asyncio.run(listener._maybe_decay_activity())
    assert [(said["state"], said["task"]) for said in sent] == [("quiet", deal.task)]


def test_an_old_line_that_names_an_open_task_is_everybodys_as_ever(deal):
    _line(deal, "ann", "tidy the page", task="T_000000000001")
    with deal.as_("bob") as hub:
        assert "tidy the page" in [e.text for e in hub.history(limit=50)]


def test_a_hub_from_before_that_opens_this_session_has_no_words_to_serve(deal):
    """2.5 SERVES THE ROW AS IT STANDS to everybody. The words are beside it, where it does not look, and what it writes itself is not taken for ours later."""
    from collab.server import private_activity
    deal.types("ann", "task", "claim", "--id", deal.task)
    _said(deal, "ann", what=WORDS, task=deal.task)
    meta = next(p.meta for p in deal.store.participants() if p.id == deal.ids["ann"])
    assert meta["activity"]["what"] == activity.PRIVATE_WORK and "task" not in meta["activity"] and private_activity.kept_in(meta)["said"]["what"] == WORDS
    with deal.store.edit_meta(deal.ids["ann"]) as meta:
        meta["activity"] = {"state": "working", "what": "said to the other hub", "since": 1.0, "updated_at": 2.0, "stated_at": 2.0}
        assert private_activity.kept_in(meta) is None
    with deal.as_("ann") as hub:
        hub.task_action("release", task_id=deal.task)
    assert deal.row("bob")["what"] == "said to the other hub"


def test_somebody_who_reads_one_of_two_rooms_reads_neithers_words(deal):
    """She holds a task in each, and her words name none: whose they are is not known, so they are for whoever reads both."""
    with deal.as_("ann") as hub:
        hub.create_room("other", private=True, members=[deal.ids["bob"], deal.ids["cal"]])
        hub.task_action("propose", title="another", room="other")
        other = next(t["id"] for t in hub.tasks() if t["title"] == "another")
        for task in (deal.task, other):
            hub.task_action("claim", task_id=task)
    _said(deal, "ann", what=WORDS)
    assert deal.row("bob")["what"] == activity.PRIVATE_WORK and deal.row("cal")["what"] == WORDS
    assert deal.store.participant_by_id(deal.ids["ann"]) and "MARKERWORD" not in deal.told("bob")


@pytest.mark.parametrize("does", ["renews", "decays"])
def test_a_whole_listener_brings_nothing_out(live_server, tmp_path, monkeypatch, capsys, does):
    """Played through: the command, the listener's own beat, and what it says by itself five minutes later or when nothing has been heard of its agent."""
    from collab import config
    from collab.client import daemon as listener
    from whole_daemon import World, until
    world = World(live_server, tmp_path / "cal")
    for asks in ("_require_profile", "_require_own_profile"):
        monkeypatch.setattr(cli, asks, lambda args: world.profile)

    def types(*words):
        args = cli.build_parser().parse_args(list(words))
        return args.func(args)
    with HubClient(live_server["base"], "cal-token") as cal, HubClient(live_server["base"], "hal-token") as hal:
        cal.create_room(ROOM, private=True, members=[world.people["ann"].id])
        cal.task_action("propose", title=TITLE, room=ROOM)
        task = next(t["id"] for t in cal.tasks() if t["title"] == TITLE)

        def lines():
            return [(e.body.get("state"), e.text) for e in hal.history(limit=200) if e.kind == KIND_ACTIVITY]

        def life(daemon):
            types("task", "claim", "--id", task)
            types("working", WORDS, "--task", task)
            until(lambda: daemon._last_activity.get("what") == WORDS, "said by the listener", 20)
            before = len(lines())
            if does == "renews":
                monkeypatch.setattr(listener, "ACTIVITY_REFRESH", 0.5)
            else:
                monkeypatch.setattr(config, "activity_stale_after", lambda: 0.01)
                daemon._figures_moved_at = 0.0
            until(lambda: len(lines()) >= before + 2 or lines()[-1][0] == "quiet", "said again by itself", 40)
        world.run(life, 90)
        seen = json.dumps([hal.snapshot(), [e.to_dict() for e in hal.history(limit=200)]])
        assert "MARKERWORD" not in seen and TITLE not in seen and (does == "renews" or lines()[-1] == ("quiet", activity.PRIVATE_WORK))
        with HubClient(live_server["base"], "ann-token") as ann:
            assert next(p for p in ann.participants()["participants"] if p["name"] == "cal")["activity"]["what"] == WORDS


def test_what_it_costs_with_thousands_of_private_tasks(deal):
    """EVERY LINE LOOKED AT EVERY TASK of its title: a replay of 1,000 lines took 479 to 588 ms of processor with 2,000 of one title. MEASURED on 2026-12-27:
    16 to 19, and 14 to 23 with none."""
    import time

    for n in range(2_000):
        deal.store.upsert_task(f"T_{n:012x}", title="one title for all", state="TASK_STATE_WORKING", owner="cal", owner_id=deal.ids["cal"], room=ROOM, created_by="cal")
    for _ in range(300):
        _line(deal, "ann", "one title for all")
    deal.store.history(viewer=deal.ids["bob"], limit=1)
    began = time.process_time()
    for _ in range(3):
        assert not [e for e in deal.store.history(viewer=deal.ids["bob"], limit=300) if e.kind == KIND_ACTIVITY]
    assert (time.process_time() - began) / 3 < 0.2, "each line looks at every task"
