"""Start this Python on a file or module of ours, WITHOUT the folder it is started in.

`python -m` puts the folder one stands in first on `sys.path`, and `python FILE` the file's own. Ours stand in a
folder of somebody else's: a `json.py` there is then imported in place of Python's and runs as us. `-P` says «neither»,
from 3.11 on; 3.10, which collab supports, ends with «Unknown option: -P» and did nothing at all.

BY HAND THERE, AND NOT BY `-I`. That one leaves out `PYTHONPATH` and the person's own site folder too, which is where
collab itself lies for whoever runs it from a checkout or installed it with `pip install --user`: it would not find
itself. So a first line takes off the one entry that `-c` put there, before anything is imported that a folder could
stand in for (`sys` is built in), and `runpy` does then what `-m` and a file's name do.
"""
from __future__ import annotations

import sys

#: Whether this Python knows `-P`. A name of its own, so that a test holds the other way on every Python.
KNOWS_P = sys.version_info >= (3, 11)

_FIRST = "import sys; del sys.path[0]; import runpy; sys.argv = sys.argv[1:]; "
_MODULE = _FIRST + "runpy.run_module(sys.argv[0], run_name='__main__', alter_sys=True)"
_FILE = _FIRST + "runpy.run_path(sys.argv[0], run_name='__main__')"


def argv(*rest: str) -> list[str]:
    """The command line for `-m MODULE …` or `FILE …`, and nothing of Python's own options before them."""
    if KNOWS_P:
        return [sys.executable, "-P", *rest]
    if rest[0] == "-m":
        return [sys.executable, "-c", _MODULE, *rest[1:]]
    return [sys.executable, "-c", _FILE, *rest]


__all__ = ["KNOWS_P", "argv"]
