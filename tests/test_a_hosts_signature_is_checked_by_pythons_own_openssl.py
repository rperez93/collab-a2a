"""The check of a host's signature, asked of the OpenSSL that Python holds (`collab.ed25519_check`), and not one bit weaker for it.

It is the root of trust of a handoff: who passes it has every member's token next. So each test here is of a way in which a check made by hand,
through ctypes, could come to say «yes»: a library that answers otherwise than `cryptography` did, a function whose result is read as the wrong
type, two threads in each other's objects, a verifier that says yes to everything, a call that fails and is not noticed.
"""
from __future__ import annotations

import argparse
import ast
import asyncio
import ctypes
import fcntl
import importlib.util
import inspect
import json
import logging
import os
import pty
import select
import struct
import subprocess
import sys
import termios
import textwrap
import threading
import time
from collections import Counter
from pathlib import Path

import pytest

from collab import cli, ed25519_check as check, routes, succession
from collab.client import daemon_files
from test_a_planned_handoff_loses_nothing import no_real_prompt, world  # noqa: F401 – fixtures

spec = importlib.util.spec_from_file_location("ed25519_paths", Path(__file__).parents[1] / "benchmarks" / "ed25519_paths.py")
paths = importlib.util.module_from_spec(spec)
spec.loader.exec_module(paths)

SRC = str(Path(check.__file__).resolve().parents[1])
KEY, MESSAGE, SIGNATURE = check.KNOWN
TURNED = SIGNATURE[:40] + bytes([SIGNATURE[40] ^ 1]) + SIGNATURE[41:]


def _openssl():
    try:
        return check._find()
    except LookupError as exc:
        pytest.skip(str(exc))


@pytest.fixture
def fresh(monkeypatch):
    """As a process that has asked nothing yet and has no `cryptography`; this one has it, from other tests."""
    monkeypatch.setattr(check, "_chosen", None)
    monkeypatch.setattr(check, "_tried", None)
    monkeypatch.setattr(check, "_last", {})
    monkeypatch.setattr(check, "_LIBRARY", "nobody.has.this")


def _alone(code: str, **env: str) -> str:
    done = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], capture_output=True, text=True, timeout=120,
                          env={"PATH": "/usr/bin:/bin", "PYTHONPATH": SRC, "LANG": "C.UTF-8", **env})
    assert done.returncode == 0, done.stderr
    return done.stdout


# --- the same answer -----------------------------------------------------------------------------

def test_it_answers_as_cryptography_does_whatever_it_is_handed():
    """RFC 8032's vectors, good signatures, broken ones, keys of small order, S out of its range, wrong lengths. 1,490 of the 9,590 inputs that
    `benchmarks/ed25519_paths.py differ` has: none with two answers in either."""
    count, apart = paths.differ(150, _openssl())
    assert not apart, apart[:3]
    assert count["RFC 8032"] == [3, 3, 3] and count["good"] == [150, 150, 150]
    assert [count[what][1:] for what in ("a bit of the signature", "a bit of the key", "another message", "S and the order", "noise",
                                         "a key's length", "a signature's length")] == [[0, 0]] * 7
    # NOT ZERO, AND THE SAME: OpenSSL takes some of these, as it did.
    assert count["small order"][1] == count["small order"][2] > 0


# --- through ctypes ------------------------------------------------------------------------------

def test_every_function_is_declared_with_what_it_takes_and_gives():
    """ctypes takes an undeclared result for a C int. Of a key's address that is the lower half: a crash at best."""
    called = {node.attr for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(check._OpenSSL.verify))))
              if isinstance(node, ast.Attribute) and node.attr.startswith(("EVP_", "ERR_"))}
    assert called == set(check._calls())
    openssl = _openssl()
    for name, (gives, takes) in check._calls().items():
        function = getattr(openssl, name)
        assert function.restype is gives and tuple(function.argtypes) == takes, name
    # BY NAME, and not only against their own table: as a C bool a -1 is True, and True == 1 is a yes.
    assert openssl.EVP_DigestVerify.restype is ctypes.c_int and openssl.EVP_DigestVerifyInit.restype is ctypes.c_int
    pointers = {name for name, (gives, _) in check._calls().items() if gives is ctypes.c_void_p}
    assert pointers == {"EVP_PKEY_new_raw_public_key", "EVP_MD_CTX_new"}


class Recorded:
    """The real functions, each call written down with the thread it was made on. `wrong`: a function's name and what it answers instead, WITH ITS WORK
    DONE all the same where it only works: not done, the next call fails for that, and hides that nobody looked at this one's answer."""

    def __init__(self, openssl, **wrong) -> None:
        self.calls: list[tuple[int, str, tuple, object]] = []
        self.wrong = wrong
        for name in check._calls():
            setattr(self, name, self._written(name, getattr(openssl, name)))

    def _written(self, name, function):
        def call(*args):
            gave = function(*args) if name not in self.wrong or name.startswith("EVP_DigestVerify") else None
            gave = self.wrong.get(name, gave)
            if isinstance(gave, Exception):
                raise gave
            self.calls.append((threading.get_native_id(), name, args, gave))
            return gave
        return call

    verify = check._OpenSSL.verify

    def made(self) -> Counter:
        return Counter((name, gave) for _, name, _, gave in self.calls if name in ("EVP_PKEY_new_raw_public_key", "EVP_MD_CTX_new") and gave)

    def freed(self) -> Counter:
        of = {"EVP_PKEY_free": "EVP_PKEY_new_raw_public_key", "EVP_MD_CTX_free": "EVP_MD_CTX_new"}
        return Counter((of[name], args[0]) for _, name, args, _ in self.calls if name in of and args[0])


@pytest.mark.parametrize("name, answer", [
    ("EVP_PKEY_new_raw_public_key", None), ("EVP_MD_CTX_new", None), ("EVP_DigestVerifyInit", 0), ("EVP_DigestVerifyInit", -1), ("EVP_DigestVerifyInit", 2),
    ("EVP_DigestVerify", True), ("EVP_DigestVerifyInit", True),
    ("EVP_DigestVerify", 0), ("EVP_DigestVerify", -1), ("EVP_DigestVerify", 2), ("EVP_DigestVerify", OSError("no answer")),
    ("EVP_DigestVerifyInit", OSError("no answer")), ("EVP_MD_CTX_new", OSError("no answer"))])
def test_a_call_that_fails_is_never_a_yes_and_leaves_nothing_behind(fresh, monkeypatch, name, answer):
    """WITH A GOOD SIGNATURE, so that nothing but the failure can be the reason. A negative number is true in C and in Python."""
    asked = Recorded(_openssl(), **{name: answer})
    monkeypatch.setattr(check, "_chosen", (asked, ""))
    assert check.verified(KEY, SIGNATURE, MESSAGE) is False
    assert asked.made() == asked.freed()
    names = [n for _, n, _, _ in asked.calls]
    assert names[0] == "ERR_set_mark" and names[-1] == "ERR_pop_to_mark"


def test_a_wrong_length_never_reaches_the_library():
    """It is told the lengths, and reads that much from wherever the bytes lie."""
    asked = Recorded(_openssl())
    for key, signature in ((KEY[:31], SIGNATURE), (KEY + b"x", SIGNATURE), (KEY, SIGNATURE[:63]), (KEY, SIGNATURE + b"x"), (b"", b"")):
        assert asked.verify(key, signature, MESSAGE) is False
    assert not asked.calls and asked.verify(KEY, SIGNATURE, MESSAGE) is True and asked.calls


def test_a_refusal_leaves_no_error_for_the_next_who_looks_and_takes_none_of_anothers():
    """The library keeps one list for each thread, and `ssl` reads it too: a refused signature would have come out of the next read of a connection."""
    openssl, library = _openssl(), ctypes.CDLL(sys.modules["_hashlib"].__file__)
    peek, wipe = library.ERR_peek_last_error, library.ERR_clear_error
    peek.restype, peek.argtypes, wipe.restype, wipe.argtypes = ctypes.c_ulong, (), None, ()
    bad_key = b"\x02" + bytes(31)                            # no point of the curve: refused with a reason
    wipe()
    for key, signature in ((KEY, TURNED), (bad_key, SIGNATURE), (KEY, SIGNATURE)):
        openssl.verify(key, signature, MESSAGE)
        assert peek() == 0
    # THE CONTROL, and somebody else's: an algorithm that is not there leaves an error, and it is still there after ours.
    make = library.EVP_PKEY_new_raw_public_key
    make.restype, make.argtypes = check._calls()["EVP_PKEY_new_raw_public_key"]
    assert make(1, None, KEY, 32) is None
    theirs = peek()
    assert theirs
    assert openssl.verify(KEY, TURNED, MESSAGE) is False and peek() == theirs
    wipe()


def test_many_threads_at_once_get_each_their_own_answer():
    """Eight threads, good and bad by turns, and Python told to change threads after a microsecond. The library is let go of during each call, so
    others run in between. SHOWN OF EACH CHECK: all its calls came from one thread, the place marked and the place gone back to among them, and what it freed
    is what it made, once."""
    asked, answers, wrong = Recorded(_openssl()), [], []
    cases = [(k, s, m, paths.by_cryptography(k, s, m)) for _, k, s, m in list(paths.inputs(12))[-83:]]
    assert {c[3] for c in cases} == {True, False}
    ready = threading.Barrier(8)

    def work(at: int) -> None:
        mine = cases[at:] + cases[:at]
        ready.wait()
        for key, signature, message, right in mine * 12:
            got = asked.verify(key, signature, message)
            answers.append(got)
            if got is not right:
                wrong.append((key, signature))
    before = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=work, args=(n * 9,)) for n in range(8)]
        for one in threads:
            one.start()
        for one in threads:
            one.join(60)
    finally:
        sys.setswitchinterval(before)
    assert not wrong and len(answers) == 8 * 12 * len(cases)
    assert asked.made() == asked.freed()
    by_thread: dict[int, list] = {}
    for thread, *call in asked.calls:
        by_thread.setdefault(thread, []).append(call)
    assert len(by_thread) == 8, "the threads did not run at once"
    changed = sum(a[0] != b[0] for a, b in zip(asked.calls, asked.calls[1:]))
    assert changed > 100, "nothing ran in between, and nothing was shown"
    for calls in by_thread.values():
        mine, open_ = set(), 0
        for name, args, gave in calls:
            if name == "ERR_set_mark":
                assert not open_ and not mine
                open_ = 1
            elif name == "ERR_pop_to_mark":
                assert open_ and not mine, "something it made is still there"
                open_ = 0
            elif name in ("EVP_PKEY_new_raw_public_key", "EVP_MD_CTX_new"):
                assert open_
                mine |= {gave} - {None}
            else:
                assert open_ and {a for a in (args[0], args[-1] if name == "EVP_DigestVerifyInit" else None) if a} <= mine, "another's object"
                if name.endswith("_free"):
                    mine -= {args[0]}


@pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="what a process holds is read from /proc")
def test_a_hundred_thousand_checks_keep_nothing():
    """A listener makes some 14,000 a day. One key left behind at each would be 20 MiB and more here. A million kept 0.01 MiB (`benchmarks/ed25519_paths.py keep`)."""
    _openssl()
    before, after, seconds = json.loads(_alone(f"""
        import importlib.util, json
        spec = importlib.util.spec_from_file_location("p", {str(paths.__file__)!r}); p = importlib.util.module_from_spec(spec); spec.loader.exec_module(p)
        from collab import ed25519_check
        print(json.dumps(p.keep(100_000, ed25519_check._find())))"""))
    print(f"\n{(after - before) / 1024:.0f} KiB more after 100,000 checks, {seconds:.1f} s")
    assert after - before < 512 * 1024


# --- which path ----------------------------------------------------------------------------------

def test_a_process_that_asks_loads_no_library_and_asks_the_verifier_first():
    _openssl()
    said = json.loads(_alone("""
        import json, sys
        from collab import ed25519_check as c, succession
        order, find, sound, verify = [], c._find, c._sound, c._OpenSSL.verify
        c._sound = lambda asked: (order.append("known"), sound(asked), order.append("sound"))[1]
        c._OpenSSL.verify = lambda self, *a: (order.append("verify"), verify(self, *a))[1]
        k, m, s = c.KNOWN
        first, again = c.verified(k, s, m), c.verified(k, s[:63] + bytes([s[63] ^ 1]), m)
        print(json.dumps([order, first, again, c.how(), [m for m in sys.modules if m.startswith("cryptography")]]))"""))
    assert said == [["known", "verify", "verify", "verify", "sound", "verify", "verify"], True, False, {"by": "openssl", "why": ""}, []]


class Says:
    def __init__(self, answer) -> None:
        self.answer, self.asked = answer, 0

    def verify(self, key, signature, message):
        self.asked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.mark.parametrize("answer", [True, False, 1, None, OSError("x")], ids=repr)
def test_a_verifier_that_is_wrong_about_a_known_signature_is_set_aside_for_good(fresh, monkeypatch, answer):
    """One that says yes to everything is the one to fear; one that says no would shut every listener out of its session."""
    found = []
    monkeypatch.setattr(check, "_find", lambda: found.append(Says(answer)) or found[-1])
    for _ in range(3):
        assert check.verified(KEY, SIGNATURE, MESSAGE) is True and check.verified(KEY, TURNED, MESSAGE) is False
    assert len(found) == 1 and found[0].asked <= 3, "it was asked again after it was set aside"
    assert check.how()["by"] == "cryptography" and check.how()["why"]
    line, = check.for_the_log(check.how())
    assert "about 7 MiB more" in line and check.INSTEAD in line and check.how()["why"] in line


def test_many_that_ask_first_at_once_choose_once(fresh, monkeypatch):
    found, start, right = [], threading.Barrier(16), []

    def find():
        found.append(1)
        time.sleep(0.05)
        return check._Cryptography()
    monkeypatch.setattr(check, "_find", find)

    def ask():
        start.wait()
        right.append(check.verified(KEY, SIGNATURE, MESSAGE))
    threads = [threading.Thread(target=ask) for _ in range(16)]
    for one in threads:
        one.start()
    for one in threads:
        one.join(20)
    assert right == [True] * 16 and len(found) == 1


@pytest.mark.parametrize("answer", [1, "yes", None, OSError("x")], ids=repr)
def test_only_true_is_a_yes_of_whoever_is_asked(fresh, monkeypatch, answer):
    monkeypatch.setattr(check, "_chosen", (Says(answer), ""))
    assert check.verified(KEY, SIGNATURE, MESSAGE) is False
    assert check.how().get("failed", "") == ("OSError" if isinstance(answer, OSError) else "")
    assert check.cannot() == ("the check failed (OSError)" if isinstance(answer, OSError) else "")


@pytest.mark.parametrize("how", ["built in", "no such function", "no ctypes"])
def test_a_python_whose_openssl_cannot_be_asked_goes_on_as_before_and_can_say_so(fresh, monkeypatch, caplog, capfd, how):
    """uv's own builds are the first: `_hashlib` is part of the program there and no function of its OpenSSL can be found (seen on 3.12 and 3.13).

    ON SUCH A BUILD TOO each case is the one it says: what is not there is not taken away, and the second is given a file, which nobody opens, or it would end
    at the first's reason. Both were red there on every head, 2.5.1 among them."""
    import _hashlib
    if how == "built in":
        monkeypatch.delattr(_hashlib, "__file__", raising=False)
    elif how == "no such function":
        monkeypatch.setattr(_hashlib, "__file__", getattr(_hashlib, "__file__", "a file of its own"), raising=False)
        monkeypatch.setattr(ctypes, "CDLL", lambda where: argparse.Namespace())
    else:
        monkeypatch.setitem(sys.modules, "ctypes", None)
    with caplog.at_level(logging.WARNING):
        assert [check.verified(KEY, s, MESSAGE) for s in (SIGNATURE, TURNED, SIGNATURE)] == [True, False, True]
    assert check.how()["by"] == "cryptography" and not caplog.records and capfd.readouterr() == ("", ""), "said by the module, and so by every command"
    line, = check.for_the_log(check.how())
    assert {"built in": "OpenSSL built in", "no such function": "EVP_PKEY_new_raw_public_key", "no ctypes": "ctypes"}[how] in line
    assert not check.cannot()


class Panic(BaseException):
    """As `cryptography`'s own part ends where it is broken: no `Exception`."""


@pytest.mark.parametrize("how", ["not there", "a panic", "no Ed25519 by the system's rule", "yes to everything"])
def test_where_neither_can_be_had_nobody_is_believed_and_the_refusal_says_why(fresh, monkeypatch, how):
    """THE LIBRARY IS TRIED ON THE KNOWN SIGNATURE AS WELL. Seen by a reader: with only FIPS allowed and no such provider, it refused a good signature like the
    rest, and it was said that «what is believed is the same». And one that believes everything is found out here too."""
    from collab.compatibility import CANNOT_CHECK, HostProof
    private, public = succession.new_signing_key()
    proof = HostProof("s_1", succession.Term(2, public), "t")
    answer = {"session_id": "s_1", "term": 2, **succession.answer({"nonce": proof.question.nonce}, session="s_1", term=2, key=(private, public))}
    monkeypatch.setattr(check, "_find", lambda: (_ for _ in ()).throw(LookupError("none here")))
    if how == "not there":
        monkeypatch.setitem(sys.modules, "cryptography.hazmat.primitives.asymmetric.ed25519", None)
    elif how == "a panic":
        monkeypatch.setattr(check._Cryptography, "__init__", lambda self: (_ for _ in ()).throw(Panic()))
    else:
        from cryptography.exceptions import UnsupportedAlgorithm

        class Key:
            def verify(self, signature, message):
                return None

            @classmethod
            def from_public_bytes(cls, raw):
                if how.startswith("no"):
                    raise UnsupportedAlgorithm("ed25519 is not supported by this version of OpenSSL.")
                return cls()
        monkeypatch.setattr(check._Cryptography, "__init__", lambda self: self.__dict__.update(key=Key, refused=ValueError))
    assert [check.verified(KEY, SIGNATURE, MESSAGE) for _ in range(3)] == [False] * 3
    assert check.how()["by"] == "nobody" and "none here" in check.cannot() and "cryptography" in check.cannot()
    assert len(check.for_the_log(check.how())) == 1
    # WHAT A COMMAND SAYS: that it is this machine, and not that the host should send a fresh link.
    proof.take(200, answer)
    assert proof.fault == "claimed" and proof.why == CANNOT_CHECK.format(why=check.cannot()) and "no token was sent" in proof.why


def test_what_ends_the_program_is_not_taken_for_an_answer(fresh, monkeypatch):
    monkeypatch.setattr(check, "_find", lambda: (_ for _ in ()).throw(LookupError("none here")))
    monkeypatch.setattr(check._Cryptography, "__init__", lambda self: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        check.verified(KEY, SIGNATURE, MESSAGE)


def test_a_library_that_is_away_for_a_moment_is_tried_again(fresh, monkeypatch):
    """As its files are while collab is updated under a listener that runs."""
    monkeypatch.setattr(check, "_find", lambda: (_ for _ in ()).throw(LookupError("none here")))
    with monkeypatch.context() as away:
        away.setitem(sys.modules, "cryptography.hazmat.primitives.asymmetric.ed25519", None)
        assert check.verified(KEY, SIGNATURE, MESSAGE) is False
    assert check.verified(KEY, SIGNATURE, MESSAGE) is True and check.how()["by"] == "cryptography"


def test_a_process_that_has_the_library_goes_on_with_it(fresh, monkeypatch, caplog):
    """The hub, and a standby's listener: nothing is saved there, and nothing is changed for them. Nor is a word said."""
    import cryptography.hazmat.bindings._rust  # noqa: F401
    monkeypatch.setattr(check, "_LIBRARY", "cryptography.hazmat.bindings._rust")
    monkeypatch.setattr(check, "_find", lambda: pytest.fail("asked"))
    assert check.verified(KEY, SIGNATURE, MESSAGE) is True and check.verified(KEY, TURNED, MESSAGE) is False
    assert check.how() == {"by": "cryptography", "why": check.ALREADY} and not caplog.records and not check.for_the_log(check.how())


def test_a_no_is_not_asked_again_of_the_other(fresh, monkeypatch):
    _openssl()
    monkeypatch.setattr(check, "_library", lambda: pytest.fail("asked"))
    assert check.verified(KEY, TURNED, MESSAGE) is False


@pytest.mark.skipif(not hasattr(os, "fork"), reason="no fork here")
def test_a_forked_child_asks_the_verifier_for_itself():
    """Also where another thread held the lock at the fork: nobody in the child would ever have let it go."""
    _openssl()
    assert _alone("""
        import os, sys, warnings
        warnings.simplefilter("ignore")
        from collab import ed25519_check as c
        k, m, s = c.KNOWN
        assert c.verified(k, s, m)
        sound, asked = c._sound, []
        c._sound = lambda o: asked.append(1) or sound(o)
        c._choosing.acquire()
        if (child := os.fork()) == 0:
            ok = c.verified(k, s, m) and asked == [1]
            os._exit(0 if ok else 1)
        print(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]))""").split() == ["0"]


def test_what_is_refused_before_a_check_is_refused_as_before(monkeypatch):
    """The spelling of a key and of a signature, and a document that cannot be written down: none of it reaches a verifier."""
    private, public = succession.new_signing_key()
    good = succession.sign(private, "identity", {"a": 1})
    assert succession.signed_by(public, "identity", {"a": 1}, good) and not succession.signed_by(public, "grant", {"a": 1}, good)
    reached = []
    monkeypatch.setattr(check, "verified", lambda *a: reached.append(a) or True)
    for key, signature in ((public[:-1], good), (None, good), (public, good[:-1]), (public, None), (public, "ä" * 88), (public, "*" * 88)):
        assert succession.signed_by(key, "identity", {"a": 1}, signature) is False
    deep: dict = {}
    for _ in range(100_000):
        deep = {"a": deep}
    assert succession.signed_by(public, "identity", deep, good) is False and not reached
    while deep:                                              # taken apart by hand: freed at once it would go as deep
        deep = deep.pop("a")


# --- said to a person ----------------------------------------------------------------------------

@pytest.mark.parametrize("found, says, verdict", [
    ({}, "", None), ({"by": "openssl", "why": ""}, "", None),
    ({"by": "cryptography", "why": "this Python has its OpenSSL built in"},
     "7 MiB more for this listener: this Python has its OpenSSL built in; a Python that links OpenSSL as a shared library (most do) does without it", "ok"),
    ({"by": "cryptography", "why": check.ALREADY}, f"7 MiB more for this listener: {check.ALREADY}", "ok"),
    ({"by": "nobody", "why": "none here"}, "no host is believed", "warn")])
def test_a_person_can_find_out_why_a_listener_is_larger(monkeypatch, tmp_path, capsys, found, says, verdict):
    """`collab status` and `collab check --verbose`. NOT A WARNING where it is only larger: there is nothing to put right, and `check` runs in a loop."""
    from collab.config import SessionProfile
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    profile = SessionProfile(session_id="s_1", url="http://127.0.0.1:9", name="cal", host_name="alice", token="t", home=str(tmp_path / "home"))
    profile.save()
    daemon_files.DaemonPaths(profile.dir).status.write_text(json.dumps({"state": "live", "heartbeat": time.time(), "host_check": found}))
    monkeypatch.setattr(cli, "is_running", lambda p: os.getpid())
    row = next((r for r in cli._checks(profile) if r["check"] == "host check"), None)
    assert (row is None) is (verdict is None) and (row is None or (row["verdict"] == verdict and says in row["detail"]))
    assert row is None or bool(row["fix"]) is (verdict == "warn"), "a healthy listener is told to reinstall"
    assert cli.cmd_status(argparse.Namespace(json=False)) == 0
    out = capsys.readouterr().out
    assert says in out and ("host check" in out) is bool(says)
    assert (check.INSTEAD in out) is (check.INSTEAD in says), "another Python changes nothing for a listener that has the library for another reason"
    assert cli.cmd_status(argparse.Namespace(json=True)) == 0
    assert json.loads(capsys.readouterr().out).get("host_check", {}).get("by") == found.get("by")


def test_a_listener_writes_each_line_down_once(monkeypatch, caplog):
    from collab.client.daemon import Daemon
    one, said = Daemon.__new__(Daemon), {"by": "cryptography", "why": "none here"}
    monkeypatch.setattr(check, "how", lambda: dict(said))
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            assert one._host_check() == said
        said["failed"] = "OSError"
        one._host_check(), one._host_check()
    assert [r.getMessage()[:30] for r in caplog.records] == ["who hosts this session is chec", "a signature could not be check"]


#: A Python as uv builds it, for the one process. On one that is built so there is nothing to take away: with `del` the program ended before collab had begun.
NO_OPENSSL = "import _hashlib; vars(_hashlib).pop('__file__', None); "


@pytest.fixture
def followed(world, tmp_path):  # noqa: F811
    """cal, who has followed a planned handoff, and the environment of a person's own shell."""
    world.standby()
    world.member_knows_the_way()
    assert world.run("alice", "handoff", "bob") == 0
    cal, own = world.cal, tmp_path / "own"
    own.mkdir()
    cal.url = asyncio.run(routes.select(cal))
    cal.save()
    return cal, own, {"PATH": "/usr/bin:/bin", "HOME": str(own), "LANG": "C.UTF-8", "TERM": "xterm-256color", "PYTHONPATH": SRC, "COLLAB_HOME": cal.home,
                      "COLLAB_CONFIG": str(own / "config.json"), "COLLAB_STATE_DIR": str(own / "state"), "COLLAB_PEERS_DIR": str(own / "peers"),
                      "COLLAB_NO_TUNNEL": "1", "COLLAB_NO_WORKER": "1"}


#: What the process checked by, written down as it ends: a run that asked nothing would show nothing.
TELLS = ("import atexit, json; from collab import ed25519_check as c; "
         "atexit.register(lambda: open('how', 'w').write(json.dumps(c.how()))); ")


def test_no_command_prints_what_its_check_is_made_with(followed):
    """In 2.5.0 none did; the first form of this did, 300 characters on the terminal of every command after a handoff."""
    cal, own, env = followed
    for argv in (["who"], ["who", "--json"], ["send", "hello"], ["task", "list"]):
        done = subprocess.run([sys.executable, "-c", f"{NO_OPENSSL}{TELLS}import sys; sys.argv = ['collab'] + {argv!r}; from collab.cli import main; sys.exit(main())"],
                              env=env, cwd=own, capture_output=True, text=True, timeout=60)
        assert (done.returncode, done.stderr) == (0, ""), argv
        assert "cryptography" not in done.stdout and json.loads((own / "how").read_text())["by"] == "cryptography", argv


def test_the_dashboard_is_not_written_across(followed):
    cal, own, env = followed
    code = (f"{NO_OPENSSL}import json, sys, threading, time; from collab import ed25519_check as c\n"
            "def tell():\n    while not c.how(): time.sleep(0.1)\n    time.sleep(1); open('how', 'w').write(json.dumps(c.how()))\n"
            "threading.Thread(target=tell, daemon=True).start()\n"
            "from collab.config import SessionProfile; from collab.client import tui; sys.exit(tui.run(SessionProfile.current(), view='dashboard'))")
    main, side = pty.openpty()
    fcntl.ioctl(side, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    viewer = subprocess.Popen([sys.executable, "-c", code], env=env, cwd=own, stdin=side, stdout=side, stderr=side, start_new_session=True)
    os.close(side)
    shown, until = b"", time.monotonic() + 60
    try:
        while time.monotonic() < until and not (own / "how").exists():
            if select.select([main], [], [], 0.5)[0]:
                shown += os.read(main, 65536)
    finally:
        viewer.kill()
        viewer.wait()
        os.close(main)
    assert json.loads((own / "how").read_text())["by"] == "cryptography", "it checked nothing"
    assert len(shown) > 1000 and b"cryptography" not in shown and b"signature" not in shown
