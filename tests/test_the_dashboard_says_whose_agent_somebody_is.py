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


HOSTILE = "cal\x1b[2J\u202eevil\nsecond line"


def test_a_name_an_older_hub_let_in_is_drawn_clean_on_every_row():
    """A hub refuses such a name on joining. One that does not is still a hub these rows are drawn from."""
    from types import SimpleNamespace as S
    from collab.client import tui
    people = [{"id": "p_c", "name": HOSTILE}, {"id": "p_b", "name": "b1", "launched": {"on": "p_c", "by": "p_c"}}]
    model = S(profile=S(name="ann"), participants=lambda: people, roster_is_current=lambda: True, snapshot_age=lambda: "")
    for opened in (set(), {"p_c", "p_b"}):
        drawn = "".join(row.text for row in tui.roster_rows(model, 120, opened=opened, fields=["model"]))
        assert "evil" in drawn and not any(c in drawn for c in "\x1b\n\u202e")


@pytest.mark.parametrize("height", [12, 4])
def test_the_team_panel_of_a_bare_collab_says_it_too(height):
    from collab.client import panels
    people = [{"id": "p_c", "name": HOSTILE}, {"id": "p_b", "name": "b1", "launched": {"on": "p_c", "by": "p_a"}}, {"id": "p_a", "name": "ann"}]
    ctx = panels.Context(snapshot={"participants": people}, events=[], me_id="p_a", me_name="ann", now=0.0)
    lines = [text for text, _ in panels.render("team", ctx, 200, height)]
    assert sum("evil" in x and "'s agent, for ann" in x for x in lines) == 1, lines
    assert not any(c in "".join(lines) for c in "\x1b\n\u202e") and len(lines) <= height
