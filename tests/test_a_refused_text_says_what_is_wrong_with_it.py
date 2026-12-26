"""What is not sent says why, in words for whoever typed it (review R16-5)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from collab.client import intake

PROFILE = SimpleNamespace(session_id="s_test")


@pytest.mark.parametrize("kind,body,said", [
    ("intake.create", {"text": ""}, "the text is empty"),
    ("intake.create", {"text": " \n "}, "the text is empty"),
    ("intake.create", {"text": "a\x07b"}, "the text has a character that cannot be seen"),
    ("intake.create", {"text": "a\u200bb"}, "(U+200B at 1)"),
    ("intake.create", {"text": "x" * 100_000}, "the text is over"),
    ("intake.ready", {"intake": {"id": "in_1", "revision": 1}, "objective": "o", "acceptance": ["c", ""]}, "a check is empty"),
])
def test_a_text_that_is_not_sent_is_named_with_what_is_wrong(kind, body, said):
    """«not sent: body.text», and no more, was all that an empty text or a stray control character got."""
    with pytest.raises(intake.IntakeError) as refused:
        intake.build(PROFILE, kind, body)
    told = str(refused.value)
    assert told.startswith("not sent: ") and said in told and "body." not in told and "\x07" not in told, told
