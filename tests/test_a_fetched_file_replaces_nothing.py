"""`collab file get` saves under a name that a peer chose, in the folder where the person works.

It wrote over whatever was there: a peer's `.envrc` replaced one's own without a word. And where the hub named no file,
the id was taken for its name, and `../escaped` was written one folder up.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from collab.client.hub_client import HubClient, HubError


def _hub(disposition, body=b"theirs"):
    from collab.compatibility import advertisement
    hub = HubClient("http://hub.test", "token")
    headers = {"content-disposition": disposition} if disposition is not None else {}
    hub._client = httpx.Client(transport=httpx.MockTransport(lambda request: (
        httpx.Response(200, stream=httpx.ByteStream(json.dumps(advertisement()).encode())) if request.url.path.endswith("/compatibility")
        else httpx.Response(200, headers=headers, stream=body if isinstance(body, httpx.SyncByteStream) else httpx.ByteStream(body)))))
    return hub


def _all(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file() or p.is_symlink() and p.exists()}


@pytest.mark.parametrize("there", ["a file", "a link to one", "a link to nothing"])
def test_a_file_that_is_there_is_not_replaced(tmp_path, there):
    here, mine = tmp_path / "here", tmp_path / "mine"
    here.mkdir()
    if there == "a file":
        (here / ".envrc").write_text("mine")
    else:
        if there == "a link to one":
            mine.write_text("mine")
        (here / ".envrc").symlink_to(mine)
    before = _all(tmp_path)
    with pytest.raises(HubError, match="is already there and was not touched.*--output"):
        _hub('attachment; filename=".envrc"').download_file("f_1", here)
    assert _all(tmp_path) == before


@pytest.mark.parametrize("disposition, file_id, saved", [
    ('attachment; filename="notes.txt"', "f_1", "notes.txt"), ('attachment; filename="../../up.txt"', "f_1", "up.txt"),
    ('attachment; filename="..\\\\up.txt"', "f_1", "up.txt"), ('attachment; filename=".."', "f_1", "f_1"),
    (None, "f_1", "f_1"), (None, "../escaped", "escaped"), (None, "a/../../escaped", "escaped")])
def test_it_is_saved_in_the_folder_and_nowhere_else(tmp_path, disposition, file_id, saved):
    here = tmp_path / "a" / "here"
    path, _ = _hub(disposition).download_file(file_id, here)
    assert path == here / saved and _all(tmp_path) == {f"a/here/{saved}": b"theirs"}


@pytest.mark.parametrize("file_id", ["..", "../", "a/.."])
def test_what_can_be_no_files_name_is_refused(tmp_path, file_id):
    with pytest.raises(HubError, match="download refused"):
        _hub(None).download_file(file_id, tmp_path / "here")
    assert _all(tmp_path) == {}


def test_half_a_file_is_not_left_in_the_way_of_the_next_try(tmp_path):
    def breaks():
        yield b"half"
        raise httpx.ReadError("gone")

    class Body(httpx.SyncByteStream):
        __iter__ = lambda self: breaks()                              # noqa: E731
    hub = _hub(None, Body())
    with pytest.raises(HubError, match="download failed"):
        hub.download_file("f_1", tmp_path)
    assert _all(tmp_path) == {}
    assert _hub(None).download_file("f_1", tmp_path)[0].read_bytes() == b"theirs"


def test_a_file_not_fetched_is_not_confirmed(live_server, tmp_path, monkeypatch, capsys):
    """Confirming is what deletes the host's only copy."""
    from collab import cli
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "out" / ".envrc"
    source.parent.mkdir()
    source.write_text("theirs")
    live_server["store"].add_participant("ann", "ann-token")
    live_server["store"].add_participant("bob", "bob-token")
    with HubClient(live_server["base"], "bob-token") as bob:
        record = bob.upload_file(source, to="ann")
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: SimpleNamespace(name="ann", dir=None, room="general"))
    monkeypatch.setattr(cli, "_client", lambda profile: HubClient(live_server["base"], "ann-token"))
    (tmp_path / ".envrc").write_text("mine")
    assert cli.main(["file", "get", record["id"]]) == 1
    assert "was not touched" in "".join(capsys.readouterr()) and (tmp_path / ".envrc").read_text() == "mine"
    assert cli.main(["file", "get", record["id"], "--output", "elsewhere"]) == 0
    assert (tmp_path / "elsewhere" / ".envrc").read_text() == "theirs"
