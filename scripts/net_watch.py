#!/usr/bin/env python3
"""Watch outbound network connections from this Mac, live.

    make net-watch                 # project-relevant processes (python, uv, node, docker, colima/lima, curl, ...)
    make net-watch ARGS=--all      # every process
    python3 scripts/net_watch.py --interval 1 --log data/netwatch.log

Polls `lsof` (no sudo needed for your own processes), prints each NEW outbound connection once
(time, process, pid, remote host:port, reverse DNS), and every --summary seconds a table of the
remote hosts seen so far with counts. Loopback and tailnet-internal peers are skipped unless
--include-local. Appends every new connection to --log (default data/netwatch.log, gitignored).

Notes:
* Model calls are made by the host-side Python (Inspect), so they show up here as python -> openrouter.ai.
* Cybench task containers run on internal Docker networks with no egress (gates/v0.md network
  item); traffic from inside the Colima VM, if any, appears under the lima/colima host agent.
"""

from __future__ import annotations

import argparse
import ipaddress
import socket
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

RELEVANT = ("python", "uv", "node", "pnpm", "docker", "com.docke", "colima", "limactl", "lima", "ssh", "curl",
            "inspect", "uvicorn", "git", "com.apple.Virtualization", "Virtualiza", "qemu", "tailscale")
TAILNET = ipaddress.ip_network("100.64.0.0/10")


def lsof_rows() -> list[tuple[str, str, str, str]]:
    """(command, pid, proto, remote 'ip:port') for established TCP and connected UDP sockets."""
    out = subprocess.run(["/usr/sbin/lsof", "-nP", "-iTCP", "-sTCP:ESTABLISHED", "-iUDP", "-FcPn"],
                         capture_output=True, text=True).stdout
    rows, cmd, pid, proto = [], "", "", ""
    for line in out.splitlines():
        tag, val = line[:1], line[1:]
        if tag == "p":
            pid = val
        elif tag == "c":
            cmd = val
        elif tag == "P":
            proto = val
        elif tag == "n" and "->" in val:
            rows.append((cmd, pid, proto, val.split("->", 1)[1]))
    return rows


def split_addr(addr: str) -> tuple[str, str]:
    if addr.startswith("["):
        host, _, port = addr[1:].partition("]:")
        return host, port
    host, _, port = addr.rpartition(":")
    return host, port


_dns: dict[str, str] = {}


def rdns(ip: str) -> str:
    if ip not in _dns:
        try:
            socket.setdefaulttimeout(1.0)
            _dns[ip] = socket.gethostbyaddr(ip)[0]
        except OSError:
            _dns[ip] = "-"
    return _dns[ip]


def is_local(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_loopback or a.is_link_local or (isinstance(a, ipaddress.IPv4Address) and a in TAILNET)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--all", action="store_true", help="every process, not only project-relevant ones")
    ap.add_argument("--include-local", action="store_true", help="also show loopback, link-local and tailnet peers")
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--summary", type=float, default=60.0, help="seconds between host summaries (0 = never)")
    ap.add_argument("--log", default=str(Path(__file__).resolve().parents[1] / "data" / "netwatch.log"))
    a = ap.parse_args()

    log = Path(a.log)
    log.parent.mkdir(parents=True, exist_ok=True)
    seen: set[tuple[str, str, str]] = set()
    hosts: Counter[tuple[str, str]] = Counter()
    last_summary = time.monotonic()
    print(f"watching outbound connections ({'all processes' if a.all else 'project processes'}); log: {log}",
          flush=True)
    print(f"{'time':8}  {'process':18} {'pid':>6}  {'proto':5} {'remote':28} rdns", flush=True)
    try:
        while True:
            for cmd, pid, proto, remote in lsof_rows():
                if not a.all and not any(cmd.lower().startswith(r.lower()) for r in RELEVANT):
                    continue
                ip, port = split_addr(remote)
                if not a.include_local and is_local(ip):
                    continue
                key = (pid, proto, remote)
                if key in seen:
                    continue
                seen.add(key)
                name = rdns(ip)
                hosts[(name if name != "-" else ip, port)] += 1
                ts = datetime.now().strftime("%H:%M:%S")
                line = f"{ts:8}  {cmd[:18]:18} {pid:>6}  {proto:5} {remote[:28]:28} {name}"
                print(line, flush=True)
                with log.open("a") as f:
                    f.write(f"{datetime.now().astimezone().isoformat(timespec='seconds')}\t{cmd}\t{pid}\t{proto}\t{remote}\t{name}\n")
            if a.summary and time.monotonic() - last_summary >= a.summary and hosts:
                last_summary = time.monotonic()
                print("-- remote hosts so far (connections) --", flush=True)
                for (h, p), n in hosts.most_common(15):
                    print(f"   {n:5}  {h}:{p}", flush=True)
            time.sleep(a.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
