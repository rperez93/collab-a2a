"""A file that is kept for a time, and not for good, says until when.

`collab file send` shares the file and then prints what the hub said of it. For a file with an expiry, which is what
a file sent into a room is unless it is kept, the line that says «expires …» used a name it had not imported: the
command ended in a traceback and exit 1 AFTER the file had been shared, in every release from 2.3.0 to 2.4.4. Whoever
goes by the exit code sent the file a second time. The tests there were gave the function a kept file, a withdrawn
one and one with no word of its keeping, and never one with an expiry.
"""

import time

import pytest

from collab import cli


def test_a_file_that_expires_says_when_and_raises_nothing():
    """The ordinary case: kept is False and the host names an expiry."""
    said = cli._file_retention_status({"state": "available", "kept": False, "expires_at": time.time() + 3600})
    assert said.startswith("expires "), said


@pytest.mark.parametrize("expiry", ["soon", float("inf"), 10 ** 20, [], {}], ids=["a word", "no end", "too large", "a list", "a dict"])
def test_an_expiry_that_is_no_time_is_said_to_be_invalid(expiry):
    """What the host says is not ours to trust: anything that is no moment is named as such, and nothing is raised."""
    assert cli._file_retention_status({"state": "available", "kept": False, "expires_at": expiry}) == "temporary; invalid expiry reported by host"


def test_a_file_without_a_named_expiry_says_that_none_was_reported():
    assert cli._file_retention_status({"state": "available", "kept": False}) == "temporary; expiry not reported by host"
