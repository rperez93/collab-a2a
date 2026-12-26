"""The A2A SDK's own client, which knows nothing of collab, against a real hub (docs/compatibility.md).

Until this nobody had tried whether a client that is not ours works here at all.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from a2a.client import A2AClientError, ClientConfig, create_client
from a2a.types import (CancelTaskRequest, GetTaskRequest, ListTasksRequest, Message, Part, Role, SendMessageRequest,
                       SubscribeToTaskRequest)
from a2a.utils.errors import UnsupportedOperationError

from collab.server.app import create_app
from collab.server.store import Store
from test_a_member_comes_back_at_an_address_only_its_host_can_name import Served

TOKEN = {"Authorization": "Bearer bob-token"}


@pytest.fixture()
def hub(tmp_path):
    store = Store(tmp_path / "hub.db")
    store.add_participant("bob", "bob-token")
    served = Served(lambda url: create_app(store=store, session_id="s_test", host_name="alice", public_url=url))
    served.store = store
    yield served
    served.close()
    store.close()


def _with_the_client(hub, headers, work, streaming=True):
    async def run():
        async with httpx.AsyncClient(headers=headers, timeout=20) as http:
            # It reads the card first, by itself, and goes where that says.
            return await work(await create_client(hub.url, ClientConfig(httpx_client=http, streaming=streaming)))
    return asyncio.run(run())


async def _says(client, text="from a client of somebody else's"):
    asked = SendMessageRequest(message=Message(message_id="m1", role=Role.ROLE_USER, parts=[Part(text=text)]))
    return [answer async for answer in client.send_message(asked)]


def _named_on_the_card(hub):
    card = httpx.get(f"{hub.url}/.well-known/agent-card.json", timeout=20).json()
    return card["capabilities"]["extensions"][0]["params"]["headers"]


@pytest.mark.parametrize("streaming", [True, False])
def test_with_the_headers_the_card_names_it_speaks_in_the_session(hub, streaming):
    (answer,) = _with_the_client(hub, {**TOKEN, **_named_on_the_card(hub)}, _says, streaming)
    assert answer.message.parts[0].data.struct_value["seq"] == 1
    (said,) = hub.store.history(limit=5)
    assert (said.sender, said.text, said.room) == ("bob", "from a client of somebody else's", "general")


def test_it_is_told_that_the_tasks_are_elsewhere(hub):
    async def asks(client):
        for ask in (lambda: client.get_task(GetTaskRequest(id="T_1")), lambda: client.list_tasks(ListTasksRequest()),
                    lambda: client.cancel_task(CancelTaskRequest(id="T_1"))):
            with pytest.raises(UnsupportedOperationError, match="/ext/collab/v1/tasks"):
                await ask()
        with pytest.raises(NotImplementedError):                    # its own word: the card offers no streaming
            [x async for x in client.subscribe(SubscribeToTaskRequest(id="T_1"))]
    _with_the_client(hub, {**TOKEN, **_named_on_the_card(hub)}, asks)


@pytest.mark.parametrize("headers, status", [(TOKEN, "426"), ({}, "401"), ({"Authorization": "Bearer nobody"}, "401")],
                         ids=["the token alone", "no token", "a wrong token"])
def test_without_them_it_finds_the_card_and_nothing_else(hub, headers, status):
    async def tries(client):
        with pytest.raises(A2AClientError, match=status):
            await _says(client)
    _with_the_client(hub, headers, tries)
    assert hub.store.max_seq() == 0
