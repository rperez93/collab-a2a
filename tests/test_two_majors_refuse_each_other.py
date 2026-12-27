"""A 3.x host and every released 2.x client, and a 3.x client and every released 2.x host: what each side says,
and that nothing was sent before it was said.

These were the tests of what ten released versions could DO at a newer hub. The owner's word on 3.0 is a clean
break, so they are the tests of the refusals. `docs/upgrading-to-3.md` has the sentences these hold.
"""

from __future__ import annotations

import json

import pytest

from collab import compatibility
from majors import RELEASED, Person, Recorder, port, trees, until  # noqa: F401
from older import Older

TOKEN = "a-token-that-stays-here-0123456789"

#: The sentence every release since 2.0.0 has for a newer host. It is theirs, and cannot be changed.
THEIRS = "this host requires a newer Collab protocol (3); upgrade your Collab installation before joining"
OURS = "this session is hosted with Collab 2.x and this machine runs Collab 3.x, which do not work together"


@pytest.fixture(scope="module")
def three_hosts(trees, tmp_path_factory):  # noqa: F811
    """One 3.x hub for all of them: a guest that is refused leaves nothing behind, which is held at the end."""
    alice, tree = Person(tmp_path_factory.mktemp("three") / "alice"), trees.three()
    link = alice.hosts(tree, port(), "--name", "alice")
    try:
        yield alice, tree, link
        who = json.loads(alice.ok(tree, "who", "--json"))
        people = who if isinstance(who, list) else who.get("participants", who)
        assert [p["name"] for p in people] == ["alice"], "somebody of 2.x got in"
    finally:
        alice.over(tree)


def _kept(person_home, src, url, session, **more):
    """A membership saved by the collab in `src`, as a guest of `url`. By its own code."""
    old = Older(src, person_home)
    try:
        old(f"SessionProfile(session_id={session!r}, url={url!r}, name='bob', host_name='alice', token={TOKEN!r}, "
            "participant_id='p_0123456789ab', home=str(Path('state').resolve())).save()")
        for command, code in more.items():
            yield command, old.command(*code)
        old(f"L = Listener(SessionProfile.load({session!r}))")
        old("until(lambda: L.daemon.state in ('reconnecting', 'live', 'unauthorized'), 15)")
        yield "listener", (old("L.daemon.state"), old("L.states"), old("L.error"))
        old("time.sleep(1.5)")
        yield "status", old(f"json.loads((Path('state/sessions/{session}/status.json')).read_text())")
        old("L.stop()")
    finally:
        old.close()


def _sent_nothing(recorder, *secrets):
    heard = recorder.heard
    assert b"GET /ext/collab/v1/compatibility" in heard, "it asked the host first"
    assert b"POST" not in heard and b"uthorization" not in heard
    assert not [s for s in secrets if s.encode() in heard]


@pytest.mark.parametrize("tag", RELEASED)
def test_a_released_2x_guest_is_told_by_its_own_words_to_upgrade_and_sends_nothing(trees, three_hosts, tmp_path, tag):  # noqa: F811
    """The number on the wire has to be the integer 3 for it. With 2 there and a package called 3.0.0 each of them said
    that «2.x is required on both sides», which is false."""
    _, _, link = three_hosts
    invite, recorder = link.split("#")[1].split("&")[0], Recorder(link)
    try:
        bob, tree = Person(tmp_path / "bob"), trees.of(tag)
        done = bob.run(tree, "join", link.replace(link.split("#")[0].rstrip("/"), recorder.url), "--name", "bob", "--no-daemon")
        assert done.returncode == 1 and THEIRS in done.stderr, done.stdout + done.stderr
        _sent_nothing(recorder, invite)
    finally:
        recorder.close()


@pytest.mark.parametrize("tag", RELEASED)
def test_a_2x_member_with_a_saved_token_keeps_it_from_a_host_that_has_moved_on(trees, three_hosts, tmp_path, tag):  # noqa: F811
    recorder = Recorder(three_hosts[2])
    try:
        session = three_hosts[0].status(three_hosts[1])["session_id"]
        said = dict(_kept(tmp_path / "bob", trees.of(tag) / "src", recorder.url, session, send=("send", "for the old host")))
        assert said["send"].returncode != 0 and THEIRS in said["send"].stdout + said["send"].stderr
        assert "live" not in said["listener"][1], said["listener"]
        _sent_nothing(recorder, TOKEN, "for the old host")
    finally:
        recorder.close()


@pytest.mark.parametrize("tag", RELEASED)
def test_a_3x_guest_of_a_released_host_says_its_own_sentence_with_the_way_back(trees, tmp_path, tag):  # noqa: F811
    """What a released host says to a newer guest is wrong – «upgrade your Collab installation» – and nobody is shown it."""
    alice, tree, three = Person(tmp_path / "alice"), trees.of(tag), trees.three()
    link = alice.hosts(tree, port(), "--name", "alice")
    invite, recorder = link.split("#")[1].split("&")[0], Recorder(link)
    try:
        bob = Person(tmp_path / "bob")
        done = bob.run(three, "join", link.replace(link.split("#")[0].rstrip("/"), recorder.url), "--name", "bob", "--no-daemon")
        said = done.stdout + done.stderr
        assert done.returncode == 1 and OURS in said, said
        assert "collab-a2a<3" in said or "git checkout v2.5.1" in said, "the command for this install"
        assert compatibility.UPGRADING in said and "your Collab installation" not in said
        _sent_nothing(recorder, invite)

        session = alice.status(tree)["session_id"]
        kept = dict(_kept(tmp_path / "carol", three / "src", recorder.url, session, send=("send", "for the old host")))
        assert kept["send"].returncode != 0 and OURS in kept["send"].stdout + kept["send"].stderr
        assert "live" not in kept["listener"][1]
        assert kept["status"]["away"]["how"] == "older_host", "said at once: this is no drop that mends itself"
        _sent_nothing(recorder, invite, TOKEN, "for the old host")
    finally:
        recorder.close()
        alice.over(tree)


def test_what_a_released_host_says_to_a_newer_guest_is_wrong_and_ours_is_given_as_the_hosts_words(trees, tmp_path):  # noqa: F811
    """The reason for asking first, on both of its paths. Were the host changed between the question and the request, a
    426 would come after all: then our sentence, and the host's as the host's."""
    import httpx
    alice, tree = Person(tmp_path / "alice"), trees.of("v2.5.0")
    link = alice.hosts(tree, port(), "--name", "alice")
    base, invite = link.split("#")[0].rstrip("/") + "/ext/collab/v1", link.split("#")[1].split("&")[0]
    token = json.loads(next((alice.home / "state").rglob("profile.json")).read_text())["token"]
    try:
        join = httpx.post(f"{base}/join", json={"protocol_major": 3, "version": "3.0.0", "invite": invite, "name": "bob"})
        assert join.status_code == 426 and "upgrade your Collab installation" in join.text
        read = httpx.get(f"{base}/roster", headers={"Authorization": f"Bearer {token}", "Collab-Protocol-Major": "3", "Collab-Version": "3.0.0"})
        assert read.status_code == 426 and "does not advertise a supported stable Collab version" in read.text
    finally:
        alice.over(tree)
    said = compatibility.refused_by_version(join.json()["detail"])
    assert said.index("the host and every guest need the same protocol") < said.index("the host said: «")


def test_the_hosts_own_person_is_told_that_their_hub_is_the_old_one(trees, tmp_path):  # noqa: F811
    """An update changes files and not processes. They were told that «its host upgrades»: they are the host, and have."""
    alice, old, three = Person(tmp_path / "alice"), trees.of("v2.5.0"), trees.three()
    at = port()
    alice.hosts(old, at, "--name", "alice")
    try:
        done = alice.run(three, "send", "hello")
        assert done.returncode == 1 and "the hub of this session runs on this machine" in done.stderr
        session = alice.status(old)["session_id"]
        assert f"`collab kill`, then `collab resume {session}`" in done.stderr
        # …and that is the way: run as it is written. ON THE PORT IT HAD, or no guest finds it: `host --resume`,
        # which the sentence named at first, takes a free one.
        alice.ok(three, "kill")
        alice.ok(three, "resume", session)
        record = json.loads(next((alice.home / "state").rglob("hub.json")).read_text())
        assert record["port"] == at
        alice.ok(three, "send", "hello")
    finally:
        alice.over(three)


def test_a_machine_that_had_2x_is_told_once_and_which_kept_session_is_still_there(trees, tmp_path):  # noqa: F811
    alice, bob, old, three = Person(tmp_path / "alice"), Person(tmp_path / "bob"), trees.of("v2.5.0"), trees.three()
    link = alice.hosts(old, port(), "--name", "alice")
    try:
        bob.ok(old, "join", link, "--name", "bob", "--no-daemon")
        session = bob.status(old)["session_id"]
        first = bob.run(three, "status", "--json", COLLAB_FIRST_RUN="1")
        json.loads(first.stdout)                                          # a program reads this one
        assert "3.x does not work with 2.x" in first.stderr and compatibility.UPGRADING in first.stderr
        assert f"{session}, hosted by alice, still answers as 2.x" in first.stderr
        assert bob.run(three, "status", COLLAB_FIRST_RUN="1").stderr == "", "said once"
        own = alice.run(three, "status", COLLAB_FIRST_RUN="1").stderr
        assert f"{session} is yours, and its hub still runs as 2.x: `collab kill`, then `collab resume {session}`" in own

        nobody = Person(tmp_path / "new")
        assert "had an older one" not in nobody.run(three, "discover", COLLAB_FIRST_RUN="1").stderr, "nothing was here"
        unseen = Person(tmp_path / "unseen")
        unseen.ok(old, "config", "timezone", "UTC")
        assert unseen.run(three, "config", "timezone", COLLAB_FIRST_RUN="1").stderr == "", "not by a command that may be a program's"
        assert "had an older one" in unseen.run(three, "discover", COLLAB_FIRST_RUN="1").stderr, "so it was not used up"
    finally:
        alice.over(three, old)


def test_the_way_back_is_never_a_release_that_goes_forward_by_itself():
    """2.5.0 and older take the newest release at the next `collab join`, which is the command that joins the 2.x session."""
    from collab import update
    assert update._parse(update.LAST_BEFORE) >= (2, 5, 1)
