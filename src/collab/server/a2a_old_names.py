"""The A2A calls by their names of 0.3, refused as the same calls by their names of 1.0 are.

The SDK in use answers every refusal of a 0.3 call – `tasks/get`, a message that is too long – with `-32603`, «internal
error», and writes a traceback into the hub's log for each. The caller reads that the hub is broken and may ask for ever,
where the 1.0 name says `-32004`, «not supported», or `-32602`; and the log fills with faults that are none. The SDK
does this right from 1.3.0 on (docs/a2a-decision.md); with that version this module goes.

WHAT CANNOT BE READ is the caller's too: params with a field missing, a file whose base64 is broken, half a character. The SDK turns
a 0.3 call into one of 1.0 in the middle of answering it, and its failure there was an internal error like any other. So it is
read here once beforehand, and only that: whatever breaks in the hub after it is still said to be the hub's. Read twice, then:
measured, 0.01 ms for a message of 8,000 characters, 2.3 ms for a file of a megabyte, 60 ms for a megabyte of data in 70,000 pieces.

A call that cannot be read has one line in the hub's log, which says which field it was and quotes nothing; one that is refused has
none. For a message that is refused the SDK's own task still writes two tracebacks, by either name.
"""
from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator

from a2a.compat.v0_3 import conversions
from a2a.compat.v0_3.jsonrpc_adapter import JSONRPC03Adapter
from a2a.utils import constants
from a2a.utils.errors import JSON_RPC_ERROR_CODE_MAP, A2AError, InternalError, InvalidParamsError, InvalidRequestError
from a2a.utils.version_validator import validate_version
from pydantic import ValidationError
from sse_starlette.sse import EventSourceResponse
from starlette.responses import JSONResponse, Response

from ..foreign_log import described, of_which_request

#: BY A NAME BELOW THE SDK'S, and not as the hub: what breaks while it converts an answer may quote what somebody sent, and only
#: lines of `a2a` have their text taken out before they are in the hub's log (`collab.foreign_log`).
logger = logging.getLogger("a2a.collab.old_names")
#: And as the hub what is put together here, of which every word is ours.
ours = logging.getLogger("collab.hub")

#: What turns the params of each into those of 1.0. The SDK's own functions, which its handler calls again.
CONVERTED_BY = {
    "message/send": conversions.to_core_send_message_request,
    "message/stream": conversions.to_core_send_message_request,
    "tasks/get": conversions.to_core_get_task_request,
    "tasks/cancel": conversions.to_core_cancel_task_request,
    "tasks/resubscribe": conversions.to_core_subscribe_to_task_request,
    "tasks/pushNotificationConfig/set": conversions.to_core_create_task_push_notification_config_request,
    "tasks/pushNotificationConfig/get": conversions.to_core_get_task_push_notification_config_request,
    "tasks/pushNotificationConfig/list": conversions.to_core_list_task_push_notification_config_request,
    "tasks/pushNotificationConfig/delete": conversions.to_core_delete_task_push_notification_config_request,
    "agent/getAuthenticatedExtendedCard": conversions.to_core_get_extended_agent_card_request,
}


def _refused(request_id: str | int | None, error: A2AError) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": JSON_RPC_ERROR_CODE_MAP.get(type(error), -32603), "message": str(error)}}


class OldNames(JSONRPC03Adapter):
    """The SDK's adapter; a refusal of the handler's is an answer here and no fault."""

    async def handle_request(self, request_id: Any, method: str, body: dict[str, Any], request: Any) -> Response:
        try:
            CONVERTED_BY[method](self.METHOD_TO_MODEL[method].model_validate(body))
        except Exception as error:                      # noqa: BLE001 – a pure function of what was sent: `ValueError`, `OverflowError`, `ParseError`, …
            wrong: A2AError = InvalidParamsError()
            if isinstance(error, ValidationError) and any(one["loc"][:1] != ("params",) for one in error.errors(
                    include_url=False, include_context=False, include_input=False)):
                wrong = InvalidRequestError()           # the call itself, and not what it asks: one with no id
            answer = _refused(request_id, wrong)
            ours.warning("an A2A call by a 0.3 name cannot be read, answered %d: %s%s", answer["error"]["code"], described(error), of_which_request())
            return JSONResponse(answer)
        return await super().handle_request(request_id, method, body, request)

    async def _process_non_streaming_request(self, request_id: Any, request_obj: Any, context: Any) -> JSONResponse:
        try:
            return await super()._process_non_streaming_request(request_id, request_obj, context)
        except A2AError as error:
            return JSONResponse(_refused(request_id, error))

    async def _process_streaming_request(self, request_id: Any, request_obj: Any, context: Any) -> Response:
        """THE FIRST EVENT IS WAITED FOR before anything is answered: a call that is refused is refused at once, as its 1.0
        name is, and not by a stream with one error in it. Of ours there is one event in all."""
        try:
            events = await self._events(request_obj, context)
            first = await anext(events, None)
        except A2AError as error:
            return JSONResponse(_refused(request_id, error))

        async def stream() -> AsyncIterator[dict[str, str]]:
            if first is None:
                return
            yield {"data": first.model_dump_json(by_alias=True, exclude_none=True)}
            try:
                async for event in events:
                    yield {"data": event.model_dump_json(by_alias=True, exclude_none=True)}
            except Exception as error:                  # noqa: BLE001 – its head has gone out: said in the stream
                if not isinstance(error, A2AError):
                    logger.exception("an A2A stream ended in an error")
                    error = InternalError()
                yield {"data": json.dumps(_refused(request_id, error))}
        return EventSourceResponse(stream())

    @validate_version(constants.PROTOCOL_VERSION_0_3)
    async def _events(self, request_obj: Any, context: Any) -> Any:
        return (self.handler.on_subscribe_to_task if request_obj.method == "tasks/resubscribe" else
                self.handler.on_message_send_stream)(request_obj, context)


def use(routes: list[Any], handler: Any) -> None:
    """Put it in place of the SDK's own, in routes that `create_jsonrpc_routes` made with 0.3 allowed."""
    for route in routes:
        dispatcher = route.endpoint.__self__
        if type(dispatcher._v03_adapter) is not JSONRPC03Adapter:
            raise RuntimeError("the A2A SDK no longer answers the 0.3 names as this module knows it")
        dispatcher._v03_adapter = OldNames(http_handler=handler)


__all__ = ["OldNames", "use"]
