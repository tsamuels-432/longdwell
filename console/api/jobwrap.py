"""Run one console job so that it does not depend on the console server (console/api/jobs.py).

    python console/api/jobwrap.py <exit file> -- <command> [args...]

The server starts this in a new session with stdout and stderr going to the job's output file, so a
restart of the server (a `--reload`, a crash, `make console` again) does not end the run: the new
server finds the job's state file, re-attaches and keeps tailing the output.

This wrapper sits in the job's process group. A Stop from the console signals the whole group; the
wrapper only waits for the command to finish (it catches the interrupt and the terminate signal,
which a handler-installed signal does not pass on to the command it starts: the command gets the
default handling back on exec) and then writes the command's exit code to <exit file>, so the server
can tell how the command ended even if it was not the server that started it. A kill (the last step
of a stop) takes the wrapper with it; the server then records the job as stopped.

Run as a plain script (no package import), so it starts fast and reads nothing but its arguments.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys


def _ignore(signum: int, frame: object) -> None:
    """The command in the same process group gets the same signal and handles it itself."""


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[1] != "--":
        print("usage: jobwrap.py <exit file> -- <command> [args...]", file=sys.stderr)
        return 2
    exit_file, command = argv[0], argv[2:]
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _ignore)
    try:
        proc = subprocess.Popen(command, stdin=subprocess.DEVNULL)
    except OSError as exc:
        print(f"could not start: {type(exc).__name__}: {exc}", flush=True)
        code = 127
    else:
        code = proc.wait()
    tmp = f"{exit_file}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(f"{code}\n")
    os.replace(tmp, exit_file)
    return code if 0 <= code < 256 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
