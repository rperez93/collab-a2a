"""`collab logs report` and `collab logs export` are wired to read FILES, and only files.

The modules behind them are held by their own tests. What is held here is the
command line in front of them: that a path is read with no session anywhere,
that `--since` is a duration or a refusal, and that the old `collab logs` is
neither changed nor quietly handed flags it does not read.
"""

from __future__ import annotations

import json

import pytest

from collab import cli


def _trace(directory):
    directory.mkdir(parents=True)
    record = {"v": 2, "ts": 1_700_000_000.0, "lseq": 1, "mach": "m_" + "a" * 8, "inst": "i_" + "b" * 8,
              "proc": "daemon", "event": "op.received", "op": "op_" + "c" * 32, "dur_ms": 12}
    (directory / "trace-2026-12-17.jsonl").write_text(json.dumps(record) + "\n")
    return directory


def _run(argv):
    args = cli.build_parser().parse_args(argv)
    return args.func(args)


@pytest.fixture
def nowhere(tmp_path, monkeypatch):
    """A directory with no session, and a home with none either."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("COLLAB_HOME", raising=False)
    monkeypatch.setattr(cli, "_optional_profile", lambda args: None)
    return tmp_path


def test_a_report_of_named_files_needs_no_session(nowhere, capsys):
    """The hour after a failure the session may be gone; the files are what is left."""
    assert _run(["logs", "report", str(nowhere / "elsewhere")]) == 0
    assert capsys.readouterr().out.strip()


def test_an_export_is_written_where_it_was_asked(nowhere, capsys):
    out = nowhere / "export.jsonl"
    assert _run(["logs", "export", str(nowhere / "elsewhere"), "-o", str(out)]) == 0
    first = json.loads(out.read_text().splitlines()[0])
    assert first["collab_export"] == 1 and "coverage" in first


def test_no_path_and_no_session_says_what_to_name(nowhere, capsys):
    assert _run(["logs", "report"]) == 1
    assert "name the diagnostics directory" in capsys.readouterr().out


@pytest.mark.parametrize("text,seconds", [("90s", 90), ("30m", 1800), ("2h", 7200), ("1d", 86400), ("45", 45)])
def test_since_is_a_duration(text, seconds):
    assert cli._duration_seconds(text) == seconds


@pytest.mark.parametrize("text", ["", "h", "two hours", "-5m", "0", "nan", "inf", "1w"])
def test_since_that_is_not_a_duration_is_refused_and_nothing_is_read(text, nowhere, capsys, monkeypatch):
    from collab import log_report
    monkeypatch.setattr(log_report, "run", lambda *a, **k: pytest.fail("read despite a bad --since"))
    assert _run(["logs", "report", str(nowhere), f"--since={text}"]) == 2


def test_the_plain_command_does_not_swallow_flags_it_does_not_read(nowhere, capsys):
    """`collab logs --since 2h` printing the usual tail would look like an answer."""
    assert _run(["logs", "--since", "2h"]) == 2
    assert "collab logs report" in capsys.readouterr().out


def test_with_no_path_the_stations_records_are_read_beside_the_sessions(tmp_path, monkeypatch):
    """The station's half of a launch is what says how it ended; without it every launch looks unfinished."""
    from collab import log_report
    from collab.client import station_ipc
    session, station = tmp_path / "session", tmp_path / "station"
    session.mkdir()
    station.mkdir()
    profile = type("P", (), {"dir": session, "session_id": "s_1"})()
    monkeypatch.setattr(cli, "_optional_profile", lambda args: profile)
    monkeypatch.setattr(cli, "DaemonPaths", lambda directory: type("D", (), {"root": directory})())
    monkeypatch.setattr(station_ipc, "station_dir", lambda session_id, create=True: station)
    read = []
    monkeypatch.setattr(log_report, "run", lambda paths, **kw: read.extend(paths) or 0)
    assert _run(["logs", "report"]) == 0
    assert read == [str(session), str(station)]
    # A session with no station on this machine reads its own records and invents no directory.
    read.clear()
    absent = tmp_path / "no-station"
    monkeypatch.setattr(station_ipc, "station_dir", lambda session_id, create=True: absent)
    assert _run(["logs", "report"]) == 0
    assert read == [str(session)] and not absent.exists()

