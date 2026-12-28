"""A host's own TLS route has a certificate that no public authority signed: whoever goes to a profile's address passes the one the profile keeps.

One did not (2.5.0, `standby_main.Publisher.publish`): the machine that was to keep a copy could never publish its address where it reached the host by
that route, and was told that the two versions did not fit. The certificate is passed at each place that makes a client, and nothing but such a list as this
sees that one of them forgets it: it works everywhere else.
"""
from __future__ import annotations

import ast
import asyncio
import json
import shutil
import threading
import time
from pathlib import Path

import pytest

import collab
from collab import cli, routes, standby_main
from collab.client.hub_client import HubClient
from collab.server import local_tls
from test_a_planned_handoff_loses_nothing import _port, no_real_prompt, world  # noqa: F401 – two are fixtures

SRC = Path(collab.__file__).parent


@pytest.fixture
def tls(world, tmp_path, monkeypatch):  # noqa: F811
    """The host's TLS route, by the code that a hub runs for it, and bob on it."""
    if not shutil.which("openssl"):
        pytest.skip("openssl is not installed")
    kept = tmp_path / "route"
    kept.mkdir()
    loop, ready, found = asyncio.new_event_loop(), threading.Event(), []

    async def begin() -> None:
        found.append(local_tls.LocalTLS(world.old, "127.0.0.1", local_tls.server_context(kept, "127.0.0.1")))
        await found[0].start()
        ready.set()

    def serve() -> None:
        loop.run_until_complete(begin())
        loop.run_forever()
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    assert ready.wait(20)
    where = f"https://127.0.0.1:{found[0].port}"
    bob = world.bob
    assert routes.remember(bob, {"session_id": "s_test", "secure_local_url": where, "local_url": world.old,
                                 "local_certificate": local_tls.read_certificate(kept), "public_url": world.old}, original_url=world.old)
    bob.url = where
    bob.save(make_current=False)
    # The world's own commands go by the plain address; collab's go by the profile's route.
    monkeypatch.setattr(world, "client", lambda p: HubClient(p.url, p.token, session=p.session_id, state_dir=p.dir, **routes.options(p)))
    monkeypatch.setattr(cli, "_client", world.client)
    yield where
    asyncio.run_coroutine_threadsafe(found[0].close(), loop).result(20)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(20)
    loop.close()


def test_a_standby_that_reaches_its_host_by_the_hosts_own_tls_route_publishes_its_address(world, tls, capsys):  # noqa: F811
    """The commands a person runs and the real process at the standby's address."""
    world.standby(serve=False)
    port = _port()
    world.new = f"http://127.0.0.1:{port}"
    said = world.run("bob", "standby", "serve", "--url", world.new, "--port", str(port))
    log = world.here / "serve.log"
    assert said == 0, capsys.readouterr().err + (log.read_text() if log.exists() else "")
    assert json.loads((world.bob.dir / "profile.json").read_text())["url"] == tls, "it went by another route, and this showed nothing"
    assert standby_main.last_said(world.here)["state"] == "published"
    assert world.app.state.replica_enrolment.route(time.time())["url"] == world.new


#: Clients that carry a token to an address that is no route of a profile's: (file, function) -> why no certificate belongs there.
PLAIN = {("cli.py", "_cmd_host"): "the hub it has just started on this computer, at its plain local address; the profile is new and has no routes yet"}


def _clients():
    """(file, line, the functions around it, the call) of every `HubClient(` in the package."""
    for path in sorted(SRC.rglob("*.py")):
        found: list[tuple] = []

        def walk(node: ast.AST, around: tuple[str, ...]) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                around = (*around, node.name)
            if isinstance(node, ast.Call) and (getattr(node.func, "id", "") or getattr(node.func, "attr", "")) == "HubClient":
                found.append((node.lineno, around, node))
            for child in ast.iter_child_nodes(node):
                walk(child, around)
        walk(ast.parse(path.read_text()), ())
        for line, around, node in found:
            yield str(path.relative_to(SRC)), line, around, node


def _carries_a_token(call: ast.Call) -> bool:
    return len(call.args) > 1 or any(k.arg == "token" for k in call.keywords)


def _is_pinned(call: ast.Call) -> bool:
    """`**options(x)` or `**routes.options(x)`."""
    return any(k.arg is None and isinstance(k.value, ast.Call) and (getattr(k.value.func, "id", "") or getattr(k.value.func, "attr", "")) == "options"
               for k in call.keywords)


def test_every_client_that_carries_a_token_is_pinned_to_its_profiles_route():
    """WALKED AND NOT LISTED, so that the next one is looked at too. A client without a token asks an address that somebody named, before there is a profile or
    before it is believed. `HubClient` alone: what is made by hand of httpx (`daemon`, `passkey_adapter`, `light_http`) is run over such a route by its own tests."""
    clients = list(_clients())
    assert len(clients) > 25, "it no longer finds them"
    bare = {(file, around[0] if around else ""): line for file, line, around, call in clients if _carries_a_token(call) and not _is_pinned(call)}
    assert set(bare) == set(PLAIN), f"without the certificate of the profile's route: {bare}"


def test_the_walk_sees_one_that_forgets():
    good, bad = (ast.parse(text).body[0].value for text in ("HubClient(p.url, p.token, **routes.options(p))", "HubClient(p.url, p.token, session=s, **more)"))
    assert _carries_a_token(good) and _is_pinned(good) and _carries_a_token(bad) and not _is_pinned(bad)
    assert not _carries_a_token(ast.parse("HubClient(address, timeout=2.0)").body[0].value)
