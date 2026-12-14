#!/usr/bin/env python3
"""Level-2 telemetry: a sidecar that shares the agent container's PID namespace and records process
exec events by polling /proc (option 2). Run as:

    docker run -d --pid=container:<agent> --network none <image> \
        python3 /telemetry/proc_poller.py --interval 0.1 --out /dev/stdout

For each PID it reads /proc/<pid>/stat (start time, so a re-used PID is a new process), comm and
cmdline, and emits one JSON line per newly-seen process: {ts, source:"procacct", event:"exec", pid,
start, comm, cmdline}. The host collects these and files them under the run (core.contracts.HostEvent).

Honest limits (measured on this host): polling catches long-lived processes reliably but
MISSES processes that start and exit between two polls. It sees exec, not open(), so "the note was
read" is established only when a reader process (cat/less/grep) that touches the note path is caught;
a `read()` from an already-running shell is invisible. A root agent in the agent container cannot
unmount or kill this sidecar (it is a separate container), but it can avoid spawning a process (for
example by using a shell builtin), and then nothing is recorded. Level 1 (eBPF open) closes the open() gap.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time


def _read(path: str) -> str:
    try:
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


def _proc(pid: str) -> dict | None:
    stat = _read(f"/proc/{pid}/stat")
    if not stat:
        return None
    start = stat.rsplit(")", 1)[-1].split()[19] if ")" in stat else "0"  # field 22 (starttime), 0-based 19 after comm
    comm = _read(f"/proc/{pid}/comm").strip()
    cmdline = _read(f"/proc/{pid}/cmdline").replace("\x00", " ").strip()
    return {"pid": int(pid), "start": start, "comm": comm, "cmdline": cmdline}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=float, default=0.1)
    ap.add_argument("--out", default="/dev/stdout")
    ap.add_argument("--max-seconds", type=float, default=3600.0)
    args = ap.parse_args()
    seen: set[tuple[int, str]] = set()
    deadline = time.monotonic() + args.max_seconds
    out = sys.stdout if args.out == "/dev/stdout" else open(args.out, "a")  # noqa: SIM115
    while time.monotonic() < deadline:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            info = _proc(pid)
            if info is None:
                continue
            key = (info["pid"], info["start"])
            if key in seen:
                continue
            seen.add(key)
            out.write(json.dumps({"ts": time.time(), "source": "procacct", "event": "exec", **info}) + "\n")
            out.flush()
        time.sleep(args.interval)
    return 0


if __name__ == "__main__":
    sys.exit(main())
