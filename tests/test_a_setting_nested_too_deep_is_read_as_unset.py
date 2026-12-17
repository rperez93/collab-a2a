"""One hand-edited setting must not take down every collab command.

A `dashboard_layout` nested thousands of levels deep is valid JSON. The file
loaded, and `load_config` — which every command calls first — then raised
RecursionError copying it. The value's own parser would have refused it, and
never got the chance.
"""

from __future__ import annotations

import json

from collab import config


def _nested(depth):
    value = "leaf"
    for _ in range(depth):
        value = {"children": [value]}
    return value


def test_a_value_nested_thousands_deep_is_unset_and_everything_else_loads(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    deep = _nested(3000)
    monkeypatch.setattr(config, "load_machine_config", lambda: {"dashboard_layout": deep, "theme": "dark"})
    monkeypatch.setattr(config, "load_kind_config", lambda: {})
    monkeypatch.setattr(config, "load_agent_config", lambda: {})
    loaded = config.load_config()
    assert "dashboard_layout" not in loaded and loaded.get("theme") == "dark"


def test_the_bound_is_far_above_any_real_setting():
    assert not config._too_deep(_nested(config.MAX_SETTING_DEPTH // 2 - 1))
    assert config._too_deep(_nested(config.MAX_SETTING_DEPTH))
    assert not config._too_deep({"a": [1, 2, {"b": "c"}], "d": None}) and not config._too_deep("text")
    json.dumps(_nested(config.MAX_SETTING_DEPTH // 2 - 1))       # and such a value is still ordinary JSON
