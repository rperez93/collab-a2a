"""A bounded JSON GET for the dashboard's background reads, without httpx.

WHY NOT `HubClient`. The dashboard's ten-second polls and its one read at open
(private intake, the session's record) were the first thing in the viewer to
import httpx – 9.9 MB resident – and to build an httpx client with the system
CA bundle – another 4.7 MB. The idle 8-participant dashboard went from 33 MiB
to 46–52 MiB (bisected to 4447ace1, the intake poll) and past the plan's
45 MiB (4.13). The standard library's `urllib` and `ssl` cost 2.7 MB here.

The same bounds as `HubClient._bounded_request`: the answer is read in chunks
and refused past `maximum` bytes; the whole exchange has a deadline checked
between chunks; redirects are not followed (a hub that redirects is not
answering); the protocol headers are the client's own (`request_headers`);
the secure local route's pinned certificate comes from `routes.options`, the
same choice `HubClient` makes, and a plain `http://` address builds no TLS
context at all.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


class LightError(RuntimeError):
    """The read did not give an answer: unreachable, refused (`status`), or too large."""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


#: Bytes read per chunk.
CHUNK = 64 * 1024


def get_json(profile: Any, path: str, *, params: dict[str, Any] | None = None, maximum: int,
             timeout: float = 5.0, deadline: float = 15.0) -> Any:
    """GET `path` on this profile's hub, as JSON. Raises `LightError`, never anything else."""
    from ..compatibility import request_headers
    url = str(getattr(profile, "url", "") or "").rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    if not url.startswith(("http://", "https://")):
        raise LightError("not an http(s) address")
    handlers: list[Any] = [_NoRedirect()]
    if url.startswith("https://"):
        import ssl
        context = None
        try:
            from ..routes import options
            context = options(profile).get("verify")
        except Exception:  # noqa: BLE001 – no route record: the default context below
            context = None
        if not isinstance(context, ssl.SSLContext):
            context = ssl.create_default_context()
        handlers.append(urllib.request.HTTPSHandler(context=context))
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(url, headers=request_headers(
        getattr(profile, "token", "") or None, extra={"Accept": "application/json",
                                                      "Accept-Encoding": "identity"}))
    until = time.monotonic() + deadline
    data = bytearray()
    try:
        with opener.open(request, timeout=timeout) as response:
            if response.headers.get("Content-Encoding", "identity") != "identity":
                raise LightError("the hub sent a compressed answer")
            while True:
                if time.monotonic() > until:
                    raise LightError(f"no whole answer in {deadline:g} s")
                # read1, NOT read: `read(n)` waits until n bytes or the end, so a
                # hub sending a byte at a time kept it past any deadline (probed).
                chunk = response.read1(CHUNK) if hasattr(response, "read1") else response.read(CHUNK)
                if not chunk:
                    break
                if len(data) + len(chunk) > maximum:
                    raise LightError(f"answer over {maximum // 1024} KiB")
                data.extend(chunk)
    except urllib.error.HTTPError as exc:
        try:
            said = exc.read(4096).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            said = ""
        raise LightError(f"failed ({exc.code}): {said}", exc.code) from None
    except LightError:
        raise
    except Exception as exc:  # noqa: BLE001 – unreachable, reset, TLS, timeout: no answer
        raise LightError(f"no answer ({type(exc).__name__})") from None
    try:
        return json.loads(bytes(data))
    except (ValueError, RecursionError) as exc:
        raise LightError(f"not JSON ({type(exc).__name__})") from None
