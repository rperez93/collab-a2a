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


def test_a_file_too_deep_for_the_json_parser_is_an_unreadable_file(tmp_path, monkeypatch):
    """100,000 levels: json.loads raises RecursionError, not ValueError. Every command died.

    Probed on the integration tree at df14c292: `load_config` RAISED
    RecursionError from `_load_file`. Now the file reads as unreadable – as any
    other bad JSON does – and the command goes on with the other layers.
    """
    depth = 100_000
    path = tmp_path / "config.json"
    path.write_text('{"dashboard_layout": ' + "[" * depth + "]" * depth + ', "theme": "x"}')
    monkeypatch.setenv("COLLAB_CONFIG", str(path))
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    config._CACHE.clear() if hasattr(config, "_CACHE") else None
    loaded = config.load_config()
    assert "dashboard_layout" not in loaded
    assert config._read_raw(path) == {}
