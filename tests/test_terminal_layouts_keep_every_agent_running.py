"""Switching terminal layouts moves agent panes; it never restarts an agent.

Plan row D4.6, by execution on a private tmux server. The fault each case
prevents: a layout switch that respawns a CLI (losing its conversation), one
that drags a pane the person made along with the agents, one that leaves
the person somewhere else than where they were, and one that piles up
windows when asked for the layout it already has.
"""
from __future__ import annotations

import shutil

import pytest

from collab.client import terminal_backend as tb
from collab.client.tmux_backend import TILED_NAME
from test_tmux_backend_native import SESSION, Server, _backend, _env  # noqa: F401 – shared fixtures
from test_tmux_backend_native import agent, server  # noqa: F401 – pytest fixtures by name

native = pytest.mark.skipif(not shutil.which("tmux"), reason="tmux is not installed")
SLOTS = ("agent-1", "agent-2", "agent-3")


def _open_team(server, agent):
    script, out = agent
    backend = _backend(server)
    for slot in SLOTS:
        backend.open(slot, [str(script)], env=_env(out, slot), cwd="/")
    return backend


def _layout(server):
    """pane -> window, for every pane on the server."""
    rows = server.tmux("list-panes", "-a", "-F", "#{pane_id}\t#{window_id}").split("\n")
    return dict(line.split("\t") for line in rows if line)


def _identities(backend):
    return {i.slot: (i.pane, i.pid, i.stamp) for i in backend.list_owned()}


def _active(server):
    return server.tmux("display-message", "-p", "-t", "main:", "#{pane_id}").strip()


@native
def test_every_switch_keeps_every_agent_process_and_stamp(server, agent):
    """windows → tiled → focus → windows: pids and stamps identical throughout."""
    backend = _open_team(server, agent)
    before = _identities(backend)
    assert len(before) == 3
    for layout in ("tiled", "focus", "windows", "focus", "tiled", "windows"):
        outcome = backend.arrange(layout, selected="agent-2")
        assert outcome, (layout, outcome.reason)
        assert _identities(backend) == before, layout
        assert all(backend.is_same(i) for i in backend.list_owned()), layout


@native
def test_each_layout_puts_the_panes_where_it_says(server, agent):
    """windows: one each; tiled: all together apart from the dashboard; focus: one beside it."""
    backend = _open_team(server, agent)
    panes = {slot: pane for slot, (pane, _pid, _stamp) in _identities(backend).items()}

    backend.arrange("tiled")
    where = _layout(server)
    tiled = {where[p] for p in panes.values()}
    assert len(tiled) == 1 and where[server.anchor] not in tiled
    name = server.tmux("display-message", "-p", "-t", panes["agent-1"], "#{window_name}").strip()
    assert name == TILED_NAME

    backend.arrange("focus", selected="agent-3")
    where = _layout(server)
    assert where[panes["agent-3"]] == where[server.anchor]
    assert len({where[panes["agent-1"]], where[panes["agent-2"]], where[server.anchor]}) == 3

    backend.arrange("windows")
    where = _layout(server)
    assert len({where[p] for p in panes.values()} | {where[server.anchor]}) == 4
    for slot, pane in panes.items():
        assert server.tmux("display-message", "-p", "-t", pane, "#{window_name}").strip() == slot


@native
def test_arranging_the_current_layout_again_creates_nothing(server, agent):
    """Asking twice is asking once: same windows, same panes."""
    backend = _open_team(server, agent)
    for layout in ("windows", "tiled", "focus"):
        backend.arrange(layout, selected="agent-1")
        windows, panes = server.windows(), _layout(server)
        backend.arrange(layout, selected="agent-1")
        assert server.windows() == windows and _layout(server) == panes, layout


@native
def test_the_persons_own_window_and_split_are_never_moved(server, agent):
    """A window they opened and a pane they split beside an agent stay exactly where they were."""
    backend = _open_team(server, agent)
    mine = server.tmux("new-window", "-d", "-P", "-F", "#{pane_id}", "-t", "main:",
                       "--", "/bin/sh", "-c", "sleep 600").strip()
    agent_pane = _identities(backend)["agent-1"][0]
    split = server.tmux("split-window", "-d", "-P", "-F", "#{pane_id}", "-t", agent_pane,
                        "--", "/bin/sh", "-c", "sleep 600").strip()
    where = _layout(server)
    my_window, split_window = where[mine], where[split]
    for layout in ("tiled", "focus", "windows"):
        backend.arrange(layout, selected="agent-1")
        where = _layout(server)
        assert where[mine] == my_window and where[split] == split_window, layout


@native
def test_the_pane_the_person_was_in_is_active_again_afterwards(server, agent):
    """A layout switch must not leave the person looking at something else."""
    backend = _open_team(server, agent)
    mine = server.tmux("new-window", "-P", "-F", "#{pane_id}", "-t", "main:",
                       "--", "/bin/sh", "-c", "sleep 600").strip()   # not -d: it becomes active
    assert _active(server) == mine
    for layout in ("tiled", "focus", "windows"):
        backend.arrange(layout, selected="agent-2")
        assert _active(server) == mine, layout


@pytest.fixture
def narrow():
    """A server whose window is 90 columns from the start.

    Not `window-size manual` plus `resize-window` on the shared fixture: on
    tmux 3.4 with no client attached, the next new-window after that crashed
    the server («server exited unexpectedly», reproduced by hand).
    """
    import secrets
    s = Server(f"collab-test-{secrets.token_hex(4)}")
    s.tmux("new-session", "-d", "-s", "main", "-x", "90", "-y", "30", "--", "/bin/sh", "-c", "sleep 600")
    s.socket = s.tmux("display-message", "-p", "-t", "main:", "#{socket_path}").strip()
    s.anchor = s.tmux("display-message", "-p", "-t", "main:", "#{pane_id}").strip()
    try:
        yield s
    finally:
        s.stop()


@native
def test_focus_on_a_narrow_window_zooms_the_agent_and_zoom_returns(narrow, agent):
    """Below dashboard plus agent minimum the agent gets the whole window; zoom gives it back."""
    server = narrow
    backend = _open_team(server, agent)
    identity = next(i for i in backend.list_owned() if i.slot == "agent-1")
    assert backend.arrange("focus", selected="agent-1")
    zoomed = lambda: server.tmux("display-message", "-p", "-t", identity.pane, "#{window_zoomed_flag}").strip()
    assert zoomed() == "1"
    assert backend.zoom(identity) and zoomed() == "0"
    assert backend.is_same(identity)


@native
def test_a_wide_window_shows_the_agent_beside_a_compact_dashboard(server, agent):
    """At 120 columns both fit: dashboard about 40 columns, agent the rest, nothing zoomed."""
    backend = _open_team(server, agent)
    identity = next(i for i in backend.list_owned() if i.slot == "agent-2")
    backend.arrange("focus", selected="agent-2")
    width = lambda pane: int(server.tmux("display-message", "-p", "-t", pane, "#{pane_width}").strip())
    flag = server.tmux("display-message", "-p", "-t", identity.pane, "#{window_zoomed_flag}").strip()
    assert flag == "0"
    assert width(server.anchor) < width(identity.pane)


@native
def test_an_agent_that_fails_verification_is_left_where_it_is(server, agent):
    """Only verified panes move; a replaced one is named and not touched."""
    backend = _open_team(server, agent)
    stale = _identities(backend)["agent-3"][0]
    server.tmux("respawn-pane", "-k", "-t", stale, "--", "/bin/sh", "-c", "sleep 600")
    before = _layout(server)[stale]
    outcome = backend.arrange("tiled")
    assert outcome and "agent-3" in outcome.reason
    assert _layout(server)[stale] == before


def test_unknown_layouts_and_the_in_place_backend_say_no():
    """A typo is refused; in place there is nothing to arrange, and it says so."""
    from collab.client.tmux_backend import TmuxBackend
    with pytest.raises(ValueError, match="windows, tiled, focus"):
        TmuxBackend("/tmp/s", session=SESSION, anchor_pane="%0").arrange("grid")
    outcome = tb.InPlaceBackend("Ghostty on Linux").arrange("tiled")
    assert not outcome and "in place" in outcome.reason
