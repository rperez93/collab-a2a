"""HEALTH says where the session stands: who hosts it and at which term, whether another machine keeps a copy, and how old that is (H6.2).

Only `collab standby status` said so. The faults: a copy that is late or lacks files drawn as fine; an age by this machine's clock of a time
that the hub's wrote; an answer of long ago read as now; «none» as a fault where nobody could keep one; and the address that members would
go to, on a panel."""
from __future__ import annotations

import re
import time

import pytest

from collab.client import dashboard as D
from collab.client import panels as P
from collab.client.panels import Context, health
from test_a_standby_is_kept_from_the_command_line import no_real_prompt, world  # noqa: F401 – fixtures
from test_the_dashboard_answers_the_five_questions import HERE, THERE, FakeModel, _isolated  # noqa: F401 – fixture
from test_the_dashboard_shows_private_intake import hub  # noqa: F401 – fixture
from test_the_dashboard_shows_private_intake import _viewer as hub_viewer

NOW = 1_800_000_000.0
PEOPLE = [{"id": "p_me", "name": "ann", "machine_id": HERE, "connected": True}, {"id": "p_f", "name": "friday", "machine_id": THERE, "connected": True}]


def said(standing, *, heard=NOW - 20, people=PEOPLE, now=NOW):
    ctx = Context(snapshot={"participants": people, "host": "ann", "paused": None}, events=[], me_id="p_me", me_name="ann", now=now,
                  daemon_state="live", local_machine=HERE, standing=standing, standing_at=heard)
    lines = {text.split(":")[0]: (text, tone) for text, tone in health.said(ctx)}
    return lines["host"], lines.get("standby")


def copy(**more):
    return {"asked": True, "standby": {"participant": "p_f", "state": "ready", "copied_at": NOW - 200, "behind": 0, **more}}


@pytest.mark.parametrize("standing, words, tone", [
    (copy(), "standby: friday · its copy is 3 min old, nothing has happened since", "text"),
    (copy(state="behind", behind=12), "standby: friday · its copy is 3 min old, 12 events since", "text"),
    (copy(state="behind", behind=1), "standby: friday · its copy is 3 min old, 1 event since", "text"),
    (copy(state="behind", behind=12, copied_at=NOW - 7200), "standby: friday · its copy is 2 h old, 12 events since", "warn"),
    (copy(copied_at=NOW - 7200), "standby: friday · its copy is 2 h old, nothing has happened since", "text"),
    (copy(state="incomplete"), "standby: friday · its copy is 3 min old, shared files are missing from it", "warn"),
    (copy(state="empty", copied_at=None, behind=None), "standby: friday · no copy has arrived there yet", "warn"),
    (copy(state="excluded"), "standby: friday is sent nothing: this session's policy keeps private rooms on the host", "warn"),
    (copy(state="removed"), "standby: friday has left the session, and nobody else keeps a copy", "warn"),
    (copy(state="other_version"), "standby: friday cannot take over: its collab is of another version than the host's", "warn"),
    (copy(state="resting”; all is well"), "standby: friday · the hub calls it “resting'; all is well”, which this build does not know", "warn"),
    (copy(state=None), "standby: friday · the hub does not say whether it can take over", "warn"),
    (copy(state=["ready"]), "standby: friday · the hub does not say whether it can take over", "warn"),
    (copy(participant="p_me"), "standby: ann (this machine) · its copy is 3 min old, nothing has happened since", "text"),
    (copy(participant="p_gone"), "standby: somebody who left · its copy is 3 min old, nothing has happened since", "text"),
    ({"asked": True}, "standby: none · only the host holds this session", "dim")])
def test_who_keeps_a_copy_and_what_it_lacks(standing, words, tone):
    assert said(standing)[1] == (words, tone)
    assert (words in [t for t, _ in health.warnings(Context(
        snapshot={"participants": PEOPLE}, events=[], me_id="p_me", me_name="ann", now=NOW, local_machine=HERE, standing=standing,
        standing_at=NOW, daemon_state="live"))]) is (tone == "warn"), "what is wrong is hidden by no size"


def test_nothing_is_said_where_nobody_said_it_or_nobody_could_keep_one():
    assert said({})[1] is None
    assert said({"asked": True}, people=PEOPLE[:1])[1] is None, "a session on one machine was told of a fault that is none"
    assert said(copy(), people=PEOPLE[:1])[1] is not None, "a copy there is, is said"


def test_the_age_is_by_the_clock_that_wrote_it():
    """This machine's is an hour ahead of the host's: a copy of three minutes ago was an hour old."""
    assert "3 min old" in said({**copy(copied_at=NOW - 3600 - 200), "ahead": 3600})[1][0]
    assert "0 s old" in said({**copy(copied_at=NOW + 50)})[1][0], "nor is one from the future"


def test_an_answer_of_long_ago_is_said_with_its_age():
    text, tone = said(copy(), heard=NOW - 3600)[1]
    assert text.endswith("nothing has happened since · as of 1 h ago") and tone == "text", "by itself nothing that a person can act on"


@pytest.mark.parametrize("term, words", [(None, "host: ann (you) · daemon live"), (1, "host: ann (you) · daemon live"), (4, "host: ann (you) · term 4 · daemon live")])
def test_the_term_is_said_once_the_session_has_moved(term, words):
    assert said({"asked": True, "term": term})[0][0] == words


def _heard(viewer):
    D.poll_standing(viewer)
    until = time.monotonic() + 10
    while viewer.dash.standing_busy and time.monotonic() < until:
        time.sleep(0.01)
    return " | ".join(t for t, _ in P.render("health", D.context(viewer), 400, 30))


def test_a_real_hub_tells_every_member_and_no_panel_the_address(hub, live_server, tmp_path, monkeypatch):  # noqa: F811
    """By the route that `collab standby status` asks; what it keeps from a member it keeps from this one."""
    enrolment, person = live_server["app"].state.replica_enrolment, hub["people"]["hal"]
    seq = live_server["store"].max_seq()
    enrolment._doc["standby"] = {"participant": person["id"], "public": "x", "signing": "y", "at": time.time() - 900, "machine": "m"}
    enrolment._doc["held"] = {"seq": seq, "missing": 0, "at": time.time() - 305}
    enrolment._doc["route"] = {"url": "https://zq-secret.example", "until": time.time() + 900, "at": time.time()}
    viewer = hub_viewer(hub, "dave")
    viewer.model.profile.home = str(tmp_path)
    from collab.client import host_term
    from collab.succession import Term
    monkeypatch.setattr(host_term, "known", lambda directory: Term(3) if str(directory).startswith(str(tmp_path)) else Term(0))
    text = _heard(viewer)
    assert "host: alice · term 3 · daemon" in text, "the term that was proved to this machine"
    assert "standby: hal · its copy is 5 min old, nothing has happened since" in text, text
    assert "zq-secret" not in repr(viewer.dash.standing) + text
    # AN EQUAL ANSWER KEEPS ITS OBJECT, or each minute lays a frame out that says the same.
    before = viewer.dash.standing
    viewer.dash.standing_at = float("-inf")
    _heard(viewer)
    assert viewer.dash.standing is before


def test_a_hub_is_asked_once_a_minute_and_one_without_the_route_never_again(hub, monkeypatch):  # noqa: F811
    from collab.client import light_http
    asked = []

    def answer(profile, path, **_):
        asked.append(path)
        raise light_http.LightError("no such route", status=404) if len(asked) == 2 else light_http.LightError("no answer")
    monkeypatch.setattr(light_http, "get_json", answer)
    viewer = hub_viewer(hub, "ann")
    viewer.dash.standing, viewer.dash.standing_heard = copy(), NOW
    for _ in range(3):
        _heard(viewer)
    assert asked == ["/ext/collab/v1/replica"] and viewer.dash.standing == copy(), "what was last heard stays, with its age"
    for _ in range(3):
        viewer.dash.standing_at = min(viewer.dash.standing_at, time.monotonic() - D.STANDING_EVERY)
        if viewer.dash.standing:
            _heard(viewer)
    assert len(asked) == 2 and viewer.dash.standing == {}


def _answers(monkeypatch, *said):
    from collab.client import light_http
    left, real = list(said), light_http.get_json             # the dashboard's other questions have their own answers
    monkeypatch.setattr(light_http, "get_json", lambda profile, path, **k: left.pop(0) if path.endswith("/replica") else real(profile, path, **k))


def test_the_hubs_clock_is_compared_as_it_answers(hub, monkeypatch):  # noqa: F811
    """No test noticed when it was not: the age was handed to the panel, and was wrong by the whole difference (review, S6). A second or
    two more or less of an answer's way is no news, and lays no frame out again."""
    here, one = time.time(), {"participant": "p_f", "state": "ready", "behind": 0}
    viewer = hub_viewer(hub, "ann")
    _answers(monkeypatch, *({"served_at": time.time() - ahead, "standby": {**one, "copied_at": here - 3600 - 300}} for ahead in (3600, 3602, 3500)))
    text = _heard(viewer)
    assert viewer.dash.standing["ahead"] == 3600 and "its copy is 5 min old" in text, text
    before = viewer.dash.standing
    viewer.dash.standing_at = float("-inf")
    _heard(viewer)
    assert viewer.dash.standing is before
    viewer.dash.standing_at = float("-inf")
    _heard(viewer)
    assert viewer.dash.standing["ahead"] == 3500


def test_news_of_the_standby_is_drawn_and_an_answer_nobody_can_read_is_not(hub, monkeypatch):  # noqa: F811
    viewer = hub_viewer(hub, "ann")
    now = time.time()
    _answers(monkeypatch, *({"served_at": time.time(), "standby": {"participant": "p_f", "state": state, "behind": 0, "copied_at": now}}
                            for state in ("ready", "other_version")), ["no", "answer"])

    def drawn():
        D.frame(viewer, 200, 60, now=now)
        _heard(viewer)
        return " ".join(text for _, _, text, _ in D.frame(viewer, 200, 60, now=now))
    assert "its copy is" in drawn()
    viewer.dash.standing_at = float("-inf")
    assert "cannot take over" in drawn(), "heard, and the frame stood as it was"
    viewer.dash.standing_at = float("-inf")
    assert "cannot take over" in drawn(), "an answer of another shape emptied the line"


def test_a_real_standby_is_followed_from_its_enrolment_to_its_leaving(world, tmp_path, capsys):  # noqa: F811
    """Offered, approved and copied by the commands themselves, and read by a third member's dashboard: no answer here is made up."""
    from collab.client import tui as T
    from collab.client.hub_client import HubClient
    from collab.protocol import KIND_CHAT, Envelope
    cal = world.profile("cal")
    cal.host_name = "alice"
    viewer = T.Tui(FakeModel(tmp_path / "me"), view="dashboard")
    viewer.dash.local_machine = "m_00000000000000cc"

    def line():
        with HubClient(cal.url, cal.token) as hub:
            viewer.model.snapshot = hub.bounded_snapshot()
        viewer.model.profile, was = cal, viewer.model.profile
        viewer.dash.standing_at = float("-inf")
        D.poll_standing(viewer)
        until = time.monotonic() + 15
        while viewer.dash.standing_busy:
            assert time.monotonic() < until
            time.sleep(0.01)
        viewer.model.profile = was
        return next(((text, tone) for text, tone in health.said(D.context(viewer)) if text.startswith("standby")), None)
    world.enrol_key()
    assert line() == ("standby: none · only the host holds this session", "dim")
    assert world.run("bob", "offer") == 0 and world.run("alice", "approve", "bob") == 0
    assert line() == ("standby: bob · no copy has arrived there yet", "warn")
    assert world.run("bob", "sync") == 0
    text, tone = line()
    assert re.fullmatch(r"standby: bob · its copy is \d+ s old, (nothing has happened|\d+ events?) since", text) and tone == "text", text
    world.store.add_room("later", "alice", creator_id=world.ids["alice"])
    with HubClient(cal.url, cal.token) as hub:
        hub.send(Envelope(kind=KIND_CHAT, sender="cal", sender_id=world.ids["cal"], room="general", text="one more"))
    text, tone = line()
    assert re.search(r"[1-9]\d* events? since$", text) and tone == "text", text
    assert world.run("bob", "remove") == 0
    assert line() == ("standby: none · only the host holds this session", "dim")
    capsys.readouterr()
