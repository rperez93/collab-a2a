"""A scene is shared by sending its file, and whoever gets it checks it again (D4.5: «a shared scene is validated again by each receiver»).

The fault: a scene that is taken as good because somebody else's `collab scene check` said so. The sender may have a changed build, or no
Collab at all: what crosses is any file, under any name. So the real commands on both ends of a real hub, and nothing on the way that knows
what a scene is."""
from __future__ import annotations

import json
import os

import pytest

from collab import cli
from collab.client import scene_files
from test_a_dispute_is_settled_from_the_command_line import World

STATION = {"scene": 1, "name": "station", "nodes": {"participant": {"glyph": "[=]"}},
           "edges": {"message": {"path": "-", "marker": ">", "steps": 6}},
           "states": {"awaiting": {"suffix": " ?"}, "done": {"suffix": " ok"}}}


class Two(World):
    """ann sends and bob gets, each with a machine folder of their own."""

    def on(self, who):
        config = self.tmp / "machine" / who / "config.json"
        self.patch.setenv("COLLAB_CONFIG", str(config))
        scene_files._READ.clear()
        return config

    def scene(self, who, action, name="station"):
        self.on(who)
        args = cli.build_parser().parse_args(["scene", action, name])
        return args.func(args)

    def sent(self, content: bytes) -> str:
        path = self.tmp / "out" / "station.json"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(content)
        self.on("ann")
        assert self.run("ann", "file", "send", str(path), "--to", "bob") == 0
        self.who = "bob"
        with cli._client() as hub:
            return hub.list_files()[-1]["id"]

    def got(self, file_id: str):
        scenes = self.on("bob").parent / "scenes"
        assert self.run("bob", "file", "get", file_id, "--output", str(scenes)) == 0
        return scenes / "station.json"


@pytest.fixture
def two(live_server, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "_to_here", lambda *a, **k: None)
    before = os.umask(0o022)
    yield Two(live_server, monkeypatch, tmp_path)
    os.umask(before)


def test_a_good_scene_goes_from_one_member_to_another_and_is_used(two, capsys):
    path = two.got(two.sent(json.dumps(STATION).encode()))
    assert json.loads(path.read_text()) == STATION
    assert two.scene("bob", "check") == two.scene("bob", "use") == 0
    assert json.loads(two.on("bob").read_text())["dashboard_scene"] == "station"
    two.on("ann")
    assert scene_files.chosen() == "team-map", "what one member uses is no other member's setting"


@pytest.mark.parametrize("content, words", [
    (json.dumps({**STATION, "nodes": {"participant": {"glyph": "\x1b[2J"}}}).encode(), "glyph"),
    (json.dumps(STATION).encode().replace(b"[=]", b"\x1b[2J"), "JSON"),
    (json.dumps(STATION).encode() + b" " * 5000, "over the 4096-byte limit"),
    (json.dumps({**STATION, "command": "touch /tmp/zq"}).encode(), "command"),
], ids=["an escape, written as JSON writes it", "an escape as it is", "too large", "something to run"])
def test_a_bad_scene_arrives_and_is_refused_by_who_gets_it(two, capsys, content, words):
    path = two.got(two.sent(content))
    assert path.read_bytes() == content, "nothing on the way judges it, so the receiver has to"
    capsys.readouterr()
    assert two.scene("bob", "check") == two.scene("bob", "use") == two.scene("bob", "preview") == 1
    said = "".join(capsys.readouterr())
    assert words in said and "\x1b[2J" not in said, said
    assert not two.on("bob").exists() or "dashboard_scene" not in json.loads(two.on("bob").read_text())


def test_a_second_scene_of_that_name_does_not_replace_the_first(two, capsys):
    """And what the page says to do about it does it: `check` just after the refusal said «good» of the old one."""
    path = two.got(two.sent(json.dumps(STATION).encode()))
    newer = {**STATION, "nodes": {"participant": {"glyph": "[#]"}}}
    sent = two.sent(json.dumps(newer).encode())
    scenes = two.on("bob").parent / "scenes"
    capsys.readouterr()
    assert two.run("bob", "file", "get", sent, "--output", str(scenes)) == 1
    assert "already there and was not touched" in "".join(capsys.readouterr()) and json.loads(path.read_text()) == STATION
    path.rename(two.tmp / "mine.json")
    assert json.loads(two.got(sent).read_text()) == newer
    assert two.scene("bob", "check") == two.scene("bob", "use") == 0


def test_one_that_the_group_may_write_to_is_refused_with_the_way_out(two, capsys):
    """Ubuntu's umask, 002: what `file get` saves is then for the group to change after it was checked. Told how to mend it, and good after."""
    os.umask(0o002)
    path = two.got(two.sent(json.dumps(STATION).encode()))
    capsys.readouterr()
    refused = 0
    for _ in range(2):                                      # its folder, and the file
        if two.scene("bob", "check") == 0:
            break
        said, refused = "".join(capsys.readouterr()), refused + 1
        assert "others may write to" in said and "chmod go-w" in said, said
        where = said.split("chmod go-w ", 1)[1].split()[0]
        assert where in (str(path), str(path.parent))
        os.chmod(where, os.stat(where).st_mode & ~0o022)
    assert refused, "with nothing refused this passed as well"
    assert two.scene("bob", "use") == 0
