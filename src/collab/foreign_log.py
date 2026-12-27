"""What the A2A SDK writes into the hub's log, without a word of what somebody sent.

It quotes what it could not read: «input_value='…'» in a traceback at ERROR, the same again as «Data=…», the header that
named a version, a call's id. `collab logs` prints that file, and a person may paste it anywhere. Shown with 2.5.0: a word
in the role of a message that is none was in the log.

NOTHING OF ITS TEXT IS KEPT, from whichever of its loggers it comes. Sixty places in it write, some of them by a sentence
that is already put together, and the next version brings others: a list of those that quote would be right for one of them.
What is kept is what a person looks for a fault with: where in the SDK it was written, the code of the answer, the kind of
the error and where it came from, the NAME of the field where that is one of A2A's own, and of the request its way and size.
Read on the handler and not on a logger, since a logger's filter does not see what those below it write.
"""
from __future__ import annotations

import contextvars
import logging
import re
import traceback
from pathlib import Path
from typing import Any

#: The request that is being answered: (method, way, size). Set where it comes in (`server.app.TokenGate`).
ASKED: contextvars.ContextVar[tuple[str, str, str] | None] = contextvars.ContextVar("collab_asked", default=None)

#: A2A's own names. Any other is the sender's word: the key of a field that there is not.
FIELDS = frozenset("""jsonrpc id method params message messageId message_id contextId context_id taskId task_id role parts text data raw url
 kind mediaType media_type filename file metadata extensions referenceTaskIds reference_task_ids configuration acceptedOutputModes blocking
 returnImmediately historyLength pushNotificationConfig tenant name bytes uri mimeType""".split())


def asked(scope: dict[str, Any]) -> None:
    """Of a request, what may be said of it: a way with its first segment alone, and how much its head says it weighs."""
    size = next((value.decode("latin-1") for name, value in scope.get("headers") or () if name == b"content-length"), "")
    way = str(scope.get("path") or "").split("/")
    first = f"/{way[1]}" if len(way) > 1 and way[1] in ("a2a", "rest") else "/…"
    method = scope.get("method")
    ASKED.set((method if method in ("GET", "POST", "DELETE", "PUT", "PATCH") else "?", first + ("/…" if len(way) > 2 else ""),
               size if size.isdecimal() and len(size) < 16 else "?"))


def _fields(error: BaseException) -> str:
    """The names of the fields that could not be read, as pydantic and protobuf say them."""
    try:
        paths = [one["loc"] for one in error.errors(include_url=False, include_context=False, include_input=False)][:4]     # type: ignore[attr-defined]
    except Exception:                               # noqa: BLE001 – it is no error of pydantic's
        paths = [re.findall(r"Failed to parse (\w{1,40}) field", str(error)[:2000])]
    said = [".".join(str(part) if isinstance(part, int) or part in FIELDS else "…" for part in path) for path in paths if path]
    return " at " + ", ".join(dict.fromkeys(said)) if said else ""


def _came_from(error: BaseException) -> str:
    return " < ".join(f"{Path(at.filename).name}:{at.lineno} {at.name}" for at in reversed(traceback.extract_tb(error.__traceback__)[-4:]))


def described(error: BaseException) -> str:
    """The kind of an error, the field, and where it came from. Nothing of its text, which may quote what somebody sent."""
    return f"{type(error).__name__}{_fields(error)} ({_came_from(error)})"


def of_which_request() -> str:
    return "; %s %s, %s bytes" % request if (request := ASKED.get()) else ""


class SaysNothingOfTheirs(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.name.split(".")[0] != "a2a":
            return True
        try:
            said = f"A2A SDK, {record.name}:{record.lineno} {record.funcName}"
            args = record.args if isinstance(record.args, tuple) else ()
            if codes := [a for a in args if type(a) is int and -32768 <= a <= -32000]:
                said += f", answered {codes[0]}"
            if isinstance(error := record.exc_info[1] if record.exc_info else None, BaseException):
                said += f": {described(error)}"
            said += of_which_request()
        except Exception:                           # noqa: BLE001 – a log line is worth no request, and its text is not let by
            said = "A2A SDK, something that could not be described"
        record.msg, record.args, record.exc_info, record.exc_text, record.stack_info = said, None, None, None, None
        return True


def bind() -> None:
    """From here on, for this process: after its log is set up, since that puts other handlers in the place of those that were
    there. THE HUB'S ALONE, which is where that SDK runs. In `setup_logging` it was one more file that every listener reads
    from the disk as it starts, and one whose disk was silent waited for it."""
    for handler in logging.getLogger().handlers:
        if not any(isinstance(one, SaysNothingOfTheirs) for one in handler.filters):
            handler.addFilter(SaysNothingOfTheirs())


__all__ = ["ASKED", "SaysNothingOfTheirs", "asked", "bind", "described", "of_which_request"]
