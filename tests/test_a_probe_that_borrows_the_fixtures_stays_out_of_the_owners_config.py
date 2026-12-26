"""A file that takes the suite's fixtures by a star import still never touches the owner's config.

`from conftest import *` skips every name beginning with «_», and the fixture
that moves the config, the peers registry and the station folders away from
`~/.config/collab/` is `_never_the_machines_own_config`. A reviewer's probe
files did exactly that on 2026-12-22 and wrote a station's remote-launch file
into the owner's own folder. The floor is laid when conftest is imported.
"""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

TESTS = Path(__file__).resolve().parent
SRC = TESTS.parent / "src"


def _run(code: str, tmp_path: Path, **extra: str) -> str:
    env = {key: value for key, value in os.environ.items() if not key.startswith("COLLAB_")}
    env.update(PYTHONPATH=f"{SRC}{os.pathsep}{TESTS}", HOME=str(tmp_path / "home"), **extra)
    (tmp_path / "home").mkdir(exist_ok=True)
    done = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    return done.stdout


PROBE = """
    from conftest import *          # the import that dropped the guard
    from pathlib import Path
    from collab import config
    from collab.client.station_ipc import station_dir
    home = Path.home()
    for path in (config.global_config_path(), config.state_root(), station_dir("s_test", create=False)):
        print(int(home in Path(path).resolve().parents), path)
"""


def test_a_star_import_of_the_fixtures_leaves_every_path_outside_the_home(tmp_path):
    """Before the floor, all three paths printed here were under the home folder."""
    lines = _run(PROBE, tmp_path).split("\n")
    rows = [line for line in lines if line[:2] in ("0 ", "1 ")]
    assert len(rows) == 3, lines
    assert all(row.startswith("0 ") for row in rows), rows


def test_a_config_somebody_chose_is_left_alone(tmp_path):
    """The floor is for the case nobody thought about; a run that names its own config keeps it."""
    chosen = str(tmp_path / "mine" / "config.json")
    out = _run("import conftest, os; print(os.environ['COLLAB_CONFIG'])", tmp_path, COLLAB_CONFIG=chosen)
    assert out.strip().endswith(chosen)
