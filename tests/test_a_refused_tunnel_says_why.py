"""A tunnel ngrok refuses to start is reported with ngrok's reason, not a guess.

On 2026-11-13 `collab host` ran on a machine with ngrok installed whose free
account's one endpoint was already online in another ngrok process. ngrok
exited with ERR_NGROK_334; the host printed «no public tunnel» followed by
«ngrok was not found» — true of nothing — and the session went local-only with
no hint of the cause or of the reserved domain that fixed it.
"""

from __future__ import annotations

import os
import stat

import pytest

from collab import config
from collab.server import tunnel as t

#: What ngrok 3.39 wrote to its log for ERR_NGROK_334, both the logfmt line
#: and the plain ERROR lines, as captured from the live failure.
REFUSAL = (
    't=2026-11-13T17:25:59-0500 lvl=crit msg="command failed" err="failed to '
    "start tunnel: The endpoint 'https://willing-settled-iguana.ngrok-free.app'"
    " is already online. Either\\n1. stop your existing endpoint first, or\\n2."
    ' start both endpoints\\r\\n\\r\\nERR_NGROK_334\\r\\n"\n'
    "ERROR:  failed to start tunnel: The endpoint "
    "'https://willing-settled-iguana.ngrok-free.app' is already online. Either\n"
    "ERROR:  ERR_NGROK_334\n"
)


def _fake_ngrok(tmp_path, body: str, status: int = 1) -> str:
    """An executable that prints `body` and exits — a real process, not a mock,
    so the log is written and read back the way the hub's is."""
    payload = tmp_path / "refusal.txt"
    payload.write_text(body)
    exe = tmp_path / "ngrok"
    exe.write_text(f"#!/bin/sh\ncat '{payload}'\nexit {status}\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return str(exe)


def test_ngroks_reason_is_read_back_whole_including_the_dotted_domain(tmp_path):
    """The message quotes a domain; a terminator on any «.» cut it at the first
    label and left «https://willing-settled-iguana» as the reason."""
    log = tmp_path / "ngrok.log"
    log.write_text("earlier run: ERR_NGROK_108\n" + REFUSAL)
    offset = len("earlier run: ERR_NGROK_108\n")

    reason = t.failure_from_log(str(log), offset)

    assert reason == ("ERR_NGROK_334: The endpoint "
                      "'https://willing-settled-iguana.ngrok-free.app' "
                      "is already online")


def test_a_log_with_no_recognisable_cause_yields_no_invented_one(tmp_path):
    log = tmp_path / "ngrok.log"
    log.write_text("t=1 lvl=info msg=starting\n")
    assert t.failure_from_log(str(log), 0) == ""
    assert t.failure_from_log(None, 0) == ""
    assert t.remedy_for("") == ""


def test_the_endpoint_in_use_refusal_names_the_reserved_domain_remedy():
    remedy = t.remedy_for("ERR_NGROK_334: The endpoint 'x' is already online")
    assert "--domain" in remedy
    assert "collab kill" in remedy, "resuming over a running hub starts a second one"
    assert "keeps that domain" in remedy, "the fix must say it lasts"


def test_a_real_ngrok_that_exits_hands_its_reason_to_the_supervisor(tmp_path, monkeypatch):
    exe = _fake_ngrok(tmp_path, REFUSAL)
    monkeypatch.setattr(t, "ngrok_path", lambda: exe)
    monkeypatch.setattr(t, "_existing_tunnel", lambda port: None)

    sup = t.TunnelSupervisor(9000, log_path=str(tmp_path / "ngrok.log"))
    assert sup.start() == ""

    assert sup.last_error.startswith("ERR_NGROK_334: ")
    assert sup.own_pid() == 0


def test_an_exit_with_nothing_in_the_log_still_says_ngrok_exited(tmp_path, monkeypatch):
    exe = _fake_ngrok(tmp_path, "", status=3)
    monkeypatch.setattr(t, "ngrok_path", lambda: exe)
    monkeypatch.setattr(t, "_existing_tunnel", lambda port: None)

    sup = t.TunnelSupervisor(9000, log_path=str(tmp_path / "ngrok.log"))
    sup.start()

    assert sup.last_error == "ngrok exited with status 3"


def test_a_start_that_succeeds_clears_the_previous_reason(monkeypatch):
    sup = t.TunnelSupervisor(9000)
    sup.last_error = "ERR_NGROK_334: stale"
    monkeypatch.setattr(t, "start_tunnel",
                        lambda *a, **k: t.Tunnel(public_url="https://a.ngrok.app"))

    assert sup.start() == "https://a.ngrok.app"
    assert sup.last_error == "", "a reason left behind would be printed by the next host"


def test_the_failure_reaches_the_hub_record_and_a_recovery_clears_it(tmp_path):
    """`collab host` prints what `hub.json` says; the watcher's recovery must
    not leave the old reason there for the next host to repeat."""
    import json

    from collab import hub_main
    from collab.server.session import HubConfig

    cfg = HubConfig(session_id="s_x", host_name="h", port=9000, bind="127.0.0.1",
                    invite="i", host_token="tok", home=str(tmp_path),
                    tunnel_error="ERR_NGROK_334: busy")
    cfg.dir.mkdir(parents=True)
    cfg.save()
    assert json.loads((cfg.dir / "hub.json").read_text())["tunnel_error"]

    hub_main.remember_url(cfg, None, "https://back.ngrok.app", True)

    assert json.loads((cfg.dir / "hub.json").read_text())["tunnel_error"] == ""


@pytest.mark.parametrize("given, stored", [
    ("rafael.example.ngrok.app", "rafael.example.ngrok.app"),
    ("https://Rafael.Example.ngrok.app/", "rafael.example.ngrok.app"),
    ("https://rafael.example.ngrok.app#secret", "rafael.example.ngrok.app"),
])
def test_the_default_ngrok_domain_is_stored_as_the_bare_host(given, stored):
    """People paste the URL out of a browser; ngrok's `--domain` wants the host."""
    assert config.set_ngrok_domain(given) == stored
    assert config.ngrok_domain() == stored


@pytest.mark.parametrize("bad", ["not a domain", "localhost", "-x.ngrok.app", "a..b"])
def test_a_default_ngrok_domain_ngrok_could_not_serve_is_refused(bad):
    with pytest.raises(ValueError):
        config.set_ngrok_domain(bad)
    assert config.ngrok_domain() == "", "a refused value must not be half-written"


def test_an_empty_default_ngrok_domain_clears_it():
    config.set_ngrok_domain("a.ngrok.app")
    assert config.set_ngrok_domain("") == ""
    assert "ngrok_domain" not in config.load_config()


def test_the_setting_is_in_the_registry_beside_rules():
    names = [s.name for s in config.settings()]
    assert "ngrok_domain" in names
    assert names.index("ngrok_domain") == names.index("rules") + 1


# ── Through `collab host` itself, with a real hub and a fake ngrok ──────────
#
# The tests above pass with both headline features removed: three mutants —
# the hub never writing `tunnel_error`, and resume or create ignoring the
# default domain — survived them (adversarial review, 2026-11-13). These drive
# the real path: `collab host` starts a hub, the hub starts our fake ngrok,
# the fake records its argv and refuses, and the host prints what hub.json says.

import contextlib
import io
import time
from pathlib import Path


def _hubs_of(home) -> list[int]:
    """Hub processes whose COLLAB_HOME is exactly this test's own home.

    By environment, never by name alone: these are processes this test's own
    `collab host` spawned, and nothing else on the machine shares that home.
    """
    found = []
    proc = Path("/proc")
    if not proc.is_dir():
        return found
    want = f"COLLAB_HOME={home}".encode()
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            if b"collab.hub_main" not in (entry / "cmdline").read_bytes():
                continue
            if want in (entry / "environ").read_bytes().split(b"\0"):
                found.append(int(entry.name))
        except OSError:
            continue
    return found


@pytest.fixture
def hosting(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.delenv("COLLAB_NAME", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(config, "repo_root", lambda cwd=None: tmp_path)
    config._CACHE.clear()
    # THE SHARED PROXY ON, as a machine may well have it: every case here that
    # is about a hub's OWN ngrok says `--tunnel own` (see `_host`), and this is
    # what makes that load-bearing rather than decorative while the default is
    # `off` (R11d-2).
    config.set_proxy_mode("on")
    yield tmp_path
    # EVERY HUB THIS TEST STARTED, WHATEVER HAPPENED. `_host` stops what
    # `hosted_sessions` lists, but a failed assertion, a test that hosts
    # without `_host`, or a mutant that lets a refused host through all left
    # hubs running: five were found three hours later, idle, holding ports.
    import signal

    for pid in _hubs_of(tmp_path / ".collab"):
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 5
    while _hubs_of(tmp_path / ".collab") and time.monotonic() < deadline:
        time.sleep(0.05)
    for pid in _hubs_of(tmp_path / ".collab"):
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)


def _fake_ngrok_on_path(root, monkeypatch, body: str) -> None:
    bin_dir = root / "bin"
    bin_dir.mkdir(exist_ok=True)
    exe = bin_dir / "ngrok"
    exe.write_text(f"#!/bin/sh\necho \"$@\" >> '{root}/argv.txt'\n{body}")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")


def _told(code, out) -> str:
    """What a command came to, for the message of an assertion: its status and its last words, both streams as they came.

    One of this file's tests failed once in nine runs (2026-12-27), and nothing told what the command had said.

    `code` IS TAKEN IN A LINE OF ITS OWN BEFORE THE ASSERT. Written as `assert (code := main(…)) == 0, _told(code, …)`, pytest
    puts the whole expression in place of the second `code`: the command ran again for the message, and it told of that run."""
    return f"it returned {code} and said:\n{out.getvalue()[-3000:]}"


def _host(root, *extra) -> str:
    """One `collab host`, and the hub it started stopped again — every time,
    so no case ever leaves two hubs on one session.

    Its status is not judged here, since some cases look at what a refusal said; it is
    printed with the words, which pytest shows of a test that fails."""
    from collab.cli import main
    from collab.server.session import HubConfig, hosted_sessions, stop_session

    out, code = io.StringIO(), "nothing: it raised"
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            # `--tunnel own`: these cases are about a hub's OWN ngrok — its
            # argv, its refusal, its domain. Under the shared proxy (R11d-2)
            # the tunnel belongs to the proxy, so without this a `proxy` setting
            # on the machine would make them test something else entirely.
            code = main(["host", "--no-daemon", "--no-update-check", "--name", "alice",
                         "--tunnel", "own", *extra])
    finally:
        print(f"collab host {' '.join(extra)}: {_told(code, out)}")
        for cfg in hosted_sessions(root / ".collab"):
            stop_session(HubConfig.load(cfg.session_id, cfg.home) or cfg)
    return out.getvalue()


def _domains(root) -> list[str]:
    """The `--domain` each ngrok launch was given, "" for none, in order."""
    seen = []
    for line in (root / "argv.txt").read_text().splitlines():
        if not line.startswith("http "):
            continue
        words = line.split()
        seen.append(words[words.index("--domain") + 1] if "--domain" in words else "")
    return seen


def test_the_host_prints_the_refusal_the_hub_recorded_with_its_remedy(hosting, monkeypatch):
    _fake_ngrok_on_path(hosting, monkeypatch,
                        "echo \"ERROR:  failed to start tunnel: The endpoint 'https://a.ngrok-free.app' "
                        "is already online. Either\"\necho 'ERROR:  ERR_NGROK_334'\nexit 1\n")
    out = _host(hosting, "--fresh")

    assert "ngrok refused: ERR_NGROK_334: The endpoint 'https://a.ngrok-free.app' is already online" in out
    assert "collab kill" in out, "the remedy must not resume over a hub that is still running"
    assert "ngrok was not found" not in out
    assert "add-authtoken" not in out, "334 is not an authtoken problem"


def test_an_unknown_refusal_gets_its_words_not_the_authtoken_paragraph(hosting, monkeypatch):
    _fake_ngrok_on_path(hosting, monkeypatch,
                        "echo 'ERROR:  failed to start tunnel: The domain x.ngrok.app is "
                        "reserved for another account. Then'\necho 'ERROR:  ERR_NGROK_320'\nexit 1\n")
    out = _host(hosting, "--fresh")

    assert "ERR_NGROK_320: The domain x.ngrok.app is reserved for another account" in out
    assert "add-authtoken" not in out
    assert "ngrok.log" in out


def test_the_default_domain_reaches_ngrok_on_create_and_a_corrected_one_on_resume(
        hosting, monkeypatch):
    """Two hosts, ~10 s each: create uses the default, and resume uses a
    CORRECTED default over the session's old pin — the order that once kept a
    wrong domain through every fix of the setting. The rest of the precedence
    is `host_domain`'s, tested below without a hub."""
    _fake_ngrok_on_path(hosting, monkeypatch, "echo 'ERROR:  ERR_NGROK_334'\nexit 1\n")

    config.set_ngrok_domain("first.ngrok.app")
    _host(hosting, "--fresh")
    config.set_ngrok_domain("fixed.ngrok.app")
    _host(hosting)

    assert _domains(hosting) == ["first.ngrok.app", "fixed.ngrok.app"]


def test_the_334_remedy_lasts_past_the_next_plain_host(hosting, monkeypatch):
    """The remedy's own path: a session created FROM the default, then
    `--resume --domain own`, then a plain `collab host`. Deleting the resume
    path's provenance once left every test green while this went shared,
    own, shared — colliding again (review mutant n1c)."""
    _fake_ngrok_on_path(hosting, monkeypatch, "echo 'ERROR:  ERR_NGROK_334'\nexit 1\n")
    config.set_ngrok_domain("shared.ngrok.app")

    _host(hosting, "--fresh")
    _host(hosting, "--resume", "--domain", "own.ngrok.app")
    _host(hosting)

    assert _domains(hosting) == ["shared.ngrok.app", "own.ngrok.app", "own.ngrok.app"]


@pytest.mark.parametrize("flag, pinned, pinned_from, default, used", [
    ("flag.ngrok.app", "pin.ngrok.app", "flag", "dflt.ngrok.app", ("flag.ngrok.app", "flag")),
    ("https://Flag.ngrok.app/", "", "", "", ("flag.ngrok.app", "flag")),
    ("", "pin.ngrok.app", "flag", "dflt.ngrok.app", ("pin.ngrok.app", "flag")),
    ("", "pin.ngrok.app", "", "dflt.ngrok.app", ("pin.ngrok.app", "flag")),
    # a legacy pin equal to the default: 2.1.2 dropped `domain_from` on save
    ("", "dflt.ngrok.app", "", "dflt.ngrok.app", ("dflt.ngrok.app", "default")),
    ("", "pin.ngrok.app", "default", "dflt.ngrok.app", ("dflt.ngrok.app", "default")),
    # a defaulted pin follows a CLEARED default too
    ("", "pin.ngrok.app", "default", "", ("", "")),
    ("", "", "", "dflt.ngrok.app", ("dflt.ngrok.app", "default")),
    ("", "", "", "", ("", "")),
])
def test_a_chosen_pin_beats_the_default_and_a_defaulted_pin_follows_it(
        flag, pinned, pinned_from, default, used):
    """A pin from before `domain_from` existed reads as chosen: a flag was
    the only way to pin then."""
    assert config.host_domain(flag, pinned, pinned_from, default) == used


def test_a_bad_domain_flag_is_refused_before_any_hub_starts(hosting, monkeypatch, capsys):
    from collab.cli import main
    assert main(["host", "--no-daemon", "--no-update-check", "--domain", "not a domain"]) == 2
    said = capsys.readouterr()
    assert "not a domain ngrok can serve" in said.out + said.err


def test_an_invalid_stored_default_is_named_by_collab_host(hosting, monkeypatch):
    """Dropped silently, a hand-edited default meant a random domain with no
    word why; `collab host` must say it is ignoring the value."""
    import json
    _fake_ngrok_on_path(hosting, monkeypatch, "echo 'ERROR:  ERR_NGROK_334'\nexit 1\n")
    path = config.global_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ngrok_domain": "https://bad domain/"}))
    config._CACHE.clear()

    out = _host(hosting, "--fresh")

    assert "ignoring the ngrok_domain setting 'https://bad domain/'" in out
    config.set_ngrok_domain("ok.ngrok.app")
    assert config.ngrok_domain_ignored() == ""


def test_the_reason_is_read_from_the_end_of_a_long_run(tmp_path):
    """A head-capped read returned an early, superseded failure from a 92 KB log."""
    log = tmp_path / "ngrok.log"
    log.write_text("ERROR:  failed to start tunnel: early. x\nERROR:  ERR_NGROK_1\n"
                   + "t=1 lvl=info msg=noise\n" * 4000
                   + "ERROR:  failed to start tunnel: final. x\nERROR:  ERR_NGROK_2\n")
    assert t.failure_from_log(str(log), 0) == "ERR_NGROK_2: final"


def test_a_tunnel_that_never_came_up_is_not_called_an_authtoken_problem(tmp_path):
    """A missing authtoken exits at once with ERR_NGROK_4018; a 25 s silence
    is a network fault, and the authtoken paragraph would send people to fix
    the one thing that is fine."""
    from collab.cli import tunnel_report
    from collab.server.session import HubConfig

    cfg = HubConfig(session_id="s_x", host_name="h", port=9000, bind="127.0.0.1",
                    invite="i", host_token="tok", home=str(tmp_path),
                    tunnel_error="ngrok gave no public URL within 25 s")
    out = "\n".join(tunnel_report(cfg, installed=True))
    assert "within 25 s" in out
    assert "add-authtoken" not in out
    assert "ngrok.log" in out


def test_a_hand_edited_default_that_is_not_a_domain_never_reaches_ngrok(hosting, monkeypatch):
    import json

    _fake_ngrok_on_path(hosting, monkeypatch, "echo 'ERROR:  ERR_NGROK_334'\nexit 1\n")
    path = config.global_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ngrok_domain": "https://bad domain/"}))
    config._CACHE.clear()

    _host(hosting, "--fresh")

    assert _domains(hosting) == [""]


def test_the_last_failure_in_a_log_names_its_own_reason(tmp_path):
    """Code from the last error, sentence from the first, once read as one."""
    log = tmp_path / "ngrok.log"
    log.write_text("ERROR:  failed to start tunnel: first reason. More\nERROR:  ERR_NGROK_1\n"
                   "ERROR:  failed to start tunnel: second reason. More\nERROR:  ERR_NGROK_2\n")
    assert t.failure_from_log(str(log), 0) == "ERR_NGROK_2: second reason"


def test_a_reason_at_the_very_end_of_the_log_is_kept(tmp_path):
    log = tmp_path / "ngrok.log"
    log.write_text("ERROR:  ERR_NGROK_9\nERROR:  failed to start tunnel: cut off here")
    assert t.failure_from_log(str(log), 0) == "ERR_NGROK_9: cut off here"


def test_one_enormous_line_is_read_in_bounded_time(tmp_path):
    """A lazy match with no terminator is quadratic: 200 KB on one line took
    9.85 s in the review. Lines are capped, and so is the read."""
    import time as clock

    log = tmp_path / "ngrok.log"
    log.write_text("failed to start tunnel: " * 20_000)   # ~480 KB, one line
    started = clock.monotonic()
    t.failure_from_log(str(log), 0)
    took = clock.monotonic() - started
    # The load beside it: on a busy machine a slow second is not this code's.
    assert took < 0.5, f"it took {took:.2f} s, with a load of {os.getloadavg()[0]:.1f} on {os.cpu_count()} processors"


@pytest.mark.parametrize("given, stored", [
    ("x.ngrok.app:443", "x.ngrok.app"),
    ("https://x.ngrok.app/?q=1", "x.ngrok.app"),
])
def test_a_port_or_query_is_stripped_from_a_pasted_domain(given, stored):
    assert config.set_ngrok_domain(given) == stored


def test_a_bare_ip_address_is_not_a_reservable_domain():
    with pytest.raises(ValueError):
        config.set_ngrok_domain("1.2.3.4")


def test_a_hub_left_running_by_a_test_is_stopped_by_the_fixture(tmp_path, monkeypatch):
    """The teardown itself: a hub started under the fixture's home and never
    stopped by the test must be gone once the fixture is finalised."""
    import subprocess
    import sys

    gen = hosting.__wrapped__(tmp_path, monkeypatch) if hasattr(hosting, "__wrapped__") else None
    home = tmp_path / ".collab"
    stray = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", "collab.hub_main"],
        env={**os.environ, "COLLAB_HOME": str(home)})
    try:
        assert stray.pid in _hubs_of(home)
        if gen is not None:
            next(gen)
            with contextlib.suppress(StopIteration):
                next(gen)
        else:
            pytest.skip("fixture function not reachable for a direct call")
        assert stray.wait(timeout=10) is not None
    finally:
        if stray.poll() is None:
            stray.kill()


def _revive_like_the_daemon(root):
    """Start the session's hub again the way the host daemon revives a dead
    one: from the saved session only, with the daemon's own environment, which
    never carried `collab host`'s COLLAB_NO_TUNNEL.

    Waits first for the OLD hub to be gone — `stop_session` signals and
    returns, and a dying hub still answers /health, which once made this
    report «up» after 0.0 s about the wrong process (adversarial review of
    #159). «Up» then means hub.json names the revived pid: the hub records
    itself only after its tunnel decision, so ngrok's launch, if any, has
    already happened by then."""
    import subprocess
    import sys

    from collab.server.session import HubConfig, hosted_sessions

    deadline = time.monotonic() + 15
    while _hubs_of(root / ".collab") and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _hubs_of(root / ".collab"), "the previous hub never went away"

    cfg = hosted_sessions(root / ".collab")[0]
    env = {k: v for k, v in os.environ.items() if k != "COLLAB_NO_TUNNEL"}
    env["COLLAB_HOME"] = cfg.home
    proc = subprocess.Popen([sys.executable, "-m", "collab.hub_main", cfg.session_id],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, start_new_session=True, env=env)
    deadline = time.monotonic() + 30
    up = False
    while time.monotonic() < deadline and not up:
        latest = HubConfig.load(cfg.session_id, cfg.home)
        up = bool(latest and latest.pid == proc.pid)
        if not up:
            time.sleep(0.1)
    return proc, up


def test_a_local_only_session_stays_local_when_its_daemon_revives_the_hub(
        hosting, monkeypatch):
    """A hub revived by the host daemon inherits the daemon's environment, not
    `collab host`'s, so `--no-tunnel` lived nowhere it could see: the revived
    hub started ngrok and tried to publish a session its host had kept local
    (an R17 load run, stopped only by ERR_NGROK_334). The choice now travels
    with the session."""
    from collab.server.session import HubConfig, hosted_sessions, stop_session

    _fake_ngrok_on_path(hosting, monkeypatch, "exit 1\n")
    _host(hosting, "--no-tunnel")
    cfg = hosted_sessions(hosting / ".collab")[0]
    assert cfg.no_tunnel is True
    assert not (hosting / "argv.txt").exists()

    proc, up = _revive_like_the_daemon(hosting)
    try:
        assert up, "the revived hub did not come up"
        assert not (hosting / "argv.txt").exists(), "the revived hub started ngrok"
    finally:
        stop_session(HubConfig.load(cfg.session_id, cfg.home) or cfg)
        with contextlib.suppress(Exception):
            proc.wait(timeout=10)


def test_a_published_session_is_published_again_when_its_hub_is_revived(
        hosting, monkeypatch):
    """The converse, so the guard above cannot pass by never tunnelling at all:
    a host that did not ask for --no-tunnel gets its tunnel back on revival,
    and a later plain `collab host` clears an earlier --no-tunnel."""
    from collab.server.session import HubConfig, hosted_sessions, stop_session

    _fake_ngrok_on_path(hosting, monkeypatch, "exit 1\n")
    _host(hosting, "--no-tunnel")
    _host(hosting, "--resume", hosted_sessions(hosting / ".collab")[0].session_id)
    cfg = hosted_sessions(hosting / ".collab")[0]
    assert cfg.no_tunnel is False
    (hosting / "argv.txt").unlink(missing_ok=True)

    proc, up = _revive_like_the_daemon(hosting)
    try:
        assert up
        assert (hosting / "argv.txt").exists(), "a published session lost its tunnel"
    finally:
        stop_session(HubConfig.load(cfg.session_id, cfg.home) or cfg)
        with contextlib.suppress(Exception):
            proc.wait(timeout=10)


def test_the_no_tunnel_variable_alone_is_recorded_like_the_flag(hosting, monkeypatch):
    """README: COLLAB_NO_TUNNEL=1 is «same as `collab host --no-tunnel`». It
    was not recorded, so a daemon restarted from another shell revived that
    hub with a tunnel (adversarial review of #159, mutant M4)."""
    from collab.server.session import hosted_sessions

    _fake_ngrok_on_path(hosting, monkeypatch, "exit 1\n")
    monkeypatch.setenv("COLLAB_NO_TUNNEL", "1")
    _host(hosting)
    assert hosted_sessions(hosting / ".collab")[0].no_tunnel is True


# ── R11d-2: a session on the shared proxy ────────────────────────────────────
#
# Real hubs and a real proxy, started the way `collab host` starts them; only
# ngrok is a fake on PATH. The proxy runs `--no-tunnel` with a loopback address
# standing in for its public one wherever these tests are not about ngrok.


def _orphan() -> int:
    """A process that is nobody's child here — as a real ngrok or listener is
    not — so its death is seen by its stamp and never left as our zombie."""
    import subprocess

    return int(subprocess.run(["sh", "-c", "sleep 120 >/dev/null 2>&1 & echo $!"],
                              capture_output=True, text=True, check=True).stdout)


def _a_proxy_without_ngrok(root):
    """A real `collab.proxy_main`, serving `http://127.0.0.1:<port>` as its
    public address. Returned with that address; the caller stops it."""
    import subprocess
    import sys

    from collab import proxy
    from collab.server.tunnel import free_port

    port = free_port()
    env = {**os.environ,
           "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
    proc = subprocess.Popen(
        [sys.executable, "-m", "collab.proxy_main", "--no-tunnel",
         "--port", str(port), "--idle-exit", "120"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL, env=env)
    deadline = time.monotonic() + 15
    # UNTIL ITS SECOND SAVE, which records the descriptors: it saves its whole state twice as it starts, and the
    # address written here between the two was gone again. The hub then came up with none (1 run of 14, on a busy core).
    while (seen := proxy.ProxyState.load()).pid != proc.pid or not seen.descriptors:
        assert time.monotonic() < deadline, "the proxy never recorded itself"
        assert proc.poll() is None, "the proxy exited"
        time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    state = proxy.ProxyState.load()
    state.public_url = base
    state.save()
    return proc, base


def _stop_the_proxy_it_recorded():
    """The proxy a hub started is nobody's child here: stopped by the pid AND
    start time it recorded, never by name."""
    import signal

    from collab import proxy
    from collab.client import exclusive

    state = proxy.ProxyState.load()
    stamp = exclusive.decode(state.stamp)
    if stamp and stamp.pid == state.pid and stamp.alive():
        os.kill(state.pid, signal.SIGTERM)
        deadline = time.monotonic() + 10
        while stamp.alive() and time.monotonic() < deadline:
            time.sleep(0.05)


def test_a_proxy_mode_hub_revived_by_its_daemon_reattaches_and_starts_no_ngrok(
        hosting, monkeypatch):
    """`--tunnel proxy` lives in hub.json, and the hub the daemon revives reads
    only that: with the machine setting OFF, a revived hub that forgot the
    mode would start its own ngrok — and take the domain from the proxy."""
    from collab.server.session import HubConfig, hosted_sessions, stop_session

    config.set_proxy_mode("off")
    _fake_ngrok_on_path(hosting, monkeypatch, "exit 1\n")
    shared, base = _a_proxy_without_ngrok(hosting)
    try:
        _host(hosting, "--tunnel", "proxy")
        cfg = hosted_sessions(hosting / ".collab")[0]
        assert cfg.tunnel_mode == "proxy"
        assert not (hosting / "argv.txt").exists()

        proc, up = _revive_like_the_daemon(hosting)
        try:
            assert up, "the revived hub did not come up"
            latest = HubConfig.load(cfg.session_id, cfg.home)
            assert latest.tunnel == "proxy"
            assert latest.public_url == f"{base}/s/{cfg.session_id}"
            assert latest.tunnel_pid == 0
            assert not (hosting / "argv.txt").exists(), "the revived hub started ngrok"
        finally:
            stop_session(HubConfig.load(cfg.session_id, cfg.home) or cfg)
            with contextlib.suppress(Exception):
                proc.wait(timeout=10)
    finally:
        shared.terminate()
        shared.wait(timeout=10)


def test_kill_all_stops_the_hubs_and_leaves_the_shared_proxy_serving(
        hosting, monkeypatch):
    """The proxy serves every session on the machine and no hub owns it
    (`SharedProxy.own_pid` is 0). `collab kill --all` in one workspace must
    withdraw only its own sessions: stopping the proxy would take every other
    workspace's guests with it."""
    from collab import proxy
    from collab.cli import main
    from collab.server.session import HubConfig, hosted_sessions

    _fake_ngrok_on_path(hosting, monkeypatch, "exit 1\n")
    shared, base = _a_proxy_without_ngrok(hosting)
    try:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(["host", "--no-daemon", "--no-update-check", "--name", "alice",
                         "--tunnel", "proxy"])
        print(f"collab host --tunnel proxy: {_told(code, out)}")
        cfg = hosted_sessions(hosting / ".collab")[0]
        assert HubConfig.load(cfg.session_id, cfg.home).tunnel == "proxy"
        assert _hubs_of(hosting / ".collab")

        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(["kill", "--all"])
            assert code == 0, _told(code, out)
        deadline = time.monotonic() + 15
        while _hubs_of(hosting / ".collab") and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not _hubs_of(hosting / ".collab"), "kill --all left a hub"

        assert shared.poll() is None, "kill --all stopped the shared proxy"
        state = proxy.ProxyState.load()
        assert state.pid == shared.pid and state.public_url == base
        assert not (hosting / "argv.txt").exists()
    finally:
        shared.terminate()
        shared.wait(timeout=10)


def test_moving_onto_the_proxy_releases_the_sessions_own_tunnel_first(
        hosting, monkeypatch):
    """THE CUTOVER, IN ORDER. A session's own ngrok holds its reserved domain,
    the account's one endpoint; a proxy whose ngrok starts while that one is
    still up is refused with ERR_NGROK_334 and the session is public nowhere.
    `collab host --resume <id> --tunnel proxy --primary` must stop the old
    tunnel, see it gone, and only then let the proxy take the same domain —
    and make this session the one bare-domain links reach."""
    import signal
    import subprocess

    from collab import proxy
    from collab.client import exclusive
    from collab.server.session import HubConfig, hosted_sessions

    _host(hosting, "--no-tunnel", "--domain", "live.ngrok.app")
    cfg = hosted_sessions(hosting / ".collab")[0]

    # The session's own ngrok, still holding the domain: a process that is
    # nobody's child here (as a real one is not), recorded by stamp.
    held = int(subprocess.run(
        ["sh", "-c", "sleep 120 >/dev/null 2>&1 & echo $!"],
        capture_output=True, text=True, check=True).stdout)
    cfg = HubConfig.load(cfg.session_id, cfg.home)
    cfg.tunnel = "ngrok"
    cfg.record_tunnel(held)
    cfg.save()
    old = exclusive.stamp_for(held)
    assert old.alive()

    # The proxy's ngrok says whether the old one was still up when it started.
    _fake_ngrok_on_path(hosting, monkeypatch,
                        f"kill -0 {held} 2>/dev/null && echo held >> "
                        f"'{hosting}/clash.txt'\nexit 1\n")
    try:
        out = _host(hosting, "--resume", cfg.session_id, "--tunnel", "proxy",
                    "--primary")
        assert not old.alive(), "the session's own tunnel was left running"
        assert (hosting / "argv.txt").exists(), "the proxy never started ngrok:\n" + out
        assert not (hosting / "clash.txt").exists(), (
            "the proxy's ngrok started while the session's own still held the domain")
        assert _domains(hosting) == ["live.ngrok.app"]
        assert proxy.ProxyState.load().primary == cfg.session_id
        saved = HubConfig.load(cfg.session_id, cfg.home)
        assert saved.tunnel_mode == "proxy" and saved.proxy_primary is True
    finally:
        _stop_the_proxy_it_recorded()
        if old.alive():
            os.kill(held, signal.SIGKILL)


def test_primary_is_refused_with_a_per_session_tunnel(hosting, monkeypatch, capsys):
    """`--primary` is the shared proxy's notion; with `--tunnel own` or
    `--no-tunnel` it would be recorded and silently mean nothing."""
    from collab.cli import main
    from collab.server.session import hosted_sessions

    for extra in (["--tunnel", "own"], ["--no-tunnel"]):
        assert main(["host", "--no-daemon", "--no-update-check", "--primary",
                     *extra]) == 2
    assert "--primary" in capsys.readouterr().err
    assert not hosted_sessions(hosting / ".collab")


def test_moving_a_running_kept_session_leaves_one_hub_on_the_proxy(
        hosting, monkeypatch):
    """M1's real state: the session's hub is UP, kept (`--keep`), and its own
    ngrok holds the domain. The move must not be refused by the ownership
    checks ahead of it, must see the old hub and its ngrok both gone before
    the proxy's ngrok starts, and must leave exactly one hub for the session."""
    import signal
    import subprocess

    from collab import proxy
    from collab.cli import main
    from collab.client import exclusive
    from collab.server.session import (HubConfig, hosted_sessions, stop_session,
                                       update_fields)

    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(["host", "--no-daemon", "--no-update-check", "--name", "alice",
                     "--no-tunnel", "--keep", "--domain", "live.ngrok.app"])
        assert code == 0, _told(code, out)
    cfg = hosted_sessions(hosting / ".collab")[0]
    old_hub = cfg.hub_stamp()
    assert old_hub.alive()
    held = _orphan()
    old_tunnel = exclusive.stamp_for(held)
    update_fields(cfg.dir, tunnel="ngrok", tunnel_pid=held,
                  tunnel_stamp=old_tunnel.encode())
    # The session's listener, which is what revives a dead hub: it must be
    # the FIRST thing stopped (review of #163).
    listening = _orphan()
    (cfg.dir / "daemon.pid").write_text(exclusive.stamp(listening))
    listener = exclusive.stamp_for(listening)
    signalled = []
    real_kill = os.kill

    def kill(pid, sig):
        if sig:                              # 0 is a question, not an act
            signalled.append(pid)
        return real_kill(pid, sig)

    monkeypatch.setattr(os, "kill", kill)

    _fake_ngrok_on_path(
        hosting, monkeypatch,
        f"for p in {old_hub.pid} {held} {listening}; do kill -0 $p 2>/dev/null && "
        f"echo $p >> '{hosting}/clash.txt'; done\nexit 1\n")
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(["host", "--no-daemon", "--no-update-check", "--name", "alice",
                         "--resume", cfg.session_id, "--tunnel", "proxy",
                         "--primary", "--keep"])
        assert code == 0, _told(code, out)
        assert not old_hub.alive() and not old_tunnel.alive() and not listener.alive()
        assert signalled[0] == listening, f"stopped in the order {signalled}"
        assert (hosting / "argv.txt").exists(), out.getvalue()
        assert not (hosting / "clash.txt").exists(), (
            "the proxy's ngrok started while the old hub or its ngrok was up")
        assert _domains(hosting) == ["live.ngrok.app"]
        hubs = _hubs_of(hosting / ".collab")
        assert len(hubs) == 1, f"{len(hubs)} hubs for one session"
        latest = HubConfig.load(cfg.session_id, cfg.home)
        assert hubs == [latest.pid] and latest.tunnel == "proxy"
        assert proxy.ProxyState.load().primary == cfg.session_id
    finally:
        latest = HubConfig.load(cfg.session_id, cfg.home)
        if latest is not None:
            stop_session(latest)
        _stop_the_proxy_it_recorded()
        for stamp in (old_tunnel, listener):
            if stamp.alive():
                real_kill(stamp.pid, signal.SIGKILL)


def test_a_session_asking_for_a_held_primary_is_told_and_does_not_get_it(
        hosting, monkeypatch):
    """End to end against a live proxy: the primary reaches its session at the
    bare domain, and a second session's `--primary` is refused out loud —
    `collab host` names the holder rather than leaving it to hub.log."""
    import httpx

    from collab import proxy

    _fake_ngrok_on_path(hosting, monkeypatch, "exit 1\n")
    shared, base = _a_proxy_without_ngrok(hosting)
    try:
        assert proxy.claim_primary("s_already") == "s_already"
        said = _host(hosting, "--tunnel", "proxy", "--primary", "--fresh")
        assert "primary session is s_already" in said
        assert proxy.ProxyState.load().primary == "s_already"
        # The refused claim is not kept with the session: kept, every revive
        # retried it and the slot passed silently once s_already was purged.
        from collab.server.session import hosted_sessions
        mine = hosted_sessions(hosting / ".collab")[0]
        assert mine.proxy_primary is False
    finally:
        shared.terminate()
        shared.wait(timeout=10)

    # And the converse on a fresh registry: the session that asked first is
    # the one the bare domain serves.
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(hosting / "peers2"))
    shared, base = _a_proxy_without_ngrok(hosting)
    from collab.cli import main
    from collab.server.session import HubConfig, hosted_sessions, stop_session
    try:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(["host", "--no-daemon", "--no-update-check", "--name", "bob",
                         "--tunnel", "proxy", "--primary", "--fresh"])
            assert code == 0, _told(code, out)
        mine = HubConfig.load(proxy.ProxyState.load().primary,
                              hosted_sessions(hosting / ".collab")[0].home)
        assert mine is not None
        deadline = time.monotonic() + 10
        while True:
            got = httpx.get(base + "/ext/collab/v1/health", timeout=1)
            if got.status_code == 200 or time.monotonic() > deadline:
                break
            time.sleep(0.1)
        assert got.json()["session_id"] == mine.session_id
    finally:
        for cfg in hosted_sessions(hosting / ".collab"):
            stop_session(HubConfig.load(cfg.session_id, cfg.home) or cfg)
        shared.terminate()
        shared.wait(timeout=10)


def test_a_hub_revived_in_the_middle_of_the_move_stops_the_move(hosting, monkeypatch):
    """The listener revives a dead hub. Had one been revived between the old
    hub's stop and the proxy's start, it was a second hub on the session, and
    its proxy hit ERR_NGROK_334 (review of #163). The cutover requires that
    hub.json still names the hub it stopped, and otherwise starts nothing."""
    import subprocess
    import sys

    from collab import proxy
    from collab.cli import main
    from collab.server import session as session_module
    from collab.server.session import HubConfig, hosted_sessions, stop_session

    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(["host", "--no-daemon", "--no-update-check", "--name", "alice",
                     "--no-tunnel", "--keep"])
        assert code == 0, _told(code, out)
    cfg = hosted_sessions(hosting / ".collab")[0]
    old_hub = cfg.hub_stamp()
    _fake_ngrok_on_path(hosting, monkeypatch, "exit 1\n")
    real_stop = session_module.stop_session
    revived = []

    def stop_then_revive(previous, **kw):
        result = real_stop(previous, **kw)
        deadline = time.monotonic() + 15
        while old_hub.alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        revived.append(subprocess.Popen(
            [sys.executable, "-m", "collab.hub_main", previous.session_id],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, start_new_session=True,
            env={**os.environ, "COLLAB_HOME": previous.home}))
        while (HubConfig.load(previous.session_id, previous.home).pid != revived[0].pid
               and time.monotonic() < deadline):
            time.sleep(0.05)
        return result

    monkeypatch.setattr(session_module, "stop_session", stop_then_revive)
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(["host", "--no-daemon", "--no-update-check", "--name", "alice",
                         "--resume", cfg.session_id, "--tunnel", "proxy", "--primary"])
        assert code == 1, _told(code, out)
        assert "while it was being moved" in out.getvalue()
        assert f"pid {revived[0].pid}" in out.getvalue()
        assert not (hosting / "argv.txt").exists(), "a proxy was started beside it"
        assert proxy.ProxyState.load().pid == 0
    finally:
        monkeypatch.setattr(session_module, "stop_session", real_stop)
        for child in revived:
            child.terminate()
            child.wait(timeout=10)
        latest = HubConfig.load(cfg.session_id, cfg.home)
        if latest is not None:
            stop_session(latest)


def test_moving_a_session_whose_hub_has_no_tunnel_leaves_one_hub(hosting, monkeypatch):
    """The cutover stops ANY live hub of the session, whatever its tunnel: a
    hub with tunnel `none` (or `proxy`) used to be left running, and the move
    put a second hub on the session beside it (review of #163)."""
    from collab.cli import main
    from collab.server.session import HubConfig, hosted_sessions, stop_session

    _fake_ngrok_on_path(hosting, monkeypatch, "exit 1\n")
    shared, base = _a_proxy_without_ngrok(hosting)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(["host", "--no-daemon", "--no-update-check", "--name", "alice",
                         "--no-tunnel", "--keep"])
            assert code == 0, _told(code, out)
        cfg = hosted_sessions(hosting / ".collab")[0]
        assert HubConfig.load(cfg.session_id, cfg.home).tunnel == "none"
        old_hub = cfg.hub_stamp()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(["host", "--no-daemon", "--no-update-check", "--name", "alice",
                         "--resume", cfg.session_id, "--tunnel", "proxy"])
            assert code == 0, _told(code, out)
        assert not old_hub.alive()
        latest = HubConfig.load(cfg.session_id, cfg.home)
        assert _hubs_of(hosting / ".collab") == [latest.pid]
        assert latest.tunnel == "proxy" and latest.public_url == f"{base}/s/{cfg.session_id}"
    finally:
        for each in hosted_sessions(hosting / ".collab"):
            stop_session(HubConfig.load(each.session_id, each.home) or each)
        shared.terminate()
        shared.wait(timeout=10)


def test_purging_the_primary_session_frees_the_bare_route_and_stopping_does_not(
        hosting, monkeypatch):
    """The strict rule keeps a primary through every stop: its guests' links
    come back with it. A PURGED session never comes back, so `kill --purge`
    is the one thing that releases its slot (review of #163)."""
    from collab import proxy
    from collab.cli import main
    from collab.server.session import hosted_sessions

    _host(hosting, "--no-tunnel")
    sid = hosted_sessions(hosting / ".collab")[0].session_id
    assert proxy.claim_primary(sid) == sid
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(["kill", "--all"])
        assert code == 0, _told(code, out)
    assert proxy.ProxyState.load().primary == sid, "a plain stop released it"
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(["kill", "--all", "--purge", "--yes"])
        assert code == 0, _told(code, out)
    assert proxy.ProxyState.load().primary == ""


def test_a_session_kept_local_is_a_404_through_the_running_proxy_even_revived(
        hosting, monkeypatch):
    """Decided for #163: a session its host kept local has NO public path,
    token or not. The proxy routed every loopback host on the machine; it now
    reads each session's own record and skips `no_tunnel` ones — and a hub the
    daemon revives keeps that record, so it stays out. A published session on
    the same proxy answers, so the 404 is not the proxy being down."""
    import httpx

    from collab.cli import main
    from collab.server.session import HubConfig, hosted_sessions, stop_session

    _fake_ngrok_on_path(hosting, monkeypatch, "exit 1\n")
    shared, base = _a_proxy_without_ngrok(hosting)
    out = io.StringIO()
    revived = None

    def status(sid):
        deadline = time.monotonic() + 5
        got = 0
        while time.monotonic() < deadline:
            got = httpx.get(f"{base}/s/{sid}/ext/collab/v1/health", timeout=2).status_code
            if got == 200:
                break
            time.sleep(0.2)                  # the route table is cached for 1 s
        return got

    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            # WHAT THE COMMAND SAID, when it fails. This start failed once in a full
            # run on a loaded machine (2026-12-22) and six times of six not alone, and
            # its words were in `out`, shown to nobody: the failure could not be read.
            code = main(["host", "--no-daemon", "--no-update-check", "--name", "alice",
                         "--no-tunnel"])
            assert code == 0, _told(code, out)
            local = hosted_sessions(hosting / ".collab")[0]
            code = main(["host", "--no-daemon", "--no-update-check", "--name", "bob",
                         "--tunnel", "proxy", "--fresh"])
            assert code == 0, _told(code, out)
        public = next(c for c in hosted_sessions(hosting / ".collab")
                      if c.session_id != local.session_id)
        assert status(public.session_id) == 200
        assert status(local.session_id) == 404

        stop_session(HubConfig.load(local.session_id, local.home))
        revived, up = _revive_like_the_daemon_one(hosting, local)
        assert up
        assert status(local.session_id) == 404, "a revived local-only hub was routed"
    finally:
        if revived is not None:
            revived.terminate()
            revived.wait(timeout=10)
        for each in hosted_sessions(hosting / ".collab"):
            stop_session(HubConfig.load(each.session_id, each.home) or each)
        shared.terminate()
        shared.wait(timeout=10)


def _revive_like_the_daemon_one(root, cfg):
    """`_revive_like_the_daemon` for one named session among several, with the
    daemon's environment (no COLLAB_NO_TUNNEL)."""
    import subprocess
    import sys

    from collab.server.session import HubConfig

    deadline = time.monotonic() + 15
    while cfg.hub_stamp().alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    env = {k: v for k, v in os.environ.items() if k != "COLLAB_NO_TUNNEL"}
    env["COLLAB_HOME"] = cfg.home
    proc = subprocess.Popen([sys.executable, "-m", "collab.hub_main", cfg.session_id],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, start_new_session=True, env=env)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        latest = HubConfig.load(cfg.session_id, cfg.home)
        if latest and latest.pid == proc.pid:
            time.sleep(1.5)                  # let it announce, and the cache turn
            return proc, True
        time.sleep(0.1)
    return proc, False
