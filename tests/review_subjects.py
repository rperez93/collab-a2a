"""Not a test file. The kind of each subject this suite's review tests name.

A review operation says what kind of thing it is about, and the hub never
guesses it from the id. The tests may: they chose the ids.
"""
from __future__ import annotations

from typing import Any

_BY_PREFIX = {"p_": "participant", "g_": "goal", "T-": "task", "T_": "task", "m_": "machine", "th_": "thread",
              "pr_": "dispute", "d_": "dispute"}
_KINDS = ("review.", "followup.", "recovery.")


def said(kind: str, body: dict[str, Any]) -> dict[str, Any]:
    """`body` with its subject's kind, where the operation has a subject."""
    if not kind.startswith(_KINDS) or "subject_kind" in body:
        return body
    return {**body, "subject_kind": next(k for p, k in _BY_PREFIX.items() if body["subject"].startswith(p))}
