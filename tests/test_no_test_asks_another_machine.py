"""The guard of `crash_floor/no_other_machine.py`, by itself. 192.0.2.1 is nobody's (RFC 5737), and is not asked here either."""
import asyncio
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
ELSEWHERE = ("192.0.2.1", 7700)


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
    code = f"import socket; socket.create_connection({ELSEWHERE!r}, timeout=1)"
    for env in (None, {"PATH": "/usr/bin:/bin", "PYTHONPATH": "/of/its/own", "TESTS_OTHER_MACHINES_ASKED": os.environ["TESTS_OTHER_MACHINES_ASKED"]}):
        done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30)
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


def test_a_test_that_asks_fails_though_it_swallowed_the_refusal(tmp_path):
    (tmp_path / "test_one.py").write_text(f"""import contextlib, socket, subprocess, sys
def test_it():
    with contextlib.suppress(OSError):
        socket.create_connection({ELSEWHERE!r}, timeout=1)
def test_the_next():
    pass
def test_by_a_program_with_an_environment_of_its_own():
    subprocess.run([sys.executable, "-c", "import socket; socket.create_connection({ELSEWHERE!r}, timeout=1)"], env={{"PATH": "/usr/bin:/bin", "PYTHONPATH": "/of/its/own"}})
""")
    env = {k: v for k, v in os.environ.items() if k not in ("TESTS_OTHER_MACHINES_ASKED", "TESTS_HOME", "PYTEST_CURRENT_TEST")}
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "conftest", "-p", "no:cacheprovider", "--rootdir", str(tmp_path), "-c", os.devnull, str(tmp_path)],
                          env={**env, "PYTHONPATH": os.pathsep.join([str(HERE), *filter(None, [env.get("PYTHONPATH")])]), "COLLAB_TEST_LOCK": "off"},
                          cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert "3 passed" in done.stdout and "2 errors in" in done.stdout and "asked another machine than this one, and was refused: 192.0.2.1:7700 by " in done.stdout, done.stdout + done.stderr
