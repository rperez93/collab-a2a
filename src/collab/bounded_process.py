"""One run of a provider's program, bounded: its output, its result file, its time, its children.

What the conversation worker has always run its model calls through
(`worker_runtime`), on its own so that the reasoner's calls (R3.6) go through
the same code with limits of their own. Remote delivery and the usage command
use it too.

THE ERROR KEEPS ITS NAME, `WorkerRuntimeError`, and its words: `worker.log`
records the class, and the worker reads some of the messages.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import re
import signal

#: The worker's own: everything both pipes carry, and the result file.
MAX_OUTPUT_BYTES = 256 * 1024
MAX_RESULT_BYTES = 64 * 1024

#: How long the pipes of a program that has ended may stay open. What it wrote is in them
#: and is read in milliseconds; what is waited for longer is somebody else who holds them:
#: a child that made a session of its own, which ending the group does not reach. Without
#: a limit a run lasted as long as that child did, whatever its deadline (review R10C-7).
DRAIN_SECONDS = 2.0

logger = logging.getLogger(__name__)


class WorkerRuntimeError(RuntimeError):
    """A turn failed without consuming inbox messages or sending proposals."""

    def __init__(self, message: str, *, kind: str = "", retry_after: float = 0.0):
        super().__init__(message)
        self.kind, self.retry_after = kind, retry_after


#: Provider stderr is read for its CLASS only: never stored, never shown.
EXIT_CLASSES = (
    ("rate_limit", re.compile(r"rate.?limit|\b429\b|too many requests|usage limit|quota exceeded|overloaded", re.I)),
    ("auth", re.compile(r"\b(401|403)\b|unauthori[sz]ed|not logged in|please (run )?/?log ?in|authenticat|invalid api key|credential", re.I)),
    ("model", re.compile(r"model\b[^\n]{0,40}\b(not found|not available|unknown|invalid|does not exist)|unknown model", re.I)),
    ("network", re.compile(r"ECONN\w*|ETIMEDOUT|ENOTFOUND|getaddrinfo|connection (refused|reset)"
                           r"|\b(HTTP|status)\s*5\d\d\b|\b5\d\d (internal|bad gateway|service unavailable)", re.I)),
)
RETRY_AFTER = re.compile(r"(?:retry|try again)[^\n]{0,20}?\b(\d{1,5})\s*(s|sec|secs|seconds|m|min|mins|minutes|h|hr|hrs|hours)\b", re.I)
#: A provider's stated wait is peer-influenced text: never trust more than this.
MAX_PROVIDER_WAIT = 3600.0


def classify_exit(stderr_tail: bytes) -> tuple[str, float]:
    """(class, seconds to wait if the provider said) from the last bytes of stderr."""
    text = stderr_tail.decode("utf-8", "replace")
    kind = next((name for name, pattern in EXIT_CLASSES if pattern.search(text)), "other")
    wait = 0.0
    if (m := RETRY_AFTER.search(text)) is not None:
        unit = m.group(2).lower()
        wait = float(m.group(1)) * (3600 if unit.startswith("h") else 60 if unit.startswith("m") else 1)
    return kind, min(wait, MAX_PROVIDER_WAIT)


def _signal_group(proc: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _let_go(proc: asyncio.subprocess.Process) -> None:
    """Close our ends of its output. A reader then ends with what it has."""
    logger.warning("a provider's program left something running that still holds its output; it was not waited for")
    for fd in (1, 2):
        pipe = proc._transport.get_pipe_transport(fd)
        if pipe is not None:
            pipe.close()


async def _reap(proc: asyncio.subprocess.Process) -> None:
    async def discard(stream: asyncio.StreamReader) -> None:
        # Killing the writer does not empty asyncio's paused read buffer.
        # wait() alone deadlocks once a flooding child fills that buffer; drain
        # the finite bytes left in its pipes without retaining them in memory.
        while await stream.read(8192):
            pass

    ending = [asyncio.ensure_future(one) for one in (discard(proc.stdout), discard(proc.stderr), proc.wait())]
    try:
        _, waits = await asyncio.wait(ending, timeout=DRAIN_SECONDS)
        if waits:
            _let_go(proc)
            await asyncio.wait(waits, timeout=DRAIN_SECONDS)
    finally:
        for one in ending:
            one.cancel()
        await asyncio.gather(*ending, return_exceptions=True)


async def _exchange(args: list[str], data: bytes, scratch: Path, env: dict[str, str],
                    timeout: float, result_path: Path | None, on_output=None,
                    *, track_worker: bool = False, max_output: int = MAX_OUTPUT_BYTES,
                    max_result: int = MAX_RESULT_BYTES) -> bytes:
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
        *args, cwd=scratch, env=env, start_new_session=True,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=16384,
    ))
    try:
        proc = await asyncio.shield(spawn)
    except asyncio.CancelledError:
        # Cancellation may arrive after fork but before asyncio returns the
        # handle. Retrieve that exact child before cancelling the daemon task.
        proc = await spawn
        _signal_group(proc)
        await _reap(proc)
        raise
    except OSError as exc:
        raise WorkerRuntimeError("Worker executable could not start; check its installation") from exc

    from .resources import register_worker, unregister_worker
    resource_stamp = register_worker(proc.pid) if track_worker else None
    consumed = 0

    async def read(stream: asyncio.StreamReader, keep: bool) -> bytes:
        nonlocal consumed
        chunks = []
        tail = b""
        while True:
            chunk = await stream.read(8192)
            if not chunk:
                return b"".join(chunks) if keep else tail
            consumed += len(chunk)
            if consumed > max_output:
                raise WorkerRuntimeError("Worker exceeded the output byte limit")
            if keep:
                chunks.append(chunk)
            else:
                tail = (tail + chunk)[-4096:]  # classification only; never stored

    async def write() -> None:
        try:
            proc.stdin.write(data)
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()

    async def watch() -> None:
        while proc.returncode is None:
            if result_path and result_path.exists() and result_path.stat().st_size > max_result:
                raise WorkerRuntimeError("Worker exceeded the result byte limit")
            await asyncio.sleep(0.025)
        # A CLI can exit while its descendants retain the pipes. Ending only
        # the direct child would leave the daemon waiting forever for EOF.
        _signal_group(proc)
        # AND ONE THAT LEFT THE GROUP is not ended by that. What the program
        # itself wrote was an answer all the same, and is not lost to it.
        if (await asyncio.wait(readers, timeout=DRAIN_SECONDS))[1]:
            _let_go(proc)

    readers = [asyncio.create_task(read(proc.stdout, True)), asyncio.create_task(read(proc.stderr, False))]
    tasks = [*readers, asyncio.create_task(write()), asyncio.create_task(watch())]
    try:
        values = await asyncio.wait_for(asyncio.gather(*tasks), timeout)
        await _reap(proc)
        if on_output is not None:
            on_output(values[0])
        if proc.returncode:
            # Never copy provider stderr into main-thread notices: it can
            # contain the prompt, credential-bearing URLs, or hostile text.
            # Only its class is kept.
            kind, wait = classify_exit(values[1])
            raise WorkerRuntimeError(
                f"Worker provider exited with status {proc.returncode} ({kind.replace('_', ' ')})",
                kind=kind, retry_after=wait)
        return values[0]
    except asyncio.TimeoutError as exc:
        raise WorkerRuntimeError("Worker timed out") from exc
    finally:
        _signal_group(proc)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await _reap(proc)
        finally:
            if resource_stamp is not None:
                unregister_worker(resource_stamp)
