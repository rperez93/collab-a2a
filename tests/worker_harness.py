"""A fake `claude` for worker tests that need a REAL provider subprocess.

Those tests used a custom command adapter (`--agent command`) to run a small
script as the provider. A custom command is held now (R3.8: the worker runs on
the participant's own CLI), so they run the participant's own CLI instead —
through the real `claude` adapter path in `collab.worker_runtime`: argv, flags,
stdin prompt, stream-json decoding — with this stub standing in for the binary.

Use with the `claude_code_participant` fixture, which puts the stub's
directory first on PATH (and guards every real provider executable behind it).
"""
from __future__ import annotations

import json
import stat
import sys
from pathlib import Path


def claude_running(tmp_path: Path, argv: list[str]) -> Path:
    """Write a `claude` that answers each turn by running `argv`.

    The stub reads the prompt the runtime sends, hands the conversation input
    to `argv` on stdin exactly as a custom adapter received it, and wraps the
    JSON answer in the `result` record `claude --print` ends with. Anything
    that is not JSON is passed through unchanged, so a provider that answers
    badly still fails the way it did.
    """
    bin_dir = Path(tmp_path) / "fake-claude-bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "claude"
    stub.write_text(
        f"#!{sys.executable}\n"
        "import json, subprocess, sys\n"
        "prompt = sys.stdin.read()\n"
        "payload = prompt.split('\\nConversation input:\\n', 1)[1]\n"
        f"argv = {json.dumps(list(argv))}\n"
        "done = subprocess.run(argv, input=payload.encode(), capture_output=True)\n"
        "sys.stderr.write(done.stderr.decode(errors='replace'))\n"
        "if done.returncode:\n"
        "    sys.exit(done.returncode)\n"
        "try:\n"
        "    answer = json.loads(done.stdout)\n"
        "except ValueError:\n"
        "    sys.stdout.write(done.stdout.decode(errors='replace'))\n"
        "    sys.exit(0)\n"
        "print(json.dumps({'type': 'result', 'is_error': False, 'structured_output': answer}))\n")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return stub
