"""The screen's program for a Claude Code session: start the runner, then wait.

The launcher prepares the session home, the platform CLI, the remote-execution
helpers and the command that starts Claude Code, and then runs this. It starts
the runner and stays alive until Claude Code exits or the screen that supervises
it is taken down; everything a backend asks arrives on the runner's socket.

What to run arrives in the environment rather than on argv. The command is the
launcher's own shell string (the executor client's ``bootstrap`` in front of the
pinned binary and its flags), and the environment is the one channel into a
launch a remote machine builds for itself.
"""

import argparse
import asyncio
import os
import signal
import sys
from pathlib import Path

from app.domain.agent.harness.claude_code.restore import Restore
from app.domain.agent.harness.claude_code.runner import (
    LAUNCH,
    LAUNCH_MARKS,
    RESTORE_SHA256_ENV,
    RESTORE_SIZE_ENV,
    RESTORE_URL_ENV,
    RETIRED_ENV,
    Runner,
    ended,
)

COMMAND = "CHEESE_CLAUDE_COMMAND"


async def serve(state: Path) -> None:
    env = dict(os.environ)
    command = env.pop(COMMAND)
    # The launch's marks are the runner's to report, not the session's to
    # inherit.
    runner = Runner(state, launch=env.pop(LAUNCH, ""), marks=env.pop(LAUNCH_MARKS, ""))
    # The runner's to lay down before the session starts, and none of the
    # session's to read: the URL fetches the conversation while it is good.
    url, sha256, size = (
        env.pop(name, "")
        for name in (RESTORE_URL_ENV, RESTORE_SHA256_ENV, RESTORE_SIZE_ENV)
    )
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    if sys.platform == "win32":
        # No SIGTERM or SIGHUP to be sent, and no loop handlers to take them:
        # the screen is ended by ending this process tree (procscreen).
        signal.signal(signal.SIGINT, lambda *_: loop.call_soon_threadsafe(stopped.set))
    else:
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            loop.add_signal_handler(sig, stopped.set)
    waits: list[asyncio.Task] = []
    try:
        await runner.start(
            command=command,
            env=env,
            resume=env.get("CHEESE_RESUME_SESSION") or None,
            agent_handle=env.get("CHEESE_AUTHOR") or None,
            retired=env.get(RETIRED_ENV) or None,
            restored=Restore(url, sha256, int(size))
            if url and size.isdigit()
            else None,
        )
        assert runner.process is not None
        process = asyncio.create_task(runner.process.wait())
        stop = asyncio.create_task(stopped.wait())
        waits = [process, stop]
        await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        if process.done() and not stop.done():
            # Claude Code ended on its own: the platform is told so before
            # this runner goes (``Runner.linger``).
            lingering = asyncio.create_task(runner.linger())
            waits.append(lingering)
            await asyncio.wait({lingering, stop}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in waits:
            task.cancel()
        try:
            await runner.close()
        finally:
            await asyncio.gather(*waits, return_exceptions=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    try:
        asyncio.run(serve(args.state))
    except Exception:
        # Before the traceback Python prints next, so the backend waiting on
        # this launch reads both.
        print(
            f"{ended(os.environ.get(LAUNCH, ''))}: the runner failed",
            file=sys.stderr,
            flush=True,
        )
        raise


if __name__ == "__main__":
    main()
