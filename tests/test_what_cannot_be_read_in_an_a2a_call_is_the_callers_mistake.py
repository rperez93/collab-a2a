"""A client that is told «internal error» asks again, and some for ever. By its 0.3 names the hub said so of every call whose content could
not be read – broken base64 in a file, half a character – and by either name of a collab part with a list where a name belongs. All of it
is the caller's to mend and is said so: `-32602`. What breaks in the hub is still the hub's, and is still `-32603`."""
from __future__ import annotations

import io
import json
import logging
from types import SimpleNamespace

import pytest
from a2a.utils.errors import InvalidParamsError

from collab.foreign_log import SaysNothingOfTheirs
from collab.protocol import Envelope
from collab.server import a2a_old_names
from collab.server.executor import ack_message

ADAPTER = a2a_old_names.JSONRPC03Adapter


def message(part=None, **more):
    return {"message": {"messageId": "m", "role": "user", "parts": [part or {"kind": "text", "text": "fine"}], **more}}


def call(client, headers, method, params, version="0.3", **more):
    """Every answer in it, and the raw text."""
    body = {"jsonrpc": "2.0", "id": 7, "method": method, "params": params, **more}
    r = client.post("/a2a", content=json.dumps({k: v for k, v in body.items() if v is not ...}),
                    headers={**headers, "A2A-Version": version, "Content-Type": "application/json"})
    assert r.status_code == 200, r.text
    if r.headers["content-type"].startswith("application/json"):
        return [r.json()]
    return [json.loads(line.removeprefix("data: ")) for line in r.text.splitlines() if line.startswith("data: ")]


def refusal(client, headers, *args, **more):
    [said] = call(client, headers, *args, **more)
    assert said["id"] == 7
    return said["error"]["code"]


def tracebacks(caplog):
    """Those of the SDK's own task are written for every message that is refused, by either name."""
    return [one for one in caplog.records if one.exc_info and not one.name.endswith("active_task")]


UNREADABLE = {"broken base64": {"kind": "file", "file": {"bytes": "a"}}, "half a character": {"kind": "text", "text": "\ud800"},
              "half a character in data": {"kind": "data", "data": {"a": "\ud800"}}, "a number too large": {"kind": "data", "data": {"a": 10 ** 400}}}


@pytest.mark.parametrize("params", [message(part) for part in UNREADABLE.values()] + [message(metadata={"a": "\ud800"}), {}, {"message": {}},
                                                                                      {"message": 7}], ids=[*UNREADABLE, "metadata", "no message", "an empty one", "no object"])
@pytest.mark.parametrize("method", ["message/send", "message/stream"])
def test_a_message_that_cannot_be_read_is_invalid_params(client, host_headers, caplog, method, params):
    assert refusal(client, host_headers, method, params) == -32602 and not tracebacks(caplog)


@pytest.mark.parametrize("method, params", [("tasks/get", {"id": "x", "historyLength": 2 ** 40}), ("tasks/get", {"id": "\ud800"}), ("tasks/get", {}),
                                            ("tasks/cancel", {"id": ["x"]}), ("tasks/resubscribe", {"id": "\ud800"}),
                                            ("tasks/pushNotificationConfig/set", {"taskId": "x"})])
def test_nor_can_a_call_about_a_task(client, host_headers, caplog, method, params):
    assert refusal(client, host_headers, method, params) == -32602 and not tracebacks(caplog)


def test_the_hubs_log_names_the_field_in_one_line_and_quotes_nothing(client, host_headers, caplog):
    """Whoever looks for why a client is refused has nothing else: the answer names no field."""
    refusal(client, host_headers, "message/send", message(role="zqmark"))
    [line] = [one.getMessage() for one in caplog.records if one.name == "collab.hub" and "0.3 name" in one.getMessage()]
    assert "answered -32602: ValidationError at params.message.role (" in line and "; POST /a2a, " in line
    assert "zqmark" not in line and "\n" not in line and len(line) < 500


def test_a_call_with_no_id_is_no_request_by_an_old_name_and_nothing_is_said(client, host_headers, caplog):
    [said] = call(client, host_headers, "message/send", message(), id=...)
    assert said["error"]["code"] == -32600 and said["id"] is None and not tracebacks(caplog)
    assert not [e for e in client.get("/ext/collab/v1/history", headers=host_headers).json()["events"] if e["kind"] == "chat"]


@pytest.mark.parametrize("old, new, params, theirs", [
    ("tasks/pushNotificationConfig/set", "CreateTaskPushNotificationConfig", {"taskId": "x", "pushNotificationConfig": {"url": "http://127.0.0.1:1"}}, {"taskId": "x", "url": "http://127.0.0.1:1"}),
    ("tasks/pushNotificationConfig/get", "GetTaskPushNotificationConfig", {"id": "x", "pushNotificationConfigId": "c"}, {"taskId": "x", "id": "c"}),
    ("tasks/pushNotificationConfig/delete", "DeleteTaskPushNotificationConfig", {"id": "x", "pushNotificationConfigId": "c"}, {"taskId": "x", "id": "c"})])
def test_push_notifications_are_refused_alike(client, host_headers, caplog, old, new, params, theirs):
    assert refusal(client, host_headers, old, params) == refusal(client, host_headers, new, theirs, "1.0") == -32003 and not tracebacks(caplog)


@pytest.mark.parametrize("method", ["message/send", "message/stream", "tasks/resubscribe"])
def test_an_old_name_with_the_new_version_is_refused_for_that(client, host_headers, method):
    """The stream's own check is this module's: without it a 1.0 client was answered in the shapes of 0.3."""
    assert refusal(client, host_headers, method, {"id": "x"} if method.startswith("tasks") else message(), "1.0") == -32009


# --- the collab part, by either name ---------------------------------------------------------------

@pytest.mark.parametrize("wrong", [{"to": ["bob"]}, {"to": {"a": 1}}, {"room": ["general"]}, {"thread": 7}, {"body": ["x"]}, {"body": {"a": float("nan")}},
                                   {"stats": 7}, {"seq": "x"}], ids=lambda one: json.dumps(one))
@pytest.mark.parametrize("method, version, role, more", [("message/send", "0.3", "user", {"kind": "data"}), ("SendMessage", "1.0", "ROLE_USER", {})])
def test_a_collab_part_that_cannot_be_read_is_the_callers_mistake_by_either_name(client, host_headers, method, version, role, more, wrong):
    part = {**more, "data": {"collab": "v1", "kind": "chat", "text": "hello", **wrong}}
    assert refusal(client, host_headers, method, message(part, role=role), version) == -32602
    assert not [e for e in client.get("/ext/collab/v1/history", headers=host_headers).json()["events"] if e["kind"] == "chat"]


# --- what is the hub's ------------------------------------------------------------------------------

@pytest.mark.parametrize("method, name", [("message/send", "on_message_send"), ("message/stream", "on_message_send_stream")])
def test_a_fault_of_the_hubs_own_is_still_said_to_be_one(client, host_headers, monkeypatch, method, name):
    """The same kind of error as a content that cannot be read, raised after it was: the caller could mend nothing."""
    async def breaks(*_):
        raise ValueError("ours")

    async def breaks_in_a_stream(*_):
        raise ValueError("ours")
        yield
    monkeypatch.setattr(client.app.state.a2a_handler, name, breaks_in_a_stream if name.endswith("stream") else breaks)
    assert refusal(client, host_headers, method, message()) == -32603


def _stream(monkeypatch, client, error):
    async def two_and_then(*_):
        for seq in (1, 2):
            yield ack_message(Envelope(kind="chat", seq=seq))
        raise error
    monkeypatch.setattr(client.app.state.a2a_handler, "on_message_send_stream", two_and_then)


@pytest.mark.parametrize("error, code", [(InvalidParamsError(message="not this"), -32602), (ValueError("ours"), -32603)])
def test_a_stream_gives_every_event_and_then_says_how_it_ended(client, host_headers, monkeypatch, error, code):
    """Its head has gone out: an end without a word reads as a stream that was complete."""
    _stream(monkeypatch, client, error)
    first, second, last = call(client, host_headers, "message/stream", message())
    assert [one["result"]["parts"][0]["data"]["seq"] for one in (first, second)] == [1, 2]
    assert last["error"]["code"] == code and last["id"] == 7 and "ours" not in json.dumps(last)


def test_a_megabyte_of_somebodys_in_such_an_error_is_not_in_the_hubs_log(client, host_headers, monkeypatch):
    """The line was written as `collab.hub`, and only lines of the SDK's have their text taken out (`foreign_log`)."""
    written = io.StringIO()
    handler = logging.StreamHandler(written)
    handler.addFilter(SaysNothingOfTheirs())
    logging.getLogger().addHandler(handler)
    try:
        _stream(monkeypatch, client, ValueError("zqmark " * 150_000))
        call(client, host_headers, "message/stream", message())
    finally:
        logging.getLogger().removeHandler(handler)
    said = written.getvalue()
    assert "zqmark" not in said and len(said) < 2_000 and "a2a.collab.old_names" in said and "ValueError" in said, said[:500]


def test_an_sdk_of_another_shape_is_refused_at_the_start_and_not_half_used():
    """With a later one the adapter may answer rightly by itself, and this would put the old one's shape in its place, unseen."""
    route = SimpleNamespace(endpoint=SimpleNamespace(__self__=SimpleNamespace(_v03_adapter=object())))
    with pytest.raises(RuntimeError, match="no longer answers"):
        a2a_old_names.use([route], None)


def test_every_old_name_that_the_sdk_takes_is_read_beforehand():
    """One that is not in the list would be an internal error for every call."""
    assert set(a2a_old_names.CONVERTED_BY) == set(ADAPTER.METHOD_TO_MODEL)
