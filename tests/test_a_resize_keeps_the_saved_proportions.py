"""The dashboard layout: a typed tree, refused when invalid, never rewritten by a resize.

The faults: a small terminal that quietly shrinks the saved proportions for
every later session; a generated layout that places a panel twice or hides
«needs you»; sizes that do not add up being drawn anyway, leaving a hole or an
overlap; an older configuration that stops working when the new key arrives.
"""
from __future__ import annotations

import copy
import json

import pytest

from collab.client import layout as L

PLAN_EXAMPLE = {
    "default": {"split": "rows", "sizes": [75, 25], "children": [
        {"split": "columns", "sizes": [33, 67], "children": [
            {"panel": "team"}, {"panel": "tasks"}]},
        {"panel": "conversation"}]},
    "hidden": ["scene", "health"],
    "pinned": ["needs_you"],
    "tmux": None, "ghostty": None,
}


def _covers_exactly(arrangement, width, height):
    """Every cell belongs to exactly one panel: no hole, no overlap."""
    cells = {}
    for p in arrangement.placements:
        for x in range(p.x, p.x + p.width):
            for y in range(p.y, p.y + p.height):
                assert (x, y) not in cells, f"{p.panel} overlaps {cells[(x, y)]} at {(x, y)}"
                cells[(x, y)] = p.panel
    assert len(cells) == width * height


# --- the record --------------------------------------------------------------------

def test_the_plans_example_record_round_trips_unchanged():
    """The shape the plan publishes is the shape that is read and written."""
    record = L.LayoutRecord.from_dict(PLAN_EXAMPLE)
    assert record.to_dict() == PLAN_EXAMPLE
    assert L.LayoutRecord.from_dict(json.loads(json.dumps(record.to_dict()))) == record


def test_a_record_from_a_newer_collab_keeps_its_known_parts():
    """Unknown top-level keys are dropped, not fatal – as HubConfig.load does."""
    record = L.LayoutRecord.from_dict({**PLAN_EXAMPLE, "animations": {"speed": 2}})
    assert record.default == L.LayoutRecord.from_dict(PLAN_EXAMPLE).default


def test_each_terminal_can_have_its_own_tree():
    """«Use this layout in Ghostty only» must not change tmux or the default."""
    ghostty = {"panel": "conversation"}
    record = L.LayoutRecord.from_dict({**PLAN_EXAMPLE, "ghostty": ghostty})
    assert record.tree_for("ghostty") == L.Panel("conversation")
    assert record.tree_for("tmux") == record.default == record.tree_for(None)


@pytest.mark.parametrize("change,reason", [
    (lambda d: d["default"].update(sizes=[70, 25]), "sum to 95, not 100"),
    (lambda d: d["default"].update(sizes=[100, 0]), "positive"),
    (lambda d: d["default"].update(sizes=[75.0, 25.0]), "whole-number"),
    (lambda d: d["default"].update(sizes=[True, 99]), "whole-number"),
    (lambda d: d["default"].update(sizes=[100]), "one whole-number size per child"),
    (lambda d: d["default"]["children"].pop(), "2 to 6 children"),
    (lambda d: d["default"].update(split="diagonal"), "«rows» or «columns»"),
    (lambda d: d["default"]["children"][1].update(panel="terminal"), "unknown panel 'terminal'"),
    (lambda d: d["default"]["children"][1].update(colour="red"), "takes only «panel»"),
    (lambda d: d["default"]["children"].__setitem__(1, {"panel": "team"}), "placed more than once"),
    (lambda d: d["hidden"].append("team"), "placed and also hidden"),
    (lambda d: d["default"]["children"].__setitem__(1, {"panel": "needs_you"}), "pinned, so it lives outside"),
    (lambda d: d["pinned"].append("tasks"), "cannot be pinned"),
    (lambda d: d["hidden"].append("needs_you"), "also hidden"),
    (lambda d: d.pop("default"), "needs a «default» tree"),
    (lambda d: d.update(tmux={"split": "rows", "sizes": [50, 50], "children": [
        {"panel": "team"}, {"panel": "team"}]}), "tmux: panel 'team' is placed more than once"),
])
def test_invalid_geometry_is_refused_with_the_reason(change, reason):
    """Each rule names its node, so the person (or orchestrator) can fix it."""
    data = copy.deepcopy(PLAN_EXAMPLE)
    change(data)
    with pytest.raises(L.LayoutError) as caught:
        L.LayoutRecord.from_dict(data)
    assert reason in str(caught.value)


def test_the_path_of_a_bad_node_is_named():
    """«default.children[0].children[1]» says where, not just what."""
    data = copy.deepcopy(PLAN_EXAMPLE)
    data["default"]["children"][0]["children"][1] = {"panel": "nope"}
    with pytest.raises(L.LayoutError, match=r"default\.children\[0\]\.children\[1\]"):
        L.LayoutRecord.from_dict(data)


def test_a_deep_or_oversized_record_is_refused_before_it_costs_anything():
    """A generated layout gone wrong must be cheap to refuse."""
    node = {"panel": "team"}
    for _ in range(L.MAX_DEPTH + 2):
        node = {"split": "rows", "sizes": [50, 50], "children": [node, {"panel": "conversation"}]}
    with pytest.raises(L.LayoutError, match="deeper"):
        L.parse_node(node)
    with pytest.raises(L.LayoutError, match="byte limit"):
        L.LayoutRecord.from_dict({**PLAN_EXAMPLE, "padding": "x" * L.MAX_RECORD_BYTES})


# --- arranging, and never writing back ---------------------------------------------------

@pytest.mark.parametrize("width,height", [(200, 60), (120, 40), (80, 24), (61, 17), (40, 12), (24, 6)])
def test_every_screen_size_is_covered_exactly_once(width, height):
    """No hole and no overlap, whatever the proportions and however small the screen."""
    tree = L.LayoutRecord.from_dict(PLAN_EXAMPLE).default
    _covers_exactly(L.arrange(tree, width, height), width, height)


def test_a_screen_that_fits_gets_the_saved_proportions_exactly():
    """At 120×40 nothing needs adapting: 75/25 rows, 33/67 columns, to the cell."""
    tree = L.LayoutRecord.from_dict(PLAN_EXAMPLE).default
    got = {p.panel: p for p in L.arrange(tree, 120, 40).placements}
    assert (got["team"].height, got["conversation"].height) == (30, 10)
    assert (got["team"].width, got["tasks"].width) == (40, 80)
    assert not L.arrange(tree, 120, 40).adapted


def test_a_resize_keeps_the_saved_proportions():
    """Shrink to 40×12, back to 120×40: the record is identical and so is the layout.

    The adaptation lives only in the returned rectangles. A version that
    wrote them back would leave every later session at the small screen's
    proportions.
    """
    record = L.LayoutRecord.from_dict(PLAN_EXAMPLE)
    saved = json.dumps(record.to_dict(), sort_keys=True)
    large = L.arrange(record.default, 120, 40)
    small = L.arrange(record.default, 40, 12)
    assert small.adapted
    assert json.dumps(record.to_dict(), sort_keys=True) == saved
    assert L.arrange(record.default, 120, 40) == large


def test_a_small_screen_raises_minimums_before_it_drops_anything():
    """At 80×24 the 25% conversation would be 6 rows; it keeps its proportion and minimum."""
    tree = L.parse_node({"split": "rows", "sizes": [90, 10], "children": [
        {"panel": "team"}, {"panel": "conversation"}]})
    got = L.arrange(tree, 80, 24)
    sizes = {p.panel: p.height for p in got.placements}
    assert sizes == {"team": 20, "conversation": 4}       # 10% of 24 is 2 rows; minimum is 4
    assert got.adapted and got.dropped == ()


def test_a_screen_too_small_for_everything_drops_the_smallest_share_first():
    """Three columns in 40 cells: the 20% panel goes, and the arrangement says which."""
    tree = L.parse_node({"split": "columns", "sizes": [50, 30, 20], "children": [
        {"panel": "conversation"}, {"panel": "team"}, {"panel": "health"}]})
    got = L.arrange(tree, 52, 20)
    assert got.dropped == ("health",) and got.adapted
    assert [p.panel for p in got.placements] == ["conversation", "team"]
    _covers_exactly(got, 52, 20)


# --- older settings, and the current viewer ----------------------------------------------

@pytest.mark.parametrize("watch,view,share", [
    ({"layout": "split", "roster_size": 30}, "both", .30),
    ({"layout": "tmux", "roster_size": 45}, "both", .45),
    ({"layout": "chat", "roster_size": 30}, "chat", None),
    ({"layout": "roster", "roster_size": 30}, "roster", None),
])
def test_the_old_watch_settings_are_read_as_the_initial_layout(watch, view, share):
    """Without dashboard_layout, watch_layout and watch_roster_size keep working."""
    loaded = L.load({}, watch)
    assert loaded.source == "watch settings" and not loaded.problem
    assert L.two_pane(loaded.record.default) == (view, share)


def test_an_invalid_stored_layout_is_reported_and_the_viewer_keeps_working():
    """A bad record must not take the viewer down; the reason is kept for display."""
    loaded = L.load({"dashboard_layout": {"default": {"panel": "nope"}}}, {"layout": "split", "roster_size": 30})
    assert loaded.source == "watch settings"
    assert "unknown panel 'nope'" in loaded.problem


def test_the_viewer_follows_a_stored_layout_and_a_resize_does_not_write_it(tmp_path, monkeypatch):
    """The two-pane viewer reads its split from dashboard_layout; +/- stays in memory.

    Writing watch_roster_size there would save a value nothing reads, and
    silently: the setting the person sees would not be the one in effect.
    """
    from collab import config
    from collab.client import tui as T
    stored = {"default": {"split": "rows", "sizes": [40, 60], "children": [
        {"panel": "team"}, {"panel": "conversation"}]}}
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"dashboard_layout": stored, "watch_roster_size": 30}))
    monkeypatch.setenv("COLLAB_CONFIG", str(path))
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.setattr(T, "ROSTER_SHARE_PINNED", None)
    T._LAYOUT_CACHE.clear()
    assert config.load_config().get("dashboard_layout") == stored
    assert T.roster_share() == pytest.approx(.40)
    before = path.read_bytes()
    viewer = T.Tui.__new__(T.Tui)
    viewer._split_preview = None
    viewer._split_override = None
    viewer._resize_roster(.55)
    assert path.read_bytes() == before
    assert viewer._split_override == pytest.approx(.55)


def test_a_stored_chat_only_layout_folds_the_roster_away(tmp_path, monkeypatch):
    """adopt_layout reads the view from the tree when one is stored."""
    from collab.client import tui as T
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"dashboard_layout": {"default": {"panel": "conversation"}}}))
    monkeypatch.setenv("COLLAB_CONFIG", str(path))
    monkeypatch.delenv("TMUX", raising=False)
    T._LAYOUT_CACHE.clear()
    viewer = T.Tui.__new__(T.Tui)
    viewer.follow_layout, viewer.view, viewer.focus = True, "both", "roster"
    assert viewer.adopt_layout() and viewer.view == "chat" and viewer.focus == "chat"
