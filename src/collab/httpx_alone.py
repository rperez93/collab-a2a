"""`import httpx` without its command line. Imported first of all by a listener (`daemon_main`), for the effect of it.

httpx/__init__.py ends its imports with `from ._main import main` under a `try … except ImportError`: a command to fetch an
address from a shell, which needs click, pygments and rich. Where those are installed – other packages bring them, click comes
with uvicorn and so with collab – every `import httpx` loads all three. NO LINE OF COLLAB USES ANY OF THEM, and a listener keeps
them for days: 4.9 MiB of its own memory two minutes after its start (33.73 without, 38.64 with, on one hub), of the 60 MB it is
held to. One that has nothing to do stood at 55.3 MiB whole after ten minutes, and the limit is 57.2.

SAID TO PYTHON AND NOT TO HTTPX, which has no setting for it: None in `sys.modules` makes an import of that name fail at once. httpx
takes it for a machine without the three, a case it provides for, and puts a `main` there that says so. The mark is taken out
again, so whoever imports `httpx._main` by its name later still gets it.

WHAT HAPPENS IF HTTPX CHANGES. Without such a module, nothing: the mark names nobody. If it no longer minds the failure, the import
is made again as anybody makes it, and the listener is as large as it was, and runs. What was already imported stays as it is.

FOR A LISTENER ALONE. The commands and the dashboard import httpx late or not at all, and end; the hub was not measured.
"""
from __future__ import annotations

import sys

_COMMAND_LINE = "httpx._main"

if "httpx" not in sys.modules and _COMMAND_LINE not in sys.modules:
    sys.modules[_COMMAND_LINE] = None                        # type: ignore[assignment]
    try:
        import httpx  # noqa: F401
    except ImportError:
        pass                                                 # as anybody makes it, by whoever needs it next
    finally:
        if sys.modules.get(_COMMAND_LINE, ...) is None:
            del sys.modules[_COMMAND_LINE]
