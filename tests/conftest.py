from __future__ import annotations

import curses
import os
import threading
import time

import pytest

from collab import config, themes
from collab.client import tui
from collab.config import SessionProfile
from collab.server.app import create_app
from collab.server.auth import new_secret
from collab.server.store import Store


# NO TEST HUB REUSES THE MACHINE'S OWN NGROK TUNNEL. A hub a test spawns probes ngrok's
# local API and reuses a tunnel already pointed at its port; on a machine with
# a real agent, one left on a now-free port made a refused tunnel read as up.
# Set at import, so every process a test starts inherits it; the tests of the
# probe itself choose their ports explicitly.
os.environ["COLLAB_NGROK_API_PORTS"] = ""

# One full run per machine at a time; the hooks live in suite_lock.
from suite_lock import pytest_collection_finish, pytest_unconfigure  # noqa: E402,F401


# A THREAD A TEST STARTED MUST BE GONE WHEN IT ENDS. Collab's own threads
# (a log writer, a pump, a proxy) left behind by one test kept running into the
# next ones: they held files and memory a later test measured, and woke on
# state that test owned. Checked after every fixture has been torn down, by
# thread object, not name, so a thread of the same name from earlier is not
# mistaken for this test's.
# NOT SEEN: threads that are not collab's own by name or target, such as a
# `ThreadPoolExecutor-*` worker or an `asyncio_*` loop thread.
LEFT_THREAD_DEADLINE = 2.0   # one deadline for the whole test, not one per thread


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "leaves_collab_thread(reason): this test leaves a collab "
        "thread running on purpose; the leftover-thread check skips it")


def _collab_threads_since(before):
    """The collab threads alive now that were not alive before."""
    left = []
    for thread in threading.enumerate():
        if thread in before or not thread.is_alive():
            continue
        target = getattr(thread, "_target", None)
        module = getattr(target, "__module__", "") or ""
        if thread.name.startswith("collab") or module.startswith("collab"):
            left.append(thread)
    return left


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_setup(item):
    item.stash[_THREADS_BEFORE] = set(threading.enumerate())
    return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item, nextitem):
    result = yield
    before = item.stash.get(_THREADS_BEFORE, None)
    marker = item.get_closest_marker("leaves_collab_thread")
    if marker is not None:
        reason = marker.args[0] if marker.args else marker.kwargs.get("reason", "")
        if not (isinstance(reason, str) and reason.strip()):
            pytest.fail("leaves_collab_thread needs a reason", pytrace=False)
        return result
    if before is None:
        return result
    left = _collab_threads_since(before)
    if left:
        # THE PROCESS-WIDE WRITERS start on the first line anybody logs, so
        # whichever test logs first would own them. Closed here; the next
        # line starts them again.
        from collab import diagnostics, logcap
        logcap.WRITER.close()
        diagnostics.close()
        deadline = time.monotonic() + LEFT_THREAD_DEADLINE
        for thread in left:
            thread.join(max(0.0, deadline - time.monotonic()))
        left = _collab_threads_since(before)
    if left:
        names = ", ".join(sorted(thread.name for thread in left))
        pytest.fail(f"collab thread(s) still running after the test: {names}",
                    pytrace=False)
    return result


_THREADS_BEFORE = pytest.StashKey[set]()


@pytest.fixture(autouse=True)
def _never_the_machines_own_config(tmp_path, monkeypatch):
    """Every test gets a global config of its own. None of them gets the user's.

    Several files here already take one, each having discovered the same thing
    separately: `load_config` falls back to `~/.config/collab/config.json`, so
    a test that reads a setting reads whatever the person running the suite
    happens to have — and `test_check.py` was one release away from failing on
    a developer's machine and nowhere else. Written per file, that guard is
    something every new test has to remember, and the ones that forgot were
    found by grep rather than by a failure.

    FOUR PATHS AND NOT ONE. `peers_dir`, `update.cache_path` and the default
    `learnings.store_dir` all hang off `global_config_path().parent`, so moving
    the config moves the machine peer registry, the update-check stamp and the
    agent's own learnings store with it. Before this, a test that announced a
    peer wrote a record into the registry a live session reads. That is worse
    than reading: this suite runs on a machine with sessions open on it, and
    the learnings store is the one of the four whose contents somebody would
    actually miss.

    Composes rather than competes: a file that sets `COLLAB_CONFIG` itself, or
    patches `global_config_path` outright, runs after this and wins. What is
    left over is the case nobody thought about, and that case now lands in
    `tmp_path` instead of in somebody's home directory.
    """
    # Onboarding now auto-configures the detected coding host. A test process
    # must not inherit the real agent's identity or install hooks/probe its account.
    from collab.hosttool import MARKERS
    for marker, *_ in MARKERS:
        monkeypatch.delenv(marker, raising=False)
    monkeypatch.delenv("ANTIGRAVITY_APP_DATA_DIR", raising=False)
    # No automatic conversation worker in test sessions: real providers cost
    # real tokens. Tests of automatic setup remove it explicitly.
    monkeypatch.setenv("COLLAB_NO_WORKER", "1")
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "collab" / "config.json"))
    # This agent's own settings (R21), isolated per test like the machine file.
    monkeypatch.setenv("COLLAB_AGENT_CONFIG", str(tmp_path / "collab" / "agent-settings.json"))
    monkeypatch.setenv("COLLAB_HOME", "")
    monkeypatch.setenv("COLLAB_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("COLLAB_AGENT_ID", "test-agent")
    # The reader caches on the file's stamp, and the cache is module-level, so
    # a value read under one test's config would otherwise still be answered
    # under the next one's.
    config._CACHE.clear()
    config._AGENT_CACHE.clear()
    config._KIND_CACHE.clear()
    config.WRITE_MACHINE.update(on=False, key=None)
    config.WRITE_KIND.update(on=False, key=None, kind=None)
    yield
    config._CACHE.clear()
    config._AGENT_CACHE.clear()


@pytest.fixture(autouse=True)
def _no_terminal(monkeypatch):
    """Colour pairs need a real screen; the text does not.

    Here and autouse, rather than in each module that draws: an autouse
    fixture does not cross module boundaries, so a new test file importing
    another's `_draw` helper without its own copy of this stub got a
    `curses.error` from `color_pair` that `_draw` swallowed — and every
    assertion then passed over a window nothing had been drawn on. Five
    times. Every draw harness should still open with a canary that says
    something was drawn.
    """
    monkeypatch.setattr(curses, "color_pair", lambda n: 0)
    monkeypatch.setattr(curses, "ACS_HLINE", ord("-"), raising=False)


@pytest.fixture(autouse=True)
def _forget_own_name():
    """The viewer remembers its own name for two seconds; a test must not.

    `tui.my_names` reads `resolve_name` through a module-level cache with a
    short TTL, so a file that patches `resolve_name` to «alice» can still be
    answered with whatever the previous file resolved — and the assertion
    that alice's old name is still hers failed only when `test_status_bar.py`
    happened to run first. Here and autouse, for the reason the stub above
    is: the cache is process-wide, so its reset has to be too, or the next
    file to patch `resolve_name` inherits the same order dependency.
    """
    tui._OWN_NAME.clear()
    yield
    tui._OWN_NAME.clear()


@pytest.fixture(autouse=True)
def _restore_logging():
    """Logging is process-wide, so a test that runs a process's `main`
    in-process must not leave its wiring behind.

    `setup_logging` attaches a `diagnostics.Handler` to the `collab` logger and
    moves the root handlers behind a queue. Left in place, every later warning
    was recorded twice, and `test_diagnostics` failed whenever a file that
    calls a `main` (the shared proxy's, for one) ran before it.
    """
    import logging

    from collab.client import daemon_files
    root, ours = logging.getLogger(), logging.getLogger("collab")
    saved = (list(root.handlers), root.level, list(ours.handlers), ours.level)
    listener = daemon_files._listener
    yield
    root.handlers[:], root.level, ours.handlers[:], ours.level = saved
    left = daemon_files._listener
    if left is not listener:
        if callable(getattr(left, "stop", None)):  # some tests plant a stand-in
            left.stop()
        daemon_files._listener = listener


@pytest.fixture()
def profile(tmp_path, monkeypatch):
    """A saved session profile in a home of its own.

    Four test files wrote this same fixture out by hand. A client-side fixture
    belongs here for the same reason the server-side ones below do.
    """
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    home = tmp_path / "collab"
    (home / "sessions" / "s").mkdir(parents=True)
    p = SessionProfile(session_id="s", url="http://h/", name="edith",
                       host_name="jarvis", token="t", home=str(home))
    p.save()
    return p


@pytest.fixture()
def folder(tmp_path, monkeypatch):
    """An empty themes folder, with both theme caches cleared around it."""
    d = tmp_path / "themes"
    d.mkdir()
    monkeypatch.setattr(themes, "user_themes_dir", lambda home=None: d)
    themes._MD_CACHE.clear()
    tui._THEME_CACHE.clear()
    yield d
    themes._MD_CACHE.clear()
    tui._THEME_CACHE.clear()


@pytest.fixture()
def session(tmp_path):
    """A hub with a host already registered and an open invite."""
    store = Store(tmp_path / "hub.db")
    invite = new_secret()
    host_token = new_secret()
    store.add_invite(invite, ttl_seconds=3600)
    store.add_participant("alice", host_token, is_host=True, meta={"focus": "auth refactor"})
    store.add_room("general", "alice")
    app = create_app(store=store, session_id="s_test", host_name="alice",
                     public_url="http://testserver")
    return {"app": app, "store": store, "invite": invite, "host_token": host_token}


@pytest.fixture()
def client(session):
    from fastapi.testclient import TestClient
    with TestClient(session["app"]) as c:
        yield c


@pytest.fixture()
def host_headers(session):
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {session['host_token']}"}


@pytest.fixture()
def live_server(session):
    """A real uvicorn server on a free port.

    Streaming responses do not behave under Starlette's TestClient, and the SSE
    feed is the part most worth testing honestly, so these tests speak real HTTP.
    """
    import threading
    import time

    import httpx
    import uvicorn

    from collab.server.tunnel import free_port

    port = free_port()
    config = uvicorn.Config(session["app"], host="127.0.0.1", port=port,
                            log_level="error", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/ext/collab/v1/health", timeout=1.0).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:
        raise RuntimeError("the test server did not start")

    yield {"base": base, **session}

    server.should_exit = True
    thread.join(timeout=10)
