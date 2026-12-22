"""S2.6 on the dashboard: an agent brought in from a member's machine is shown as that member's."""
from __future__ import annotations

import pytest


def _rows(mark, **shown):
    from types import SimpleNamespace as S
    from collab.client import tui
    people = [{"id": "p_a", "name": "ann"}, {"id": "p_c", "name": "cal"}, {"id": "p_b", "name": "b1", "launched": mark}]
    model = S(profile=S(name="ann"), participants=lambda: people, roster_is_current=lambda: True, snapshot_age=lambda: "")
    return [row.text for row in tui.roster_rows(model, shown.pop("width", 120), **shown)]


@pytest.mark.parametrize("width", [120, 40])
def test_the_dashboards_opened_card_says_whose_agent_it_is(width):
    """The closed one keeps its name and state and no tag at all, the host's included."""
    text = " ".join(" ".join(t.split()) for t in _rows({"on": "p_c", "by": "p_a"}, width=width, fields=["model"], opened={"p_b", "p_c"}))
    assert text.count("brought in from cal's machine, asked for by ann") == 1


@pytest.mark.parametrize("mark, says", [
    ({"on": "p_c", "by": "p_a"}, "cal's agent, for ann"), ({"on": "p_c", "by": "p_c"}, "cal's agent"),
    ({"on": "p_gone", "by": "p_a"}, "agent of somebody who left, for ann"), (None, ""), ("x", "")])
def test_the_dashboards_row_says_whose_agent_it_is(mark, says):
    text = _rows(mark)
    row = next(t for t in text if " b1" in t)
    assert (f"({says})" in row) if says else "agent" not in row
    assert not any("agent of" in t or "'s agent" in t for t in text if t is not row)
