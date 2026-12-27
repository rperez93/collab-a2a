"""`collab feedback`: a structured mark, the person's own words apart, a draft that sends nothing.

Plan 4.12 «Feedback where it happens», row G7.4, scenario 17. The faults:
free text landing in the diagnostic trace or an operation; a secret in the
trace files reaching the draft; a secret in the person's own note shared
without a second look; a mark attached to an event the viewer may not see;
a draft that posts.
"""
from __future__ import annotations

import json
import stat
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import feedback_cli as F

LEAKED = ["abc-123.ngrok-free.app", "api.openai.com", "10.1.2.3:8080", "alice.smith", "pwd=hunter2",
          "wJalrXUtnFEMI+K7MDENG+bPxRfiCYEXAMPLEKEY", "sk-live-4f9a8b7c6d5e4f3a2b1c"]


def _trace(directory: Path, rows):
    (directory / "diagnostics").mkdir(parents=True, exist_ok=True)
    with open(directory / "diagnostics" / "2026-12-17.jsonl", "a") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


def _v2(lseq, ts, **fields):
    return {"v": 2, "ts": ts, "proc": "station", "pid": 1, "inst": "i_a1b2c3d4", "build": "2.9.0",
            "mach": "m_b7b7b7b7", "lseq": lseq, "event": "launch.started", "op": "op_7f3a9c21", **fields}


def test_the_mark_is_structured_and_the_note_lives_in_its_own_private_file(tmp_path):
    """The marks file holds a kind and a seq; the words are in notes/<id>.json, mode 0600."""
    entry = F.record(tmp_path, "slow", seq=1902, note="felt stuck with no explanation", expected="under 30 s")
    marks = (tmp_path / "feedback" / "marks.jsonl").read_text()
    assert "felt stuck" not in marks and "under 30 s" not in marks
    assert json.loads(marks)["target"] == {"seq": 1902} and json.loads(marks)["op"] is None
    note = tmp_path / "feedback" / "notes" / f"{entry['id']}.json"
    assert stat.S_IMODE(note.stat().st_mode) == 0o600
    assert F.note_of(tmp_path, entry["id"]) == {"note": "felt stuck with no explanation", "expected": "under 30 s"}
    assert not (tmp_path / "diagnostics").exists()          # nothing went to the trace


def test_a_missing_event_is_a_time_window_around_the_time_it_names(tmp_path):
    """«expected a reply from codex-1 around 10:40» → missed, 10:25–10:55 that day, the sentence as the note."""
    now = time.mktime((2026, 12, 17, 11, 0, 0, 0, 0, -1))
    start, end = F.window_from("expected a reply from codex-1 around 10:40", now)
    assert time.strftime("%H:%M", time.localtime(start)) == "10:25"
    assert time.strftime("%H:%M", time.localtime(end)) == "10:55"
    assert F.window_from("it never came", now) == (now - F.WINDOW_DEFAULT, now)
    args = SimpleNamespace(kind=None, missing="expected a reply from codex-1 around 10:40", expected="")
    said = []
    assert F.run(args, SimpleNamespace(dir=tmp_path), out=said.append) == 0
    entry = F.entries(tmp_path)[0]
    assert entry["kind"] == "missed" and "window" in entry["target"]
    assert F.note_of(tmp_path, entry["id"])["note"].startswith("expected a reply")


def _typed(tmp_path, monkeypatch, capsys, *argv):
    """(status, what it printed) of `collab feedback …`, by the command's own parser."""
    from collab import cli
    monkeypatch.setattr(cli, "_require_profile", lambda args: SimpleNamespace(dir=tmp_path))
    status = cli.main(["feedback", *argv])
    said = capsys.readouterr()
    return status, said.out + said.err


@pytest.mark.parametrize("argv", [("slow", "the list felt stuck", "--seq", "7"), ("slow", "the list felt stuck", "--last"),
                                  ("missed", "the list felt stuck", "--missing", "a reply around 10:40"), ("draft", "the list felt stuck"),
                                  ("list", "the list felt stuck")])
def test_words_without_their_option_are_refused_and_not_dropped(tmp_path, monkeypatch, capsys, argv):
    """`collab feedback slow "the list felt stuck" --last` recorded the mark without the words, said «your note stays in its own
    file» and ended with 0: they went into the place of `remove`'s id, which nothing else reads."""
    status, said = _typed(tmp_path, monkeypatch, capsys, *argv)
    assert status == 2 and "the list felt stuck" in said and "Nothing was recorded" in said
    assert ("--note 'the list felt stuck'" in said) == (argv[0] in F.KINDS)
    assert F.entries(tmp_path) == []


def test_a_note_is_spoken_of_only_where_there_is_one(tmp_path, monkeypatch, capsys):
    """A mark without a word was told «your note stays in its own file» as well, so that sentence proved nothing."""
    status, said = _typed(tmp_path, monkeypatch, capsys, "slow", "--seq", "7")
    assert status == 0 and "recorded slow" in said and "your note" not in said
    status, said = _typed(tmp_path, monkeypatch, capsys, "slow", "--seq", "7", "--note", "felt stuck")
    assert status == 0 and "your note stays in its own file" in said
    assert F.note_of(tmp_path, F.entries(tmp_path)[-1]["id"])["note"] == "felt stuck"


def test_a_note_beside_what_was_missing_is_kept_with_it(tmp_path, monkeypatch, capsys):
    """`--missing TEXT` is itself the note, and a `--note` beside it was dropped without a word."""
    status, _said = _typed(tmp_path, monkeypatch, capsys, "--missing", "a reply around 10:40", "--note", "twice this week")
    assert status == 0
    assert F.note_of(tmp_path, F.entries(tmp_path)[0]["id"])["note"].split() == "a reply around 10:40 twice this week".split()


def test_the_draft_carries_allowlisted_records_and_never_a_trace_secret(tmp_path):
    """Records around the mark pass the export's closed vocabularies; the probes stay home."""
    now = time.time()
    _trace(tmp_path, [_v2(1, now - 60, reason="profile:codex", dur_ms=2840, outcome="ok")]
           + [_v2(i, now - 30, reason=probe, trigger=probe, kind=probe) for i, probe in enumerate(LEAKED, 2)])
    F.record(tmp_path, "slow", window=(now - 120, now), note="took ages")
    text = F.draft(tmp_path, version="2.9.0")
    assert text.startswith("# Issue draft · collab 2.9.0 · NOT SENT · review before sharing")
    assert "Feedback: SLOW on window" in text and "Note (yours, free text): «took ages»" in text
    assert '"reason": "profile:codex"' in text
    for probe in LEAKED:
        assert probe not in text, probe
    assert "value(s) replaced or removed" in text


def test_a_secret_in_the_persons_own_note_is_shown_to_them_and_flagged(tmp_path):
    """Their words are theirs – kept as written – but the preview says what to look at."""
    entry = F.record(tmp_path, "incorrect", seq=7,
                     note="see https://abc-123.ngrok-free.app and token sk-live-4f9a8b7c6d5e4f3a2b1c, "
                          "mail alice@example.com, pwd=hunter2, /home/alice/notes")
    text = F.draft(tmp_path, version="2.9.0")
    assert "sk-live-4f9a8b7c6d5e4f3a2b1c" in text                  # shown to its author, unaltered
    for label in ("a URL or host name", "something shaped like a key or token", "an e-mail address",
                  "a password", "a home path"):
        assert f"{entry['id']}: {label}" in text, label


def test_remove_takes_the_mark_and_its_note(tmp_path):
    entry = F.record(tmp_path, "redundant", seq=3, note="said twice")
    assert F.remove(tmp_path, entry["id"])
    assert F.entries(tmp_path) == [] and F.note_of(tmp_path, entry["id"]) == {}
    assert not F.remove(tmp_path, entry["id"])


def test_marks_and_notes_are_bounded(tmp_path, monkeypatch):
    """The oldest marks go first past MAX_MARKS; a note is a paragraph, not a log."""
    monkeypatch.setattr(F, "MAX_MARKS", 20)
    for i in range(30):
        F.record(tmp_path, "helpful", seq=i)
    seqs = [e["target"]["seq"] for e in F.entries(tmp_path)]
    assert seqs == list(range(10, 30))
    entry = F.record(tmp_path, "slow", seq=99, note="x" * 10_000)
    assert len(F.note_of(tmp_path, entry["id"])["note"]) == F.MAX_NOTE


def test_a_bad_kind_or_target_is_refused(tmp_path):
    for call in (lambda: F.record(tmp_path, "angry", seq=1),
                 lambda: F.record(tmp_path, "slow"),
                 lambda: F.record(tmp_path, "slow", seq=1, window=(0, 1)),
                 lambda: F.record(tmp_path, "slow", seq=-4)):
        with pytest.raises(ValueError):
            call()
    assert F.entries(tmp_path) == []


def test_the_draft_command_writes_a_file_and_sends_nothing(tmp_path):
    F.record(tmp_path, "slow", seq=5)
    said = []
    out = tmp_path / "draft.md"
    assert F.run(SimpleNamespace(kind="draft", output=str(out)), SimpleNamespace(dir=tmp_path), out=said.append) == 0
    assert "nothing has been sent" in said[0] and out.read_text().startswith("# Issue draft")
    assert F.issue_section(SimpleNamespace(dir=tmp_path / "empty")) == ""


def test_the_dashboard_bang_key_marks_the_newest_event_the_viewer_may_see(tmp_path, monkeypatch):
    """`!slow felt stuck` Enter: one mark on the newest VISIBLE event; a DM between others is skipped."""
    from collab.client import tui as T
    from collab.protocol import KIND_CHAT, Envelope
    from test_the_dashboard_answers_the_five_questions import FakeModel
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr(T, "_LAYOUT_BACKEND", [""])
    events = [Envelope(seq=10, ts="2026-12-17T10:00:00+00:00", kind=KIND_CHAT, sender="friday",
                       sender_id="p_friday", room="general", text="hello"),
              Envelope(seq=11, ts="2026-12-17T10:00:01+00:00", kind=KIND_CHAT, sender="codex-1",
                       sender_id="p_codex", to="friday", to_id="p_friday", room=None, text="private")]
    model = FakeModel(tmp_path / "me", events=events)
    viewer = T.Tui(model, view="dashboard")
    viewer.dash.local_machine = ""
    viewer.handle(ord("!"))
    for ch in "slow felt stuck":
        assert viewer.handle(ord(ch)) is True
    viewer.handle(10)
    marks = F.entries(model.profile.dir)
    assert [m["target"] for m in marks] == [{"seq": 10}] and marks[0]["kind"] == "slow"
    assert F.note_of(model.profile.dir, marks[0]["id"])["note"] == "felt stuck"
    assert "recorded slow on seq 10" in viewer.dash.notice


def test_a_mark_on_an_operation_event_carries_that_operations_whole_linked_thread(tmp_path):
    """G7.2's records: everything naming the op – or naming it as parent – on every machine, any time."""
    from collab.protocol import KIND_OP, Envelope
    op, child, other = "op_7f3a9c21", "op_84210000", "op_99990000"
    event = Envelope(seq=1902, ts="2026-12-17T10:00:00+00:00", kind=KIND_OP, sender="me",
                     body={"op": {"op_id": op, "kind": "launch.request"}})
    assert F.op_of(event) == op and F.op_of(Envelope(seq=1, kind="chat", text="x")) is None
    long_ago = time.time() - 6 * 3600                         # far outside any window
    _trace(tmp_path, [_v2(1, long_ago, op=op, outcome="ok"), _v2(2, long_ago, op=child, parent=op),
                      _v2(3, long_ago, op=other)])
    entry = F.record(tmp_path, "slow", seq=1902, op=op)
    records, _ = F.attach_records(entry, [tmp_path])
    assert [r["op"] for r in records] == [op, child]
    text = F.draft(tmp_path, version="2.9.0")
    assert op in text and child in text and other not in text


def test_a_forged_op_is_not_recorded(tmp_path):
    entry = F.record(tmp_path, "slow", seq=3, op="../../etc/passwd")
    assert entry["op"] is None
