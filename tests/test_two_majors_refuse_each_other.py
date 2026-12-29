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
#: 2.5.1 is the first that names both sides and its own command. What it ends with is the way to the page.
THEIRS_FROM_251 = "this host runs Collab 3.x and this machine 2.x, which do not work together; ask for a session hosted with 2.x, or upgrade this machine"
OURS = "says that this session is hosted with Collab 2.x; this machine runs Collab 3.x, and the two do not work together"


def _names_a_way_back(said):
    return "collab-a2a<3" in said or "git checkout v" in said or "go back to" in said or "goes back to" in said


def _theirs(tag):
    return THEIRS_FROM_251 if tag == "v2.5.1" else THEIRS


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
        assert done.returncode == 1 and _theirs(tag) in done.stderr, done.stdout + done.stderr
        _sent_nothing(recorder, invite)
    finally:
        recorder.close()


@pytest.mark.parametrize("tag", RELEASED)
def test_a_2x_member_with_a_saved_token_keeps_it_from_a_host_that_has_moved_on(trees, three_hosts, tmp_path, tag):  # noqa: F811
    recorder = Recorder(three_hosts[2])
    try:
        session = three_hosts[0].status(three_hosts[1])["session_id"]
        said = dict(_kept(tmp_path / "bob", trees.of(tag) / "src", recorder.url, session, send=("send", "for the old host")))
        assert said["send"].returncode != 0 and _theirs(tag) in said["send"].stdout + said["send"].stderr
        assert "live" not in said["listener"][1], said["listener"]
        _sent_nothing(recorder, TOKEN, "for the old host")
    finally:
        recorder.close()


@pytest.mark.parametrize("tag", RELEASED)
def test_a_3x_guest_of_a_released_host_says_its_own_sentence_and_names_no_way_back(trees, tmp_path, tag):  # noqa: F811
    """What a released host says to a newer guest is wrong – «upgrade your Collab installation» – and nobody is shown it. HELD UNTIL NOW: «with the way back». The version is the word of
    whoever answers, and the command it brought put an older collab on the machine."""
    alice, tree, three = Person(tmp_path / "alice"), trees.of(tag), trees.three()
    link = alice.hosts(tree, port(), "--name", "alice")
    invite, recorder = link.split("#")[1].split("&")[0], Recorder(link)
    try:
        bob = Person(tmp_path / "bob")
        done = bob.run(three, "join", link.replace(link.split("#")[0].rstrip("/"), recorder.url), "--name", "bob", "--no-daemon")
        said = done.stdout + done.stderr
        assert done.returncode == 1 and OURS in said, said
        assert not _names_a_way_back(said) and "Do not put an older collab on this machine on that word" in said
        assert compatibility.UPGRADING in said and "your Collab installation" not in said
        _sent_nothing(recorder, invite)

        session = alice.status(tree)["session_id"]
        kept = dict(_kept(tmp_path / "carol", three / "src", recorder.url, session, send=("send", "for the old host")))
        assert kept["send"].returncode != 0 and OURS in kept["send"].stdout + kept["send"].stderr
        assert "live" not in kept["listener"][1]
        assert kept["status"]["away"]["how"] == "says_older", "said at once: this is no drop that mends itself"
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
        # …and that is the way: run as it is written. ON THE PORT IT HAD, or no guest finds it.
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
        assert f"{session}, hosted by alice, still answers as 2.x, by its own word: ask alice, by another way than that address" in first.stderr
        assert "go back with" not in first.stderr and "To go back to the 2.x that was here: " in first.stderr, "of this installation, whatever a host answers"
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


def test_a_member_whose_host_stayed_on_2x_is_told_by_start_by_check_and_by_the_status_line(trees, tmp_path):  # noqa: F811
    """`collab check`, which an agent runs on a loop, said «it retries on its own; if this persists the hub may be gone» of a
    host that is there and will never fit; and the status line sent that host to start its 2.x hub again."""
    alice, bob, old, three = Person(tmp_path / "alice"), Person(tmp_path / "bob"), trees.of("v2.5.0"), trees.three()
    link = alice.hosts(old, port(), "--name", "alice")

    def check(who):
        done = who.run(three, "check", "--json")
        return done.returncode, next(c for c in json.loads(done.stdout)["checks"] if c["check"] == "listener")
    try:
        bob.ok(old, "join", link, "--name", "bob")
        until(lambda: bob.status(old)["state"] == "live")
        # THE UPDATE CAME, and what runs is still the old one: on both machines it looked well, and every command was refused.
        code, said = check(bob)
        assert code == 1 and "still runs as 2.5.0" in said["detail"] and "daemon stop" in said["fix"] and "to go back" in said["fix"]
        code, said = check(alice)
        assert code == 1 and "still runs as 2.5.0" in said["detail"] and "`collab kill`, then `collab resume " in said["fix"]

        bob.ok(three, "daemon", "stop")
        started = bob.ok(three, "daemon", "start")
        until(lambda: (bob.status(three).get("away") or {}).get("how") == "older_host")
        assert bob.status(three)["url"].startswith("https://"), "at the entrance whose certificate it holds, so that this is the host's own word, and the way back is named"
        assert "older collab, which does not work with this one" in started, "said by the command that started it"
        code, said = check(bob)
        assert code == 1 and "runs Collab 2.x and this machine 3." in said["detail"] and "waiting mends nothing" in said["detail"]
        assert "retries on its own" not in said["fix"] and "ask the host to upgrade" in said["fix"]
        assert "collab-a2a<3" in said["fix"] or "git checkout v2.5.1" in said["fix"]
        from collab.client.statusbar import hub_note
        status = json.loads(next((bob.home / "state").rglob("status.json")).read_text())
        import collab
        if status["version"] == collab.__version__:
            assert hub_note(status) == "the host runs collab 2.x — it has to update"
            assert hub_note({**status, "away": {**status["away"], "how": "says_older"}}) == "the host says it runs collab 2.x — ask its person"
            assert hub_note({**status, "is_host": True}) == "your hub is still 2.x — collab kill, then collab resume ID"
            assert "newer" in hub_note({**status, "away": {**status["away"], "how": "newer_host"}})
    finally:
        bob.over(three)
        alice.over(old)


class _Host:
    """Answers `/compatibility` as `said`, or keeps silent; every other request with a 426 of its own words."""

    def __init__(self, said=None):
        import http.server
        import threading
        asked = self.asked = []
        self.open = threading.Event()

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self, code, what):
                body = json.dumps(what).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                asked.append((self.path, self.headers.get("Authorization")))
                if said is None:
                    return outer.open.wait(30)
                self.answer(200, said) if self.path.endswith("/compatibility") else self.do_POST()

            def do_POST(self):  # noqa: N802
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.answer(426, {"detail": "upgrade your Collab installation before joining"})

            def log_message(self, *_a):
                pass
        outer = self
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.open.set()
        self.server.shutdown()
        self.server.server_close()


def test_a_426_that_comes_after_the_question_is_said_in_our_words_by_the_client_itself():
    """The sentence was held and the way to it was not: taken out of the client, no test failed."""
    from collab.client.hub_client import HubClient, HubError
    host = _Host({"protocol_major": 3, "version": "3.0.0"})
    try:
        with HubClient(host.url) as client, pytest.raises(HubError) as refused:
            client.join("an-invite", "bob", {})
        said = str(refused.value)
        assert "the host and every guest need the same protocol" in said and compatibility.UPGRADING in said
        assert "the host said: «upgrade your Collab installation before joining»" in said
    finally:
        host.close()


@pytest.fixture()
def seven_kept(tmp_path, monkeypatch):
    """A machine that had 2.x, with seven kept sessions at a host that takes the question and never answers."""
    from collab import first_run
    from collab.config import SessionProfile
    host, home = _Host(), tmp_path / "state"
    monkeypatch.setenv("COLLAB_HOME", str(home))
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "c" / "config.json"))
    monkeypatch.delenv("COLLAB_FIRST_RUN", raising=False)
    monkeypatch.setattr(first_run, "_had_another_before", lambda where: True)
    for n in range(7):
        SessionProfile(session_id=f"s_{n:08x}", url=host.url, name="bob", host_name="alice", token=TOKEN, participant_id="p_1", home=str(home)).save()
    yield first_run, host, tmp_path / "c" / "first-run.json"
    host.close()


def test_the_notice_asks_five_hosts_at_most_for_two_seconds_and_says_whom_it_did_not_hear(seven_kept):
    """It stands in front of the command somebody typed. With 60 seconds and 500 sessions no test failed. And with nobody up to
    answer it gave no way back at all, to a person whom 2.5.0 had carried here unasked."""
    import io
    import time
    first_run, host, _mark = seven_kept
    out, began = io.StringIO(), time.monotonic()
    assert first_run.notice("status", out=out) is True
    assert time.monotonic() - began < 4.0, "two seconds for all of them, and what a busy machine adds"
    assert 0 < len(host.asked) <= 5 and all(token is None for _path, token in host.asked)
    assert "7 kept sessions of another host's could not be asked now" in out.getvalue()
    assert "To go back to the 2.x that was here: " in out.getvalue()
    assert "collab-a2a<3" in out.getvalue() or "git checkout v2.5.1" in out.getvalue()


def test_the_switch_that_the_page_names_ends_the_notice(seven_kept, monkeypatch):
    import io
    first_run, host, mark = seven_kept
    monkeypatch.setenv("COLLAB_FIRST_RUN", "0")
    out = io.StringIO()
    assert first_run.notice("status", out=out) is False
    assert out.getvalue() == "" and host.asked == [] and not mark.exists(), "and it is not used up"


@pytest.mark.parametrize("kind, begins", [("pip", None), ("pipx", ["pipx", "install", "--force"]), ("uv", ["uv", "tool", "install", "--force"])])
def test_the_way_back_of_a_package_is_bounded_as_a_shell_reads_it(monkeypatch, tmp_path, kind, begins):
    """A PERSON TYPES THIS TO GET HOME. Without «<3» it installs 3.x again, and without the quotes a shell reads from a file
    named «3». The tests ran in a checkout, which goes to a tag, and never saw this one."""
    import subprocess
    import sys
    from collab import update
    monkeypatch.setattr(update, "installed_as", lambda: update.Install(kind, None, ["x"]))
    read = subprocess.run(["sh", "-c", 'set -- ' + update.back_to(2).removeprefix("cd / && ") + '; printf "%s\\n" "$@"'],
                          cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert update.back_to(2).startswith("cd / && ") is (kind == "pip"), "`python -m` looks in a repository's folder first"
    assert read.returncode == 0 and read.stdout.splitlines() == [*(begins or [sys.executable, "-m", "pip", "install"]), "collab-a2a<3"]


def test_the_way_back_is_never_a_release_that_goes_forward_by_itself():
    """2.5.0 and older take the newest release at the next `collab join`, which is the command that joins the 2.x session."""
    from collab import update
    assert update._parse(update.LAST_BEFORE) >= (2, 5, 1)
