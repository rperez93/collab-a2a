"""R3.5, the client half: a thread that has stopped getting anywhere is noticed by counting, not by reading.

`client/debate.scan` looks at one thread's messages and reports up to four
conditions. It calls no model and gives no verdict; these cases hold what it
notices, what it must NOT notice (a debate that is still bringing evidence),
and what a hostile thread costs it.
"""
from __future__ import annotations

import pytest

from collab.client import debate
from processor_time import least


def _thread(*lines, start=1000.0, gap=60.0, to=None):
    """(sender, text) pairs as the hub serves chat events, a minute apart."""
    out = []
    for n, (sender, text) in enumerate(lines):
        event = {"kind": "chat", "fromId": sender, "text": text, "seq": 10 + n,
                 "ts": start + n * gap, "thread": "t1"}
        if to:
            event["toId"] = to
        out.append(event)
    return out


def _conditions(messages, **kw):
    kw.setdefault("now", 1000.0 + 60.0 * len(messages))
    return {stall.condition: stall for stall in debate.scan("t1", messages, **kw)}


def test_the_plans_own_example_is_noticed_as_a_repeated_position():
    """Plan 4.4: «10:41 friday objection (3rd): refunds must stay in the old
    table … 10:42 claude-1 position unchanged; no new evidence». The same
    words again, with no pointer the thread had not seen."""
    found = _conditions(_thread(
        ("friday", "Refunds must stay in the old table; see the q3 report diff tr_88"),
        ("claude", "Moving them is faster and the report still passes"),
        ("friday", "Refunds must stay in the old table; see the q3 report diff tr_88"),
    ))
    assert debate.REPEATED in found
    assert found[debate.REPEATED].parties == ("claude", "friday")
    assert found[debate.REPEATED].seq == 12


def test_a_debate_that_keeps_bringing_evidence_is_left_alone():
    """«A threshold prompts a review rather than ending a productive debate.»
    Ten turns, each with a pointer the thread had not seen: nothing is found.
    The SAME pointer at every turn is not evidence arriving, and is."""
    productive = _thread(*[("a" if n % 2 == 0 else "b", f"run {n} changed totals, see tr_{n:02d}")
                           for n in range(10)])
    assert _conditions(productive) == {}
    circular = _thread(*[("a" if n % 2 == 0 else "b", f"as I said in turn {n}, see tr_01")
                         for n in range(10)])
    assert debate.EXCHANGES in _conditions(circular)


def test_the_exchange_count_starts_again_at_new_evidence():
    lines = [("a" if n % 2 == 0 else "b", f"my point number {n} stands as stated") for n in range(8)]
    assert debate.EXCHANGES in _conditions(_thread(*lines))
    # One new pointer in the middle: the count restarts there. Three messages
    # follow it – two changes of speaker – which is under the limit of six
    # and at a limit of two.
    lines[4] = ("a", "measured it: 14 totals change, commit 3fa9c1d")
    assert debate.EXCHANGES not in _conditions(_thread(*lines))
    assert debate.EXCHANGES in _conditions(_thread(*lines), exchange_limit=2)


def test_a_question_left_waiting_is_noticed_only_after_the_time_and_only_for_one_addressee():
    waiting = _thread(("a", "does the migration need the old index?"), ("b", "which index do you mean"),
                      ("a", "the one on refunds.created_at – is it still read?"))
    fresh = _conditions(waiting, now=1000.0 + 120 + 300)
    assert debate.UNANSWERED not in fresh
    late = _conditions(waiting, now=1000.0 + 120 + 600)
    assert late[debate.UNANSWERED].waiting_for == "b"
    # Three people in the thread and nobody named: nobody in particular is
    # owed an answer, so nobody is chased.
    crowd = waiting[:2] + _thread(("c", "I can check"), ("a", "anyone?"), start=1120.0)
    for n, event in enumerate(crowd):
        event["seq"] = 10 + n
    assert debate.UNANSWERED not in _conditions(crowd, now=99999.0)
    # …unless the message itself says whom it is for.
    crowd[-1]["toId"] = "c"
    assert _conditions(crowd, now=99999.0)[debate.UNANSWERED].waiting_for == "c"
    # Being addressed is not asking: a direct message always names somebody,
    # and a closing «thanks!» sent by name waits for nothing (review R8C-9).
    crowd[-1]["text"] = "thanks, that settles it"
    assert debate.UNANSWERED not in _conditions(crowd, now=99999.0)


def test_an_acknowledgement_loop_is_four_short_replies_and_not_two():
    polite = _thread(("a", "The fix is on the branch, commit 3fa9c1d"), ("b", "thanks"), ("a", "welcome"))
    assert debate.ACK_LOOPING not in _conditions(polite)
    loop = polite + _thread(("b", "ok"), ("a", "great"), ("b", "ack"), start=2000.0)
    for n, event in enumerate(loop):
        event["seq"] = 10 + n
    assert debate.ACK_LOOPING in _conditions(loop)
    # A short QUESTION is not an acknowledgement: it is waiting for an answer.
    loop[-1]["text"] = "sure?"
    assert debate.ACK_LOOPING not in _conditions(loop)


@pytest.mark.parametrize("text, expected", [
    ("fixed in 3fa9c1d", {"3fa9c1d"}),
    ("see https://example.test/pr/12 and #482", {"https://example.test/pr/12", "#482"}),
    ("test run tr_88 and decision d_12", {"tr_88", "d_12"}),
    ("deadbeef is a word and 1234567 a number", set()),      # letters only; digits only
    ("no, read_turn is wrong and so is my_var", set()),      # a name in code is not evidence
    ("see src/collab/cli.py:120 and tests/test_hub.py:7", {"src/collab/cli.py:120", "tests/test_hub.py:7"}),
    # A path as agents paste it, absolute more often than not; a test's result; output between fences.
    ("see /home/x/src/collab/wake.py", {"/home/x/src/collab/wake.py"}),
    ("it is in `/tmp/out/log.txt`, and ~/notes/plan.md.", {"/tmp/out/log.txt", "~/notes/plan.md"}),
    ("./src/a/b.py and src/a/c.py", {"./src/a/b.py", "src/a/c.py"}),
    ("12 passed, 1 failed", {"12 passed", "1 failed"}),
    ("```\nTypeError: x\n```", {"```\ntypeerror: x\n```"}),
    ("and/or, either/or, 24/7: no path", set()),
    ("no pointer here at all", set()),
    ("", set()),
])
def test_a_pointer_is_recognised_by_shape(text, expected):
    assert debate.pointers({"text": text}) == expected


def test_evidence_in_the_body_counts_and_junk_does_not_raise():
    assert debate.pointers({"text": 5, "body": {"evidence": [{"id": "E1"}, "junk", {"id": 7}]}}) == {"e1"}
    assert debate.pointers({}) == frozenset()
    junk = [None, "text", {"fromId": ""}, {"fromId": "a", "seq": True, "text": "x"},
            {"fromId": "a", "seq": "9"}, {"fromId": 7, "seq": 1}]
    assert debate.scan("t1", junk, now=0.0) == []
    one = [{"fromId": "a", "seq": 1, "text": "hello?", "ts": "not a time"}]
    assert debate.scan("t1", one, now=10**9) == []           # one speaker, unreadable time


def test_messages_are_read_in_seq_order_whatever_order_they_arrive_in():
    lines = _thread(*[("a" if n % 2 == 0 else "b", f"my point number {n} stands as stated")
                      for n in range(8)])
    want = debate.scan("t1", lines, now=5000.0)
    assert want and debate.scan("t1", list(reversed(lines)), now=5000.0) == want


def test_a_flooded_thread_costs_a_bounded_scan():
    """A peer can post megabytes into a thread it is in. Only the newest
    `WINDOW` messages and the first `TEXT_MAX` characters of each are looked
    at, and of older ones, to `REMEMBER`, the first `OLDER_TEXT_MAX` for
    pointers (a megabyte is never walked: the slice comes first).

    5,000 messages of 1 MiB each, 2027-01-02, the least of five: 31 to 37 ms
    on 3.13 and 47 to 59 on 3.10. On 2026-12-21, on a busy machine, it was
    14.9 to 16.4, and it is dearer since that evening: 24c54b67 remembers the
    pointers of 2,000 messages and not of 200, and 0ab70c1e reads the older
    ones at their start alone. The bound is five to ten times that. Over it:
    a text walked before it is cut (579 to 585 ms on 3.13, 487 to 648 on
    3.10), and every message read and not the newest: 323 to 346 and 444 to
    499, so on 3.13 by a tenth alone, and a faster machine may not see it."""
    big = "x" * (1 << 20)
    flood = [{"fromId": "a" if n % 2 else "b", "seq": n, "ts": 1000.0 + n,
              "text": f"{n} {big}"} for n in range(5000)]
    spent, found = least(lambda: debate.scan("t1", flood, now=1000.0 + 5000 + 10))   # the last message is ten seconds old
    assert {stall.condition for stall in found} == {debate.EXCHANGES}
    assert spent < 0.3, f"{spent * 1000:.0f} ms"


def test_a_flood_of_long_messages_with_pointers_stays_cheap():
    """Review R8C-9: 6,000 messages of 2,000 characters, 2,000 of them read in
    full for pointers, cost 0.49 s of CPU a scan – each such thread, at every
    pass. Only the newest 200 are read to their bound; the older ones to 256
    characters. 2027-01-02, the least of five: 41 to 48 ms on 3.13 and 69 to
    80 on 3.10. The older ones read in full again: 179 and 256, so on 3.13
    over the bound by a fifth alone, and a faster machine may not see it. It
    was so with the one call that was measured here before, too."""
    flood = [{"fromId": "a" if n % 2 else "b", "seq": n + 1, "ts": 1000.0 + n,
              "text": ("word " * 380) + f"see tr_{n % 7}"} for n in range(6000)]
    spent, _ = least(lambda: debate.scan("t1", flood, now=1000.0 + 6000 + 10))
    assert spent < 0.15, f"{spent * 1000:.0f} ms"


def test_a_thread_that_simply_ended_is_not_waiting_for_anybody():
    """Review R7C-8: «done, merged» / «thanks!» between two people was raised as
    unanswered ten minutes later – every finished conversation, once. Only a
    message that ASKS waits: a question mark, or one addressed by name."""
    ended = _thread(("a", "the fix is merged, commit 3fa9c1d"), ("b", "thanks, closing this"))
    assert debate.UNANSWERED not in _conditions(ended, now=99_999.0)
    asked = _thread(("a", "the fix is merged, commit 3fa9c1d"), ("b", "which branch did it land on?"))
    assert _conditions(asked, now=99_999.0)[debate.UNANSWERED].waiting_for == "a"
    spanish = _thread(("a", "listo"), ("b", "¿en qué rama quedó"))
    assert debate.UNANSWERED in _conditions(spanish, now=99_999.0)


def test_the_key_does_not_move_as_a_long_thread_grows():
    """Review R7C-8: past 200 messages the finding's evidence revision fell back
    to the oldest message still in the window, so it moved with every new
    message and the hub was asked again after each «as I said» – the one thing
    the revision exists to prevent. Also when everybody cites the same #12:
    a pointer seen 300 messages ago is not new."""
    def thread(n, text):
        return [{"fromId": "a" if k % 2 == 0 else "b", "seq": 1 + k, "ts": 1000.0 + k,
                 "text": text.format(k=k)} for k in range(n)]
    for text in ("my position number {k} stands exactly as I stated it",
                 "as I said, the answer is in #12 and nowhere else, turn {k}"):
        keys = set()
        for n in (150, 200, 205, 210, 250, 600):
            stalls = {s.condition: s for s in debate.scan("t1", thread(n, text), now=5000.0)}
            keys.add(stalls[debate.EXCHANGES].evidence_seq)
        assert keys == {1}, (text, keys)
    # A caller holding only the tail of a very long thread names its start.
    tail = thread(5000, "my position number {k} stands exactly as I stated it")[-300:]
    assert {s.evidence_seq for s in debate.scan("t1", tail, now=9000.0, first_seq=1)} == {1}


def test_a_caller_that_holds_only_the_tail_says_what_the_rest_had_cited():
    """R10C-2, in the detector: `REMEMBER` cannot help a caller that hands over
    200 messages. It says what the older ones cited and where the last of those
    was, and a repeat of that pointer is then not new evidence. Without a
    pointer anywhere the key is only the reader's own floor, and says so."""
    def thread(n, text):
        return [{"fromId": "a" if k % 2 == 0 else "b", "seq": 1 + k, "ts": 1000.0 + k,
                 "text": text.format(k=k)} for k in range(n)]
    whole = thread(400, "as I said, the answer is in #12 and nowhere else, turn {k}")
    tail = whole[-200:]
    alone = {s.condition: s for s in debate.scan("t1", tail, now=5000.0, first_seq=1)}
    assert alone[debate.EXCHANGES].evidence_seq == tail[0]["seq"], "the fault: the tail's first repeat looks new"
    told = {s.condition: s for s in debate.scan("t1", tail, now=5000.0, first_seq=1,
                                                cited_before={"#12"}, moved_before=1)}
    assert told[debate.EXCHANGES].evidence_seq == 1 and not told[debate.EXCHANGES].floor_keyed
    bare = {s.condition: s for s in debate.scan("t1", thread(60, "no, reason {k}, it is not so"), now=5000.0)}
    assert bare[debate.EXCHANGES].floor_keyed and bare[debate.EXCHANGES].evidence_seq == 1
    # What a caller says is its own bounded memory: garbage there is no pointer.
    assert debate.scan("t1", tail, now=5000.0, cited_before="#12", moved_before=True)[0].evidence_seq == tail[0]["seq"]


def test_an_unanswered_question_is_keyed_by_the_message_that_waits():
    asked = _thread(("a", "the fix is merged, commit 3fa9c1d"), ("b", "noted"), ("a", "which branch did it land on?"))
    stall = _conditions(asked, now=99_999.0)[debate.UNANSWERED]
    assert stall.evidence_seq == stall.seq == asked[-1]["seq"] and not stall.floor_keyed
    assert _conditions(asked[1:], now=99_999.0)[debate.UNANSWERED].evidence_seq == stall.evidence_seq
