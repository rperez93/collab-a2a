"""The A2A calls by their names of 0.3, refused as the same calls by their names of 1.0 are.

The SDK in use answers every refusal of a 0.3 call – `tasks/get`, a message that is too long – with `-32603`, «internal
error», and writes a traceback into the hub's log for each. The caller reads that the hub is broken and may ask for ever,
where the 1.0 name says `-32004`, «not supported», or `-32602`; and the log fills with faults that are none. The SDK
does this right from 1.3.0 on (docs/a2a-decision.md); with that version this module goes.
"""
from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator

from a2a.compat.v0_3.jsonrpc_adapter import JSONRPC03Adapter
from a2a.utils import constants
from a2a.utils.errors import JSON_RPC_ERROR_CODE_MAP, A2AError, InternalError
from a2a.utils.version_validator import validate_version
from sse_starlette.sse import EventSourceResponse
from starlette.responses import JSONResponse, Response

logger = logging.getLogger("collab.hub")


def _refused(request_id: str | int | None, error: A2AError) -> dict[str, Any]:
    code = next((JSON_RPC_ERROR_CODE_MAP[kind] for kind in type(error).__mro__ if kind in JSON_RPC_ERROR_CODE_MAP), -32603)
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": str(error)}}


class OldNames(JSONRPC03Adapter):
    """The SDK's adapter; a refusal of the handler's is an answer here and no fault."""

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
