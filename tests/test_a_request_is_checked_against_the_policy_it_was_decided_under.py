"""F6: a request names the session policy revision it was decided under.

`policy.check` compares revisions only for an operation that carries one, so a
request built without it could never be found stale. The launcher stamps the
revision its daemon's snapshot holds; once the session has moved to N+1, a
request built at N is refused `stale_policy` by the station's re-check rather
than run under an agreement nobody holds any more.
"""
from __future__ import annotations

import json

from collab import launch_cli
from collab import orchestration_schema as schema
from collab.client.daemon_files import DaemonPaths
from collab.client.execution_policy import check_dispatch
from collab.config import SessionProfile


def _profile(tmp_path, snapshot):
    p = SessionProfile(session_id="s_f6", url="http://127.0.0.1:1", name="me", host_name="h",
                       token="t", home=str(tmp_path / "home"), participant_id="p_me")
    p.save(make_current=False)
    root = DaemonPaths(p.dir).root
    root.mkdir(parents=True, exist_ok=True)
    if snapshot is not None:
        (root / "snapshot.json").write_text(json.dumps(snapshot))
    return p


def _op():
    return {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_f6",
            "body": {"slot": "builder"}}


def test_a_request_built_at_revision_n_is_stale_once_the_session_is_at_n_plus_one(tmp_path):
    profile = _profile(tmp_path, {"mode": "shared", "policy_revision": 4})
    op = launch_cli._with_policy(profile, _op())
    assert op["policy_revision"] == 4
    schema.validate(op, enabled_only=True)
    now = check_dispatch(op, profile_dir=None, station_dir=tmp_path / "station",
                         session_policy={"revision": 4, "doc": {}})
    assert now.ok
    later = check_dispatch(op, profile_dir=None, station_dir=tmp_path / "station",
                           session_policy={"revision": 5, "doc": {}})
    assert (later.ok, later.code) == (False, "stale_policy")


def test_a_legacy_session_or_no_snapshot_stamps_nothing(tmp_path):
    assert "policy_revision" not in launch_cli._with_policy(
        _profile(tmp_path / "a", {"mode": "legacy", "policy_revision": 0}), _op())
    assert "policy_revision" not in launch_cli._with_policy(_profile(tmp_path / "b", None), _op())
