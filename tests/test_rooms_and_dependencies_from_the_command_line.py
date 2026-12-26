"""`collab rooms` says who is in a private room, and `collab task propose` what a task waits for.

The hub's side of both is held by its own tests. Held here: what the command
line SENDS, and that a flag which cannot mean anything is refused rather than
dropped — an open room «with members», a dependency on a task that is not being
proposed — because each of those silently did something other than what was
typed.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from collab import cli


class Hub:
    def __init__(self):
        self.created, self.membership, self.tasks = [], [], []
        self.private, self.open_already = set(), set()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def rooms(self):
        return ["general"]

    def create_room(self, name, *, private=False, members=None):
        self.created.append((name, private, members))
        if private and name not in self.open_already:
            self.private.add(name)                  # an existing open room stays open, as on the real hub
        return ["general", name]

    def room_members(self, room, *, add=None, remove=None):
        if add is None and remove is None:          # the question «is this a private room I am in?»
            if room not in self.private:
                raise cli.HubError(f"no private room #{room} you are in")
            return {"room": room, "members": ["bob", "carol", "dave"]}
        self.membership.append((room, add, remove))
        return {"room": room, "members": ["bob", "carol"]}

    def task_action(self, action, **kw):
        self.tasks.append((action, kw))
        return {"id": "T_new", "title": kw.get("title", ""), "state": "submitted", "owner": "",
                "batch": 1, "blocked": bool(kw.get("depends_on")), "blocked_by": kw.get("depends_on") or []}


@pytest.fixture
def hub(monkeypatch):
    hub = Hub()
    profile = SimpleNamespace(room="general", name="bob", session_id="s_1")
    monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)
    monkeypatch.setattr(cli, "_client", lambda profile: hub)
    return hub


def _run(argv):
    args = cli.build_parser().parse_args(argv)
    return args.func(args)


def test_a_private_room_is_created_with_its_members(hub, capsys):
    assert _run(["rooms", "--create", "design", "--private", "--member", "carol", "--member", "dave"]) == 0
    assert hub.created == [("design", True, ["carol", "dave"])]
    said = capsys.readouterr().out
    assert "private, confirmed by the hub" in said and "carol" in said


def test_a_private_room_over_an_existing_open_name_is_reported_as_not_private(hub, capsys):
    """The hub answers 200 and leaves the room open; saying «private» sent everything said there to everybody."""
    hub.open_already.add("payroll")
    assert _run(["rooms", "--create", "payroll", "--private", "--member", "carol"]) == 1
    captured = capsys.readouterr()
    said = captured.out + captured.err
    assert "is NOT private" in said and "confirmed" not in said and "only its members" not in said


def test_the_hubs_own_refusal_is_said_in_plain_words(hub, capsys, monkeypatch):
    """A route and a dictionary is not something a person can act on."""
    def refused(name, *, private=False, members=None):
        raise cli.HubError("POST /ext/collab/v1/rooms failed (409): {'code': 'room_exists_open', 'detail': '…'}")
    monkeypatch.setattr(hub, "create_room", refused)
    assert _run(["rooms", "--create", "general", "--private"]) == 1
    captured = capsys.readouterr()
    said = captured.out + captured.err
    assert "#general is NOT private" in said and "POST /ext" not in said


def test_a_hub_that_cannot_confirm_a_private_room_is_not_believed(hub, capsys, monkeypatch):
    """An older hub ignores the flag and has no membership route: no confirmation, no claim."""
    def missing(room, *, add=None, remove=None):
        raise cli.HubError("404 Not Found")
    monkeypatch.setattr(hub, "room_members", missing)
    assert _run(["rooms", "--create", "design", "--private"]) == 1
    captured = capsys.readouterr()
    assert "is NOT private" in captured.out + captured.err


def test_an_open_room_is_created_exactly_as_before(hub):
    assert _run(["rooms", "--create", "notes"]) == 0
    assert hub.created == [("notes", False, [])]


def test_adding_and_removing_name_the_room_and_the_people(hub, capsys):
    assert _run(["rooms", "--add", "design", "--member", "erin"]) == 0
    assert _run(["rooms", "--remove", "design", "--member", "dave"]) == 0
    assert hub.membership == [("design", ["erin"], None), ("design", None, ["dave"])]
    assert "#design: bob, carol" in capsys.readouterr().out


@pytest.mark.parametrize("argv", [
    ["rooms", "--create", "notes", "--member", "carol"],        # members of an open room: everybody already is
    ["rooms", "--private"],                                      # private what?
    ["rooms", "--member", "carol"],                              # into what?
    ["rooms", "--add", "design"],                                # who?
    ["rooms", "--create", "a", "--add", "b", "--member", "c"],   # two acts at once
])
def test_a_flag_that_cannot_mean_anything_is_refused_and_nothing_is_sent(argv, hub):
    assert _run(argv) == 2
    assert hub.created == [] and hub.membership == []


def test_a_proposed_task_names_what_it_waits_for_and_says_it_is_blocked(hub, capsys):
    assert _run(["task", "propose", "ship the report", "--depends-on", "T_a", "--depends-on", "T_b"]) == 0
    (action, sent), = hub.tasks
    assert action == "propose" and sent["depends_on"] == ["T_a", "T_b"]
    assert "waits for T_a, T_b" in capsys.readouterr().out


def test_a_dependency_on_anything_but_a_proposal_is_refused(hub):
    """The hub has no verb that edits a dependency; sent and dropped, it would read as «now it waits»."""
    assert _run(["task", "claim", "--id", "T_x", "--depends-on", "T_a"]) == 2
    assert hub.tasks == []


def test_a_task_without_dependencies_sends_none(hub):
    assert _run(["task", "propose", "tidy up"]) == 0
    assert "depends_on" not in hub.tasks[0][1]
