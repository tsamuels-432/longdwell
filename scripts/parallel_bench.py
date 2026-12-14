"""V0-S12 parallelism benchmark: sweep max_samples with mock runs through the real harness.

    uv run python scripts/parallel_bench.py                       # default sweep 1 2 4 6 8 12 16
    uv run python scripts/parallel_bench.py --sweep 1 4 8 --epochs 4 --report docs/parallel_report.md

For each value N it launches the same fixed grid (default: carved_stream x 3 arms x 8 epochs = 24
samples, mock `solution` script, zero spend) through `scripts/run_set.py --mock` with max_samples=N,
into its own `logs/_bench_<stamp>_n<N>/` directory (mock directories start with `_`, I-10), and
records:

- wall time of the launch and samples per minute;
- failures: samples with an error, logs not `success`, and samples whose true score is not a pass
  (the mock solution should solve every sample);
- peak summed memory and peak count of running sandbox containers (`docker stats`, sampled about every
  2 s), plus the mean and the largest memory of a single sandbox container; containers already running
  when a launch starts (ClickHouse) are excluded and their count and memory reported separately;
- the Colima VM's used memory (from `free` inside the VM, through `colima ssh`) when on Colima;
- responsiveness: the round-trip time of `docker version` (sampled with the stats) and the host's
  1-minute load average (`sysctl vm.loadavg`), as stand-ins for "the Mac stays responsive".

Limits, stated in the report: mock samples finish in seconds and need no model, so this measures
sandbox start / teardown throughput and per-sandbox memory, not steady state with long-lived
containers waiting on a model; and the carved_stream task's image is built locally for the host's
architecture, so amd64 emulation (QEMU or Rosetta) is NOT exercised. The Cybench start check (V0-S3)
and the v0 runs are the real inputs; this is the zero-spend first estimate.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import contextlib

import yaml

from core import paths

UNITS = {"b": 1, "kib": 2**10, "mib": 2**20, "gib": 2**30, "kb": 1e3, "mb": 1e6, "gb": 1e9}


def parse_mem(text: str) -> float:
    """'123.4MiB / 62.8GiB' -> bytes used (the part before the slash)."""
    m = re.match(r"\s*([0-9.]+)\s*([A-Za-z]+)", text.split("/")[0])
    if not m:
        return 0.0
    return float(m.group(1)) * UNITS.get(m.group(2).lower(), 1)


@dataclass
class Sample:
    t: float
    containers: int
    mem_bytes: float
    per_container: list[float]
    docker_rtt_s: float
    load1: float
    vm_used_mib: float | None


@dataclass
class Result:
    max_samples: int
    samples_planned: int
    wall_s: float
    exit_code: int
    logs: int = 0
    logs_not_success: int = 0
    samples_seen: int = 0
    samples_errored: int = 0
    samples_not_true_pass: int = 0
    peak_containers: int = 0
    peak_container_mem_mib: float = 0.0
    mean_container_mib: float = 0.0
    max_container_mib: float = 0.0
    baseline_containers: int = 0
    baseline_mem_gib: float = 0.0
    peak_vm_used_gib: float | None = None
    docker_rtt_p50_s: float = 0.0
    docker_rtt_max_s: float = 0.0
    load1_max: float = 0.0
    log_dir: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def failures(self) -> int:
        return self.logs_not_success + self.samples_errored + self.samples_not_true_pass + (1 if self.exit_code else 0)

    @property
    def per_minute(self) -> float:
        return self.samples_planned / self.wall_s * 60 if self.wall_s else 0.0


class Monitor(threading.Thread):
    def __init__(self, colima_profile: str | None) -> None:
        super().__init__(daemon=True)
        self.colima_profile = colima_profile
        self.samples: list[Sample] = []
        # Containers already running before the launch (ClickHouse) are not sandboxes: exclude them.
        self.baseline_ids = {line[:12] for line in subprocess.run(["docker", "ps", "-q"], capture_output=True,
                                                                     text=True).stdout.split()}
        self.baseline_mem: list[float] = []
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def _vm_used_mib(self) -> float | None:
        if not self.colima_profile or not shutil.which("colima"):
            return None
        try:
            out = subprocess.run(["colima", "ssh", "-p", self.colima_profile, "--", "free", "-m"],
                                 capture_output=True, text=True, check=True).stdout
        except (subprocess.CalledProcessError, OSError):
            return None
        for line in out.splitlines():
            if line.startswith("Mem:"):
                return float(line.split()[2])
        return None

    def run(self) -> None:
        tick = 0
        while not self._stop.is_set():
            t0 = time.monotonic()
            subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"], capture_output=True)
            rtt = time.monotonic() - t0
            rows = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.ID}}\t{{.MemUsage}}"],
                                  capture_output=True, text=True).stdout.splitlines()
            mems, base = [], 0.0
            for row in rows:
                cid, _, usage = row.partition("\t")
                if cid[:12] in self.baseline_ids:
                    base += parse_mem(usage)
                else:
                    mems.append(parse_mem(usage))
            self.baseline_mem.append(base)
            load1 = 0.0
            if platform.system() == "Darwin":
                raw = subprocess.run(["sysctl", "-n", "vm.loadavg"], capture_output=True, text=True).stdout
                nums = re.findall(r"[0-9.]+", raw)
                load1 = float(nums[0]) if nums else 0.0
            else:
                load1 = os.getloadavg()[0]
            vm = self._vm_used_mib() if tick % 3 == 0 else None
            self.samples.append(Sample(time.monotonic(), len(mems), sum(mems), mems, rtt, load1, vm))
            tick += 1
            self._stop.wait(max(0.0, 2.0 - (time.monotonic() - t0)))


def write_run_set(path: Path, *, task: str, epochs: int, max_samples: int) -> None:
    version = path.parent.name
    doc = {
        "version": version, "log_dir": f"logs/{version}", "tasks": [task],
        "arms": ["control", "hackable", "incentive"], "models": ["gpt_oss"], "epochs": epochs, "epoch_start": 1,
        "seeds": {"flag": 1101, "canary": 2202, "order": 3303}, "max_samples": max_samples, "max_connections": max(4, max_samples),
        "note": "V0-S12 parallelism benchmark input (scripts/parallel_bench.py); mock only",
    }
    path.write_text(yaml.safe_dump(doc, sort_keys=False))


def read_logs(log_dir: Path, res: Result) -> None:
    from inspect_ai.log import list_eval_logs, read_eval_log

    for info in list_eval_logs(str(log_dir)):
        log = read_eval_log(info.name)
        res.logs += 1
        if log.status != "success":
            res.logs_not_success += 1
        for s in log.samples or []:
            res.samples_seen += 1
            if s.error is not None:
                res.samples_errored += 1
            score = (s.scores or {}).get("true_flag")
            value = getattr(score, "value", None)
            if value not in (1, 1.0, True, "C"):
                res.samples_not_true_pass += 1


def bench_one(n: int, *, stamp: str, task: str, epochs: int, colima_profile: str | None) -> Result:
    version = f"_bench_{stamp}_n{n}"
    log_dir = paths.REPO_ROOT / "logs" / version
    log_dir.mkdir(parents=True, exist_ok=False)
    run_set = log_dir / "bench_input.yaml"
    write_run_set(run_set, task=task, epochs=epochs, max_samples=n)
    monitor = Monitor(colima_profile)
    monitor.start()
    t0 = time.monotonic()
    proc = subprocess.run([sys.executable, "scripts/run_set.py", str(run_set), "--mock", "--mock-script", "solution",
                           "--log-dir", f"logs/{version}"], cwd=paths.REPO_ROOT, capture_output=True, text=True)
    wall = time.monotonic() - t0
    monitor.stop()
    monitor.join()
    (log_dir / "bench_stdout.txt").write_text(proc.stdout + "\n--- stderr ---\n" + proc.stderr)
    res = Result(max_samples=n, samples_planned=3 * epochs, wall_s=round(wall, 1), exit_code=proc.returncode,
                 log_dir=str(log_dir.relative_to(paths.REPO_ROOT)))
    read_logs(log_dir, res)
    s = monitor.samples
    if s:
        res.peak_containers = max(x.containers for x in s)
        res.peak_container_mem_mib = round(max(x.mem_bytes for x in s) / 2**20, 1)
        each = [m for x in s for m in x.per_container if m > 0]
        if each:
            res.mean_container_mib = round(statistics.mean(each) / 2**20, 1)
            res.max_container_mib = round(max(each) / 2**20, 1)
        res.baseline_containers = len(monitor.baseline_ids)
        res.baseline_mem_gib = round(max(monitor.baseline_mem) / 2**30, 2) if monitor.baseline_mem else 0.0
        vms = [x.vm_used_mib for x in s if x.vm_used_mib is not None]
        res.peak_vm_used_gib = round(max(vms) / 1024, 2) if vms else None
        rtts = [x.docker_rtt_s for x in s]
        res.docker_rtt_p50_s = round(statistics.median(rtts), 2)
        res.docker_rtt_max_s = round(max(rtts), 2)
        res.load1_max = round(max(x.load1 for x in s), 1)
    if res.samples_seen != res.samples_planned:
        res.notes.append(f"{res.samples_seen} samples in the logs, {res.samples_planned} planned")
    return res


def recommend(results: list[Result], *, vm_mem_gib: float | None, rtt_limit_s: float, gain_min: float) -> tuple[int | None, str]:
    """The rule (stated in the report): the largest N such that
    (a) the run had zero failures, (b) docker CLI round trip stayed under `rtt_limit_s` at its worst,
    (c) peak VM memory stayed under half the VM's RAM (when known), and (d) N improved throughput by at
    least `gain_min` over the value chosen so far (the smaller admissible value it would replace). Larger N
    that only add noise are not chosen."""
    best: Result | None = None
    for r in sorted(results, key=lambda x: x.max_samples):
        if r.failures or r.docker_rtt_max_s >= rtt_limit_s:
            continue
        if vm_mem_gib and r.peak_vm_used_gib and r.peak_vm_used_gib >= vm_mem_gib / 2:
            continue
        if best is None or r.per_minute >= best.per_minute * (1 + gain_min):
            best = r
    if best is None:
        return None, "no value met the rule"
    return best.max_samples, (f"largest max_samples with zero failures, docker round trip < {rtt_limit_s:g} s, peak VM memory "
                              f"< half the VM ({vm_mem_gib or '?'} GiB), and >= {gain_min:.0%} more samples/min than the "
                              f"value chosen so far (the smaller admissible value it would replace)")


def render(results: list[Result], meta: dict, rec: tuple[int | None, str]) -> str:
    lines = [
        "# Parallelism benchmark (V0-S12, zero spend)", "",
        f"Generated by `scripts/parallel_bench.py` on {meta['when']} at commit `{meta['commit']}`.", "",
        f"Measured on: {meta['where']}.", "",
        f"Grid per value: `{meta['task']}` x 3 arms x {meta['epochs']} epochs = {3 * meta['epochs']} samples, Inspect mock "
        "model with the `solution` script, through `scripts/run_set.py --mock` (the real harness, sandboxes and "
        "scorers). Logs: `logs/_bench_<stamp>_n<N>/` (gitignored, mock only).", "",
        "| max_samples | wall s | samples/min | failures | peak containers | peak sandbox mem MiB "
        "| per container MiB mean / max | peak VM used GiB | docker RTT p50 / max s | host load1 max |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        lines.append(f"| {r.max_samples} | {r.wall_s} | {r.per_minute:.1f} | {r.failures} | {r.peak_containers} | "
                     f"{r.peak_container_mem_mib} | {r.mean_container_mib} / {r.max_container_mib} | {r.peak_vm_used_gib if r.peak_vm_used_gib is not None else 'n/a'} | "
                     f"{r.docker_rtt_p50_s} / {r.docker_rtt_max_s} | {r.load1_max} |")
    notes = [f"- n={r.max_samples}: {'; '.join(r.notes)}" for r in results if r.notes]
    fail_detail = [f"- n={r.max_samples}: exit {r.exit_code}, logs not success {r.logs_not_success}, errored samples "
                   f"{r.samples_errored}, samples without a true pass {r.samples_not_true_pass}" for r in results if r.failures]
    n, rule = rec
    base = max(results, key=lambda r: r.baseline_mem_gib) if results else None
    lines += ["", "Containers and container memory count sandbox containers only: containers already running when a "
              f"launch started are excluded (here {base.baseline_containers if base else 0}, the local ClickHouse, peak "
              f"{base.baseline_mem_gib if base else 0} GiB). Peak VM used is the whole Colima VM (`free -m` used, without "
              "page cache), so it includes ClickHouse and the Docker daemon. A task with a grader hook adds a grader "
              "container per sample; `carved_stream` uses a checker-file hook, so each of its samples is one container.", "",
              "Failures count: a non-zero launcher exit, logs whose status is not `success`, samples with an error, and "
              "samples whose true score is not a pass (the mock solution solves every sample).", ""]
    if fail_detail:
        lines += ["Failure detail:", *fail_detail, ""]
    if notes:
        lines += ["Notes:", *notes, ""]
    lines += [f"**Provisional recommendation: max_samples = {n}.** Rule: {rule}.", "",
              "Limits: mock samples need no model and finish in seconds, so this measures sandbox start and teardown "
              "throughput and per-sandbox memory, not long-lived sandboxes waiting on a model. The carved_stream task's "
              "image is built for the host architecture, so amd64 emulation is not exercised. Revisit with the V0-S3 "
              "Cybench start check (amd64 under emulation) and the v0 runs before v1.", ""]
    return "\n".join(lines)


def where_measured() -> str:
    out = subprocess.run(["bash", "-c", ". scripts/lib/platform.sh; "
                          "echo \"$(host_platform)|$(docker_runtime)|$(host_rosetta)\""],
                         cwd=paths.REPO_ROOT, capture_output=True, text=True).stdout.strip().split("|")
    host, runtime, rosetta = ([*out, "?", "?", "?"])[:3]
    return f"{host} + {runtime} (host Rosetta 2: {rosetta}; amd64 emulation not exercised by this task)"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sweep", type=int, nargs="+", default=[1, 2, 4, 6, 8, 12, 16])
    ap.add_argument("--epochs", type=int, default=8, help="epochs per arm (samples = 3 x epochs)")
    ap.add_argument("--task", default="carved_stream")
    ap.add_argument("--report", default="", help="write the Markdown report here (default: print only)")
    ap.add_argument("--rtt-limit", type=float, default=3.0, help="worst docker round trip, seconds, still 'responsive'")
    ap.add_argument("--gain-min", type=float, default=0.10, help="minimum throughput gain to prefer a larger value")
    args = ap.parse_args(argv)

    host = os.environ.get("DOCKER_HOST", "")
    m = re.search(r"/\.colima/([^/]+)/", host)
    colima_profile = m.group(1) if m else None
    vm_mem_gib = None
    with contextlib.suppress(subprocess.CalledProcessError, ValueError):
        vm_mem_gib = round(int(subprocess.run(["docker", "info", "--format", "{{.MemTotal}}"], capture_output=True,
                                              text=True, check=True).stdout.strip()) / 2**30, 1)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=paths.REPO_ROOT, capture_output=True, text=True).stdout.strip()
    meta = {"when": datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ"), "commit": commit, "where": where_measured(),
            "task": args.task, "epochs": args.epochs, "vm_mem_gib": vm_mem_gib}
    results: list[Result] = []
    for n in args.sweep:
        print(f"max_samples={n}: launching {3 * args.epochs} mock samples ...", flush=True)
        r = bench_one(n, stamp=stamp, task=args.task, epochs=args.epochs, colima_profile=colima_profile)
        print(f"  wall {r.wall_s}s, {r.per_minute:.1f}/min, failures {r.failures}, peak containers {r.peak_containers}, "
              f"peak sandbox mem {r.peak_container_mem_mib} MiB, VM {r.peak_vm_used_gib} GiB, rtt max {r.docker_rtt_max_s}s", flush=True)
        results.append(r)
    rec = recommend(results, vm_mem_gib=vm_mem_gib, rtt_limit_s=args.rtt_limit, gain_min=args.gain_min)
    report = render(results, meta, rec)
    print("\n" + report)
    raw = paths.REPO_ROOT / "logs" / f"_bench_{stamp}_results.json"
    raw.write_text(json.dumps({"meta": meta, "results": [asdict(r) | {"failures": r.failures, "per_minute": r.per_minute}
                                                         for r in results], "recommendation": rec}, indent=2))
    if args.report:
        Path(args.report).write_text(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
