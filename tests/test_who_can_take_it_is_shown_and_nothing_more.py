"""`collab who-can`: the scheduler's answer over a real hub's roster (R3.11).

The faults: a reading taken for fresh because its daemon sent it again; a hub's
or a peer's malformed field becoming room; somebody busy shown as free because
the goals could not be read; a peer's words reaching the terminal raw; a command
that only shows changing something.
"""
from __future__ import annotations

from this_version import OUR_JOIN

import json
import time
from types import SimpleNamespace

import pytest

from collab.client import who_can as W
from collab.client.hub_client import HubClient, HubError, OpRefused
from collab.client.scheduler import REASONS, WARNINGS, choose, Need, Policy
from test_every_participant_has_one_reviewer import _h, _op, team  # noqa: F401 – fixture

API = "/ext/collab/v1"


class Hub:
    """HubClient's five reads over the test's own hub, as one participant; what else is asked fails."""

    def __init__(self, team, who="ann"):  # noqa: F811
        self.client, self.headers, self.asked = team.client, _h(team.people[who]["token"]), []

    def _get(self, path, **params):
        self.asked.append(path)
        r = self.client.get(f"{API}/{path}", headers=self.headers, params=params)
        assert r.status_code == 200, r.text
        return r.json()

    def participants(self):
        return self._get("participants")

    def capabilities(self, *, since=0, limit=50):
        return self._get("capabilities", since=since, limit=min(limit, 2))      # two a page: it must page

    def participant_skills(self):
        return self._get("participant-skills")

    def open_goals(self):
        return self._get("goals")

    def policy(self):
        return self._get("policy")


def _reports(team, name, used=30, skills=("review",), **changes):  # noqa: F811
    now = time.time()
    body = {"stats": {"agent": "codex", "context_pct": 20, "context_observed_at": now, "quota_observed_at": now,
                      "quotas": {"five_hour": {"used_pct": used, "resets_at": now + 3600}}, **changes},
            "skills": [{"name": s, "description": "d"} for s in skills]}
    r = team.client.post(f"{API}/stats", headers=_h(team.people[name]["token"]), json=body)
    assert r.status_code == 200, r.text


def _publishes(team, name, **doc):  # noqa: F811
    team.rev += 1
    r = team.client.put(f"{API}/capabilities", headers=_h(team.people[name]["token"]),
                        json={"rev": team.rev, "cli": "codex", "skills": {"count": 1, "rev": 1, "page_size": 50}, **doc})
    assert r.status_code == 200, r.text


@pytest.fixture()
def ready(team):  # noqa: F811
    for name in ("ann", "bob", "cal", "far"):
        _publishes(team, name, account=f"acc_{name}")
        _reports(team, name)
    return team


def _asked(team, hub=None, **kw):  # noqa: F811
    choice, names, notes = W.ask(hub or Hub(team), **{"skill": "review", **kw})
    return choice, {names[r.id]: r for r in (*choice.ranked, *choice.others)}, notes


def _codes(row):
    return [reason.code for reason in row.reasons]


def test_a_real_roster_gives_everybody_a_row_and_three_goals_make_their_holder_busy(ready):
    choice, rows, notes = _asked(ready)
    assert {n for n, r in rows.items() if not r.reasons} == {"ann", "bob", "cal", "far"} and notes == []
    assert not any(row.warnings for row in choice.ranked), choice.ranked
    assert _codes(rows["alice"]) and rows["alice"].id not in {r.id for r in choice.ranked}, "it has reported nothing"
    for n in (1, 2, 3):
        assert choice.ranked and (_codes(rows["bob"]), rows["bob"].open_goals) == ([], n - 1)
        assert n == 1 or choice.ranked[-1].id == ready.id("bob"), "whoever has a goal comes after those with none"
        assert ready.send("bob", _op("goal.set", {"goal_id": f"g_{n}", "objective": "x"},
                                     target={"participant": ready.id("bob")})).status_code == 200
        choice, rows, _ = _asked(ready)
    assert _codes(rows["bob"]) == ["busy"]
    # THE HUB'S OWN NUMBER, and its own count: one reported takes no place.
    assert ready.send("bob", _op("goal.complete", {"goal_id": "g_1", "revision": 1,
                                                   "evidence": [{"id": "e1", "kind": "test"}]})).status_code == 200
    assert (_codes(rows["bob"]), _codes(_asked(ready)[1]["bob"])) == (["busy"], [])
    ready.store.set_policy("shared", set_by="test", body={"policy": {"limits": {"concurrent_goals_per_agent": 2}}})
    assert _codes(_asked(ready)[1]["bob"]) == ["busy"]


def test_one_label_at_two_members_is_two_accounts_and_that_is_said(ready):
    """ann and far, on different machines, name the same account; far holds a goal and 65% is used. They may be one
    person's; and any member can write that label, so neither's figures count for the other (review R23-1)."""
    for name in ("ann", "far"):
        _publishes(ready, name, account="team-plan")
        _reports(ready, name, used=65)
    assert ready.send("far", _op("goal.set", {"goal_id": "g_1", "objective": "x"},
                                 target={"participant": ready.id("far")})).status_code == 200
    choice, rows, notes = _asked(ready)
    assert not _codes(rows["ann"]) and not rows["ann"].warnings
    [note] = [n for n in notes if "same name" in n]
    assert "ann" in note and "far" in note and "different parties" in note and "team-plan" not in json.dumps(W.document(choice, {}, notes))


def test_two_agents_of_this_machines_user_share_what_they_say_they_share(ready, tmp_path):
    """Known by their profiles in this user's own state, and not by the machine they report."""
    from types import SimpleNamespace

    from collab.config import SessionProfile, state_root
    for name in ("ann", "bob"):
        home = state_root() / "repositories" / "r1" / "agents" / name / ".collab"
        home.mkdir(parents=True, mode=0o700)
        SessionProfile(session_id="s_test", url="http://127.0.0.1:1", name=name, host_name="h", token="t", home=str(home),
                       participant_id=ready.id(name)).save(make_current=False)
    for name in ("ann", "bob", "cal"):
        _publishes(ready, name, account="team-plan")
        _reports(ready, name, used=65)
    assert ready.send("bob", _op("goal.set", {"goal_id": "g_1", "objective": "x"},
                                 target={"participant": ready.id("bob")})).status_code == 200
    choice, rows, notes = _asked(ready, profile=SimpleNamespace(session_id="s_test", dir=tmp_path))
    assert _codes(rows["ann"]) == ["account_committed"] and not _codes(rows["cal"])
    (ann,) = [row for row in W.document(choice, {}, [])["others"] if row["id"] == ready.id("ann")]
    assert ann["shares_account_with"] == [ready.id("bob")]


def test_a_reading_sent_again_is_as_old_as_when_it_was_taken(ready):
    """A daemon sends its last figures again every minute: `reported_at` is new, the reading is not."""
    old = time.time() - 41 * 60
    _reports(ready, "bob", quota_observed_at=old, context_observed_at=time.time())
    row = _asked(ready)[1]["bob"]
    assert _codes(row) == ["quota_stale"] and "read 41 min ago" in row.reasons[0].detail, row


def test_the_directory_name_and_the_machine_are_read_from_the_roster(ready):
    with ready.store._lock:
        for name, repo in (("ann", "billing"), ("bob", "billing-wt2")):
            meta = json.loads(ready.store._db.execute("SELECT meta FROM participants WHERE id=?", (ready.id(name),)).fetchone()[0])
            ready.store._db.execute("UPDATE participants SET meta=? WHERE id=?",
                                    (json.dumps({**meta, "repo": repo}), ready.id(name)))
        ready.store._db.commit()
    _, rows, _ = _asked(ready, repo="billing")
    assert [w.code for w in rows["ann"].warnings] == ["repo_unverified"]
    assert [w.code for w in rows["bob"].warnings] == ["repo_unknown"] and not rows["bob"].reasons
    far = next(p["machine_id"] for p in Hub(ready).participants()["participants"] if p["name"] == "far")
    assert W.ask(Hub(ready), skill="review", machine=far)[0].ranked[0].id == ready.id("far")


def test_a_hub_without_a_list_of_goals_answers_and_says_what_it_could_not_check(ready):
    class Older(Hub):
        status = 404

        def open_goals(self):
            raise OpRefused(self.status, "not_found", "Not Found")
    _, rows, notes = _asked(ready, Older(ready))
    assert not rows["bob"].reasons and notes == ["this hub lists no goals: nobody could be shown as busy"]
    limited = Older(ready)
    limited.status = 429                                    # not an older hub: no answer, not «nobody is busy»
    with pytest.raises(OpRefused):
        _asked(ready, limited)

    class Long(Hub):
        def open_goals(self):
            return {**super().open_goals(), "more": True}
    assert "more goals are open than the hub lists" in _asked(ready, Long(ready))[2][0]


@pytest.mark.parametrize("junk", [None, 7, "x", [], {}, [None, 3], {"a": 1}, True])
def test_a_malformed_answer_is_nothing_said_and_never_room(junk):
    people = [{"id": "p_1", "present": True, "machine_id": "m", "stats": {
        "context_pct": 5, "context_observed_at": 100.0, "quota_observed_at": 100.0, "quotas": {"w": {"used_pct": 5}}}}]
    need, fine = Need(key="k", cost_pct=10), W.candidates(people, [], [], [])
    assert choose(need, fine, Policy(), 100.0).ranked
    assert W.candidates(junk, junk, junk, []) == []
    for field in ("present", "stats"):
        assert not choose(need, W.candidates([{**people[0], field: None if junk is True else junk}], junk, junk, []),
                          Policy(), 100.0).ranked, field
    for field in ("quotas", "context_pct", "context_observed_at", "quota_observed_at"):
        if field != "context_pct" or junk != 7:             # 7% used is a reading
            stats = {**people[0]["stats"], field: junk}
            found = choose(need, W.candidates([{**people[0], "stats": stats}], [], [], []), Policy(), 5000.0 if junk == 7 else 100.0)
            assert not found.ranked, (field, junk)


def test_every_code_has_words_and_the_words_printed_are_clean(ready):
    assert set(W.WORDS) == set(REASONS) | set(WARNINGS)
    choice, names, notes = W.ask(Hub(ready), skill="review", repo="bill\x1b[2Jing")
    names[ready.id("bob")] = "bob\x1b[31m\nroot"
    said = W.lines(choice, names, notes, skill="re\x1b[2Jview", repo="bill\x1b[2Jing", now=time.time())
    assert "\x1b" not in "".join(said) and not any("\n" in line for line in said), said
    text = "\n".join(said)
    assert "  1. " in text and "but repository not known" in text and "not now:" in text
    _publishes(ready, "bob")                                # …without its account's label
    text = "\n".join(W.lines(*W.ask(Hub(ready), skill="review"), skill="review", now=time.time()))
    assert "but account not said: its quota may be shared" in text and text.count("account not said") == 1
    assert "alice" in text and said[-1].startswith("nothing was assigned")


def _run(ready, monkeypatch, capsys, hub, **args):
    import contextlib
    from collab import cli
    monkeypatch.setattr(cli, "_client", lambda profile: contextlib.nullcontext(hub))
    code = W.run(SimpleNamespace(**{"skill": "review", "repo": None, "json": False, **args}), SimpleNamespace())
    return code, capsys.readouterr()


def test_the_command_prints_the_answer_and_changes_nothing(ready, monkeypatch, capsys):
    """Once the hub has built its own index of the record, which it does for whoever lists the
    goals first, asking leaves its file exactly as it was."""
    def contents():
        with ready.store._lock:
            return "\n".join(ready.store._db.iterdump())
    Hub(ready).open_goals()
    hub, before = Hub(ready), contents()
    code, out = _run(ready, monkeypatch, capsys, hub, json=True)
    shown = json.loads(out.out)
    assert code == 0 and len(shown["ranked"]) == 4 and len(shown["others"]) == 1 and shown["cost_pct"] == W.COST_PCT
    assert set(shown["ranked"][0]) == {"id", "name", "reasons", "warnings", "until", "quota_left", "open_goals", "automatic", "context_pct",
                                       "shares_account_with"}
    code, out = _run(ready, monkeypatch, capsys, hub)
    assert code == 0 and "who can take work needing «review»" in out.out
    assert set(hub.asked) == {"participants", "capabilities", "participant-skills", "goals", "policy"}
    assert contents() == before, "a command that shows wrote to the hub"


def test_the_parser_gives_run_what_it_reads(ready, monkeypatch, capsys):
    import argparse
    import contextlib
    from collab import cli
    monkeypatch.setattr(cli, "_client", lambda profile: contextlib.nullcontext(Hub(ready)))
    parser, flagged = argparse.ArgumentParser(), []
    W.add_parser(parser.add_subparsers(), flagged.append, lambda args: W.run(args, SimpleNamespace()))
    args = parser.parse_args(["who-can", "review", "--repo", "billing", "--json"])
    assert args.func(args) == 0 and len(flagged) == 1
    shown = json.loads(capsys.readouterr().out)
    assert (shown["skill"], shown["repo"], len(shown["ranked"])) == ("review", "billing", 4)


def test_no_answer_from_the_hub_judges_nobody(ready, monkeypatch, capsys):
    class Silent(Hub):
        def participants(self):
            raise HubError("cannot reach the hub")
    code, out = _run(ready, monkeypatch, capsys, Silent(ready))
    assert code == 1 and "nobody can be judged" in out.out + out.err and "not now" not in out.out
    assert _run(ready, monkeypatch, capsys, Hub(ready), skill="  ")[0] == 2


def test_the_clients_own_reads_are_what_the_command_uses(live_server):
    """Over HTTP, with the real client: its four methods, and the list of goals bounded and shaped."""
    import httpx
    r = httpx.post(f"{live_server['base']}{API}/join", timeout=10, json={
        **OUR_JOIN, "invite": live_server["invite"], "name": "ann",
        "hello": {"orchestration": 1, "machine_id": "m_00000000000000aa"}}).json()
    with HubClient(live_server["base"], r["token"], session=r["session_id"]) as hub:
        assert hub.open_goals() == {"goals": [], "more": False}
        choice, names, notes = W.ask(hub, skill="review")
    assert choice.ranked == () and {names[row.id] for row in choice.others} >= {"alice", "ann"} and notes == []


def test_the_command_is_reached_through_the_real_parser(ready, monkeypatch, capsys):
    """`collab who-can SKILL [--repo NAME] [--json]` as a person types it: the
    parser's own line, `cmd_who_can`, the profile lookup – the caller above
    was only ever called directly. It answers, and exits 0 whoever can."""
    import contextlib
    import json
    from collab import cli
    hub = Hub(ready)
    monkeypatch.setattr(cli, "_client", lambda profile: contextlib.nullcontext(hub))
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: SimpleNamespace())
    args = cli.build_parser().parse_args(["who-can", "review", "--repo", "collab", "--json"])
    assert args.func is cli.cmd_who_can and (args.skill, args.repo, args.json) == ("review", "collab", True)
    assert args.func(args) == 0
    answer = json.loads(capsys.readouterr().out)
    assert {"ranked", "others"} <= set(answer)
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["who-can"])               # a skill is required


def test_a_machine_that_wants_no_automatic_choices_is_listed_with_that_word_and_not_ruled_out(ready):
    """Whoever gives it a goal by hand may, and should know what its owner said."""
    _publishes(ready, "bob", account="acc_bob", assign="off")
    choice, rows, _ = _asked(ready)
    assert rows["bob"].reasons == () and rows["bob"].automatic is False and rows["cal"].automatic is True
    names = {row.id: name for name, row in rows.items()}
    said = {line.split()[1]: line for line in W.lines(choice, names, [], skill="review", now=time.time()) if line[2:3].isdigit()}
    assert said["bob"].endswith("no automatic choices") and "automatic" not in said["cal"]
