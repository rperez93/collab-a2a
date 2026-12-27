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


def test_a_client_from_before_sends_the_title_and_it_goes_no_further(deal):
    """As 2.4 and 2.5 do at a claim, with the id; and as their listeners do every five minutes, without it, since a 2.5 hub had answered them so."""
    with deal.as_("ann") as hub:
        hub.task_action("claim", task_id=deal.task)
        for words in ({"task": deal.task}, {}):
            answer = hub.report_activity({"state": "working", "what": TITLE, "files": ["deals/rival.md"], **words})
            assert answer["what"] == activity.PRIVATE_WORK and answer["task"] == deal.task, "what it keeps and sends again has no title either"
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
    assert deal.row("cal")["what"] == TITLE and deal.row("bob")["what"] == activity.PRIVATE_WORK


@pytest.mark.parametrize("length", [1, 40, 112, 113, 114, 115, 116, 117, 118, 119, 120, 121, 200])
def test_a_title_is_known_however_it_was_cut(length):
    """An activity has 120 characters: of a long title its beginning, and of a pull request behind one of 113 to 119 only a part."""
    title = ("word " * 60)[:length - 1] + "x"
    for what in (title, f"{title} (PR #12)", f"{title} (PR #1234567)"):
        assert activity.tells(what.strip()[:activity.MAX_WHAT], title), what
    assert not activity.tells("something else", title) and not activity.tells("", title) and not activity.tells(None, title)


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


def test_what_it_costs_with_a_thousand_private_tasks(deal):
    """Asked for every member at every reading of the roster, and for every line of an activity in the history. MEASURED on 2026-12-27 with thirty members:
    the roster 9 ms and not 5, a history of a hundred such lines 4 ms and not 1; walked through each time they took 27 and 53."""
    import time

    for n in range(1_000):
        deal.store.upsert_task(f"T_{n:012x}", title=f"deal number {n}", state="TASK_STATE_WORKING", owner="cal", owner_id=deal.ids["cal"], room=ROOM, created_by="cal")
    deal.store.private_task(deal.ids["ann"], None, "x")
    began = time.process_time()
    for _ in range(1_000):
        assert deal.store.private_task(deal.ids["ann"], None, "deal number 700")["id"] == f"T_{700:012x}"
    assert time.process_time() - began < 1, "it walks through all of them"
