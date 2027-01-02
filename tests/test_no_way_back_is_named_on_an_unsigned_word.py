"""The command that puts an OLDER collab on this machine is printed on no word that nobody signed.

A join by a plain link at a 2.x host ended in «this machine goes back to Collab 2.x for it: git checkout v2.5.1 && ./install.sh». Which version a host runs is told by
whoever answers there, to anybody: somebody in between who said «2.x» had a member put a version with known faults on its machine, by collab's own advice. It is named where
the answer came over the pinned entrance of the host, whose certificate the member holds, and nowhere else. Every place that prints one is here."""
from __future__ import annotations

import asyncio
import json
import re
import subprocess
from pathlib import Path

import pytest

from collab import compatibility, first_run, routes
from collab.client import away, light_http
from collab.client import hub_client as H
from collab.config import SessionProfile
from test_a_host_that_changed_is_sent_nothing_by_the_products_own_clients import Door
from test_nothing_goes_in_the_clear_once_the_pinned_entrance_is_known import _holds, certificates, entrance  # noqa: F401  (fixtures)
from test_a_token_never_reaches_another_sessions_hub import MINE, TOKEN

NOT_ON_THAT_WORD = "Do not put an older collab on this machine on that word"


def _command(said):
    return "collab-a2a<3" in said or "git checkout v" in said


class Older(Door):
    """Somebody who says that it speaks protocol 2."""

    def answer(self, conn, data):
        if not data.split(b" ")[1].endswith(b"/compatibility"):
            return super().answer(conn, data)
        body = json.dumps({"protocol_major": compatibility.PROTOCOL_MAJOR - 1, "version": ".".join("250")}).encode()
        conn.sendall(b"HTTP/1.1 200 X\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body) + body)


@pytest.fixture(params=["pinned", "plain"])
def member(request, tmp_path, entrance, certificates):  # noqa: F811
    """(a member's profile, does its address vouch for the host)."""
    host = Older("host")
    where = entrance(host.url, certificates[0][0]) if request.param == "pinned" else host.url
    profile = SessionProfile(session_id=MINE, url=where, name="bob", host_name="ann", token=TOKEN, participant_id="p_1", home=str(tmp_path / "home"))
    if request.param == "pinned":
        _holds(profile, certificates[0][1], original=where, secure=where)
    profile.save(make_current=False)
    yield profile, request.param == "pinned"
    host.close()


def _a_command(profile):
    with H.HubClient(profile.url, profile.token, session=MINE, state_dir=profile.dir, **routes.options(profile)) as hub, pytest.raises(H.HubError) as end:
        hub.participants()
    return str(end.value)


def _the_status_line(profile):
    with pytest.raises(light_http.LightError) as end:
        light_http.check(profile)
    return str(end.value)


@pytest.mark.parametrize("way", [_a_command, _the_status_line])
def test_a_refusal_names_it_over_the_pinned_entrance_alone(member, way):
    profile, vouched = member
    said = way(profile)
    assert _command(said) is vouched and (NOT_ON_THAT_WORD in said) is not vouched
    assert "Collab 2.x" in said and "Collab 3.x" in said and compatibility.UPGRADING in said


def test_the_listener_and_all_that_reads_its_status(member, monkeypatch):
    """`collab status`, `collab check` and `collab daemon start` print what these two make of it."""
    from collab.client import daemon as d
    profile, vouched = member
    monkeypatch.setattr(d, "BACKOFF_START", 0.05)
    listener = d.Daemon(profile)

    async def select(who):
        return who.url
    monkeypatch.setattr(routes, "select", select)

    async def go():
        task = asyncio.create_task(listener._connect_forever())
        for _ in range(200):
            if listener._away_how:
                break
            await asyncio.sleep(0.02)
        listener._stop.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    how = listener._away_how
    assert how == ("older_host" if vouched else "says_older") and how in away.OTHER_MAJOR
    printed = [away.which_runs_what(how), away.way_on(how), *away.lines({"how": how, "since": 1.0, "ever": False, "last_seq": 0}, 2.0)]
    assert _command(" ".join(printed)) is vouched and (NOT_ON_THAT_WORD in " ".join(printed)) is not vouched
    assert "waiting mends nothing" in printed[0]


@pytest.mark.parametrize("answers", ["an older one", "nobody"])
def test_the_notice_after_an_update_speaks_of_this_installation_and_not_of_what_a_host_says(monkeypatch, answers):
    """It gave the command as the answer to «hosted by ann, still answers as 2.x». The way back to what was here stands for itself, the same whatever anybody answers."""
    monkeypatch.setattr(first_run, "_older_hosts", lambda home=None: ([(MINE, "ann")], 0) if answers == "an older one" else ([], 1))
    lines = first_run.lines("3.0.0")
    of_ann = [line for line in lines if "hosted by ann" in line]
    assert not any(_command(line) for line in of_ann) and (bool(of_ann) is (answers == "an older one"))
    assert [line for line in lines if _command(line)] == [f"  To go back to the 2.x that was here: {first_run_command()}"]


def first_run_command():
    from collab.update import back_to
    return back_to(2)


def test_a_public_certificate_vouches_for_a_name_and_not_for_the_host(tmp_path):
    """The name of a tunnel passes to whoever takes it next."""
    profile = SessionProfile(session_id=MINE, url="https://hub.example", name="bob", host_name="ann", token=TOKEN, home=str(tmp_path / "home"))
    assert routes.vouched(profile) is False
    with H.HubClient(profile.url) as hub:
        assert hub.vouched is False


def test_no_other_place_prints_one():
    """Whoever adds a place that names a way back has to say here why it rests on nobody's word."""
    source = Path(compatibility.__file__).parent
    found = subprocess.run(["grep", "-rnE", r"\b(back_to|way_back)\(", str(source), "--include=*.py"], capture_output=True, text=True).stdout.splitlines()
    places = sorted({Path(line.split(":")[0]).relative_to(source).as_posix() for line in found if not re.search(r":\s*def ", line)})
    assert places == [
        "cli.py",                   # `collab check`: this machine's own listener still runs as 2.x, by its own status file
        "client/away.py",           # `older_host` alone, which is the pinned entrance's word
        "compatibility.py",         # `_refusal`, where it is vouched for
        "first_run.py",             # what was on this machine before the update
        "update.py",                # what `collab update` is about to replace
    ]
