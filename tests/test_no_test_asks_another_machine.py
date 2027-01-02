"""The guard of `crash_floor/no_other_machine.py`, by itself. 192.0.2.1 is nobody's (RFC 5737), and is not asked here either."""
import asyncio
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
ELSEWHERE = ("192.0.2.1", 7700)
ASK = f"import socket; socket.create_connection({ELSEWHERE!r}, timeout=1)"


@pytest.fixture
def noted(tmp_path, monkeypatch):
    """Into a file of its own, or this file's tests would fail for what they do on purpose."""
    file = tmp_path / "asked"
    monkeypatch.setenv("TESTS_OTHER_MACHINES_ASKED", str(file))
    return lambda: file.read_text().splitlines() if file.exists() else []


def test_a_connection_to_another_machine_is_refused_and_noted_with_the_test_that_asked(noted):
    with pytest.raises(OSError, match="no test asks another machine"):
        socket.create_connection(ELSEWHERE, timeout=1)
    with socket.socket() as one, pytest.raises(OSError):
        one.connect_ex(ELSEWHERE)
    with pytest.raises(OSError):
        asyncio.run(asyncio.open_connection(*ELSEWHERE))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as one, pytest.raises(OSError):
        one.sendto(b"x", ELSEWHERE)
    assert len(noted()) == 4 and all(line.startswith("192.0.2.1:7700 by tests/test_no_test_asks_another_machine.py::test_a_connection_to") for line in noted())


def test_so_is_one_by_a_python_that_a_test_starts_whatever_environment_it_is_given(noted):
    for env in (None, {"PATH": "/usr/bin:/bin", "PYTHONPATH": "/of/its/own", "TESTS_OTHER_MACHINES_ASKED": os.environ["TESTS_OTHER_MACHINES_ASKED"]}):
        done = subprocess.run([sys.executable, "-c", ASK], env=env, capture_output=True, text=True, timeout=30)
        assert done.returncode == 1 and "no test asks another machine" in done.stderr
    assert len(noted()) == 2 and "create_connection" in noted()[0]


def test_this_machine_itself_is_not_another(noted):
    """Loopback, each address that it has, and a datagram socket that is only «connected», by which a hub finds out its own."""
    with socket.create_server(("127.0.0.1", 0)) as door:
        socket.create_connection(("127.0.0.1", door.getsockname()[1]), timeout=2).close()
        socket.create_connection(("localhost", door.getsockname()[1]), timeout=2).close()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as one:
        try:
            one.connect(ELSEWHERE)
            mine = one.getsockname()[0]
        except OSError:                         # no way out at all: then it has loopback alone
            mine = "127.0.0.1"
    with socket.create_server((mine, 0)) as door:
        socket.create_connection((mine, door.getsockname()[1]), timeout=2).close()
    assert noted() == []


def _addresses_of_a_link():
    """[(address, number of its interface)] of `fe80::…` that this machine has; Linux alone says them in a file."""
    try:
        rows = [line.split() for line in Path("/proc/net/if_inet6").read_text().splitlines()]
    except OSError:
        return []
    return [(socket.inet_ntop(socket.AF_INET6, bytes.fromhex(row[0])), int(row[1], 16)) for row in rows if row[0].startswith("fe80")]


@pytest.mark.skipif(not _addresses_of_a_link(), reason="this machine has no address of a link alone")
def test_nor_is_an_address_of_the_link_that_it_has(noted):
    address, interface = _addresses_of_a_link()[0]
    with socket.socket(socket.AF_INET6) as door, socket.socket(socket.AF_INET6) as one:
        door.bind((address, 0, 0, interface))
        door.listen(1)
        one.settimeout(2)
        one.connect(door.getsockname())
    assert noted() == []


def _a_run_of(tmp_path, text):
    """`text` as a file of tests in a run of its own, under the suite's `conftest.py`, with notes of its own."""
    (tmp_path / "test_one.py").write_text("import contextlib, os, socket, subprocess, sys\nimport pytest\n"
                                          f"ASK = {ASK!r}\n"
                                          f"def ask():\n    with contextlib.suppress(OSError):\n        socket.create_connection({ELSEWHERE!r}, timeout=1)\n" + text)
    env = {k: v for k, v in os.environ.items() if k not in ("TESTS_HOME", "PYTEST_CURRENT_TEST")}
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "conftest", "-p", "no:cacheprovider", "--rootdir", str(tmp_path), "-c", os.devnull, str(tmp_path)],
                          env={**env, "PYTHONPATH": os.pathsep.join([str(HERE), *filter(None, [env.get("PYTHONPATH")])]), "COLLAB_TEST_LOCK": "off",
                               "TESTS_OTHER_MACHINES_ASKED": str(tmp_path / "asked")}, cwd=tmp_path, capture_output=True, text=True, timeout=120)
    return done.returncode, done.stdout + done.stderr


def test_a_test_that_asks_fails_though_it_swallowed_the_refusal(tmp_path):
    code, said = _a_run_of(tmp_path, """
def test_it():
    ask()
def test_the_next():
    pass
@pytest.mark.parametrize("path", ["/of/its/own", os.environ["PYTHONPATH"]], ids=["one of its own", "this one's, by hand"])
def test_by_a_program_with_an_environment_of_its_own(path):
    subprocess.run([sys.executable, "-c", ASK], env={"PATH": "/usr/bin:/bin", "PYTHONPATH": path})
def test_by_a_program_with_none_given_and_this_ones_changed(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "/of/its/own")
    subprocess.run([sys.executable, "-c", ASK])
""")
    assert code == 1 and "5 passed" in said and "4 errors in" in said, said
    assert "asked another machine than this one, and was refused: 192.0.2.1:7700 by " in said and "outside a test's own time" not in said


@pytest.mark.parametrize("when, by", [("@pytest.fixture(scope='module', autouse=True)\ndef first():\n    ask()\n", "test_one.py::test_it"),
                                      ("ask()\n", "no test, as test_one.py was read,"),
                                      ("subprocess.run([sys.executable, '-c', ASK])\n", "no test, as test_one.py was read,")],
                         ids=["a fixture of the module", "as it is read", "a program that is started as it is read"])
def test_a_run_fails_for_what_no_test_asked_and_says_where(tmp_path, when, by):
    """In a line that GitHub's summary of a shard picks up, by the pattern that stands there: else it shows a red shard with «N passed» and no reason."""
    code, said = _a_run_of(tmp_path, when + "def test_it():\n    pass\n")
    assert code == 1 and "1 passed" in said, said
    [picked] = re.findall(r"grep -aE '(\^[^']+)'", (HERE.parent / ".github" / "workflows" / "tests.yml").read_text())
    shown = [line[:300] for line in said.splitlines() if re.match(picked, line)]
    assert len(shown) == 1 and f"192.0.2.1:7700 by {by} in " in shown[0], said


def test_and_one_in_which_nobody_asked_does_not(tmp_path):
    code, said = _a_run_of(tmp_path, "def test_it():\n    pass\n")
    assert code == 0 and "1 passed" in said and "ANOTHER MACHINE" not in said


def test_no_command_looks_for_a_newer_collab(noted):
    """Neither here, nor as a program, nor as one with an environment of its own: `update.check` is what each `collab host` and `collab join` begins with."""
    from collab import update
    assert update.check(force=True).error == "disabled"
    tree = str(Path(update.__file__).parents[1])
    for env in (None, {"PATH": "/usr/bin:/bin", "HOME": os.environ["HOME"], "PYTHONPATH": tree}):
        done = subprocess.run([sys.executable, "-c", "from collab import update; print(update.check(force=True).error)"], env=env, capture_output=True, text=True, timeout=30)
        assert done.stdout.strip() == "disabled", done.stderr
    assert noted() == []
