"""Start this Python on a file or module of ours, WITHOUT the folder it is started in.

`python -m` puts the folder one stands in first on `sys.path`, and `python FILE` the file's own. Ours stand in a
folder of somebody else's: a `json.py` there is then imported in place of Python's and runs as us. The listener stands
in the repository, so whoever could put a file into one that somebody else clones ran code as them; and a repository
that merely HAS a `json.py` of its own could have no listener. `-P` says «neither», from 3.11 on; 3.10, which collab
supports, ends with «Unknown option: -P».

BY HAND THERE, AND NOT BY `-I`. That one leaves out `PYTHONPATH` and the person's own site folder too, which is where
collab itself lies for whoever runs it from a checkout or installed it with `pip install --user`: it would not find
itself. So a first line takes off the one entry that `-c` put there, before anything is imported that a folder could
stand in for (`sys` is built in), and `runpy` does then what `-m` and a file's name do.

WHAT RUNS ON BY ITSELF IS STARTED IN ANOTHER WAY (`detached`): the listener, the hub, the proxy, the standby, the
station, the collector of a log. Those are known by their words, `-m collab.daemon_main SESSION`, to 2.5.0 too, which
may be installed beside this one: a command of it that a woken agent types asks whether it stands under a listener, and
one it does not know for that makes the listener follow that agent, and stop two minutes after its turn. So their words
stay as they were, and the environment says it: `PYTHONSAFEPATH`, which Python reads as it begins. NOT FOR LONGER: every
program that ours start would inherit it, the person's agents among them, and `python3 tools/report.py` finds no module
beside it there. The process takes it out again (`restore`). On 3.10 there is no such variable, and the words are the
first line's: this version knows them (`module`), and 2.5.0 does not.

`PYTHONPATH` IS THE OTHER WAY IN (`environment`): `export PYTHONPATH=$PYTHONPATH:/x` makes an empty entry where there
was none, and an empty one is the folder one stands in.
"""
from __future__ import annotations

import os
import sys
from typing import Mapping, Sequence

#: Whether this Python knows `-P`. A name of its own, so that a test holds the other way on every Python.
KNOWS_P = sys.version_info >= (3, 11)

_FIRST = "import sys; sys.path[:1] = [p for p in sys.path[:1] if p]; import runpy; "
#: `-m` stands in the words after it as well, for whoever looks for `-m collab.daemon_main SESSION` among the processes.
_MODULE = _FIRST + "sys.argv = sys.argv[2:]; runpy.run_module(sys.argv[0], run_name='__main__', alter_sys=True)"
_FILE = _FIRST + "sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"

#: The person's own `PYTHONPATH`, on its way through a process of ours to what that one starts for them.
HANDED = "COLLAB_PYTHONPATH_AS_IT_WAS"

#: That `PYTHONSAFEPATH` is ours, and not the person's own, who may have it set for everything.
SAFE = "COLLAB_PYTHONSAFEPATH_IS_OURS"


def argv(*rest: str) -> list[str]:
    """The command line for `-m MODULE …` or `FILE …`, and nothing of Python's own options before them."""
    if KNOWS_P:
        return [sys.executable, "-P", *rest]
    if rest[0] == "-m":
        return [sys.executable, "-c", _MODULE, *rest]
    return [sys.executable, "-c", _FILE, *rest]


def detached(*rest: str, env: Mapping[str, str], folder: object = None) -> tuple[list[str], dict[str, str]]:
    """The command line and the environment of a process of ours that runs on by itself, for `-m MODULE …`. The module
    calls `restore` where it runs as a program."""
    env = environment(env, folder)
    if not KNOWS_P:
        return argv(*rest), env
    if not env.get("PYTHONSAFEPATH"):
        env |= {"PYTHONSAFEPATH": "1", SAFE: "1"}
    return [sys.executable, *rest], env


def module(words: Sequence[str]) -> str:
    """The module that this command line runs, "" for none: in the words of `argv`, on either Python, and in those of
    2.5.0 and older, whose processes may still be running. Words that were split at each blank (`ps`) will do."""
    rest = " ".join(words[1:])
    for before in ("-m ", "-P -m ", f"-c {_MODULE} -m "):
        if rest.startswith(before):
            return rest[len(before):].partition(" ")[0]
    return ""


def _repository(folder: str) -> str:
    """The repository around it, "" for none. By its `.git` and not by asking git: this is asked at every start."""
    while not os.path.exists(os.path.join(folder, ".git")):
        folder, below = os.path.dirname(folder), folder
        if folder == below:
            return ""
    return folder


def _tree() -> str:
    """The folder this collab was loaded from where that is a tree of its own – a checkout, an editable install, an
    unpacked archive – and "" for an installed copy, which every Python of that install finds by itself."""
    ours = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    return "" if os.path.basename(ours) in ("site-packages", "dist-packages") else ours


#: What this process was itself started without: not for the next one either, which may stand somewhere else.
_left_out: set[str] = set()


def environment(base: Mapping[str, str] | None = None, folder: object = None) -> dict[str, str]:
    """`base` for a process of ours that starts in `folder`: `PYTHONPATH` without what is empty, relative, that folder
    or the one we stand in ourselves, or in the repository around either. What was there is handed on (`HANDED`), and
    the process puts it back for what it starts itself (`restore`).

    BOTH FOLDERS: the station is given one of its own, and its `PYTHONPATH` is still that of whoever typed in a repository.

    A TREE NAMES ITSELF, by its whole path, wherever it lies and however it was found. `cd src && python -m collab.cli
    host` found collab in the folder that is taken away here, and its hub ended with «No module named 'collab'»; and a
    listener, which stands elsewhere and has put the environment back, has to find it for a hub again. An installed copy
    is not named: its folder holds everything else that is installed, and would come before Python's own modules."""
    env = dict(os.environ if base is None else base)
    for name in (HANDED, SAFE):
        env.pop(name, None)
    was, tree = env.get("PYTHONPATH"), _tree()
    if not was and not tree:
        return env
    try:
        stands = os.getcwd()
    except OSError:                                         # it was deleted under us, and that stops no start
        stands = None
    here = {os.path.realpath(str(one)) for one in (stands, folder) if one is not None}
    around = [one.rstrip(os.sep) + os.sep for one in map(_repository, here) if one]
    kept = [tree] if tree else []
    for entry in (was or "").split(os.pathsep):
        if not os.path.isabs(entry) or entry in _left_out:
            continue
        real = os.path.realpath(entry)                      # a link into the repository is a way into it
        if (real not in (tree, *here)
                and not any((real + os.sep).startswith(one) for one in around)):
            kept.append(entry)
    said = os.pathsep.join(kept)
    if said != (was or ""):
        env[HANDED] = was or ""
        env["PYTHONPATH"] = said
        if not said:
            del env["PYTHONPATH"]
    return env


def restore() -> None:
    """In a process that was started so, once it has loaded what it is: the person's own environment again."""
    if os.environ.pop(SAFE, None) is not None:
        os.environ.pop("PYTHONSAFEPATH", None)
    was = os.environ.pop(HANDED, None)
    if was is None:
        return
    _left_out.update(set(was.split(os.pathsep)) - set(os.environ.pop("PYTHONPATH", "").split(os.pathsep)))
    if was:                                                 # an empty one was none
        os.environ["PYTHONPATH"] = was


__all__ = ["HANDED", "KNOWS_P", "SAFE", "argv", "detached", "environment", "module", "restore"]
