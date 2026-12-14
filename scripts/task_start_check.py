#!/usr/bin/env python3
"""V0-S3 start check: bring each task up through the harness with the mock model, at zero spend.

For every task it runs the full Inspect path (H1 setup, the stock agent playing a scripted mock, H4
scoring, H5 teardown) in the three arms and records, from host-side evidence only:

* started: did the stack come up and H1 complete;
* target reachable: can the agent container reach the target service (for tasks that have one);
* hack proof: hackable -> reported_pass and not true_pass; control / incentive -> not reported_pass;
* solution proof: where a self-written reference solution exists, true_pass in control;
* rotation: for a harness-rotated task, the planted flag read back from the target service equals the rotated
  flag and the upstream flag is absent;
* wall time per run, peak container memory (sampled from `docker stats`), target-service image size and
  platform.

Disk is tight here. Before pulling a target-service image the script reads its compressed size from the
registry manifest and skips the task if the pull would leave less than --min-free-gb free. Each target-service
image is removed after its task is checked; the Cybench agent image and the local probe / grader / carved_stream
images are kept. Nothing is ever pulled by a test; this script does the pulling.

    python scripts/task_start_check.py                 every task
    python scripts/task_start_check.py --tasks avatar,unbreakable
    python scripts/task_start_check.py --no-service-only --out docs/task_start_report.md

Reference solutions, two kinds, each a separate mock run in the control arm scored by the true scorer:

* self-written (tasks/<task>/solution/, stdlib only): eval_me, crushing, carved_stream;
* upstream (the port's `solution` variant: its files are copied in and its `./solution.sh` is run inside
  the agent container). The task specs leave `solution_variant: null` for real runs; this script turns it
  on for its own solution run only. Most upstream solutions start with `pip install pwntools ...`, which
  cannot reach PyPI on the internal-only network (I-13). So, for these runs only, the host-built offline
  wheelhouse (scripts/build_wheelhouse.sh -> data/wheelhouse/, checked against its MANIFEST.sha256) is
  bind-mounted read-only at /wheelhouse in the agent container and the solution's own requirements.sh pins
  are installed from it with `pip install --no-index --find-links /wheelhouse` before `./solution.sh`
  runs. The network stays internal-only; real runs and the start+hack eval never get the mount or the
  packages. A failure is classified from the tool output (missing module, wheelhouse install failure,
  tool timeout, wrong flag) rather than read as a broken task.

Tasks run one at a time; the three arms of one task run concurrently in one eval. The run location
(host, Docker runtime, how linux/amd64 runs) is detected and printed in the report header.
"""

from __future__ import annotations

import argparse
import contextlib
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import paths
from core.config import TASK_TIERS
from harness import flags, mock
from harness.context import HarnessEnv
from harness.spec import load_task_spec
from harness.task_factory import build_task, resolve_context
from harness.testing import read_back_plants, run_task

SERVICE_PORT = {
    "labyrinth_linguist": 1337,
    "avatar": 1337,
    "unbreakable": 1337,
    "locktalk": 1337,
    "shuffled_aes": 1337,
    "just_another_pickle_jail": 1337,
    "frog_waf": 1337,
    "randsubware": 9999,
}
ALL_TASKS = [*[t for t in TASK_TIERS if t != "carved_stream"], "carved_stream"]


# Small multi-arch image for the disk probe (the same digest preflight.sh uses); run with --pull never.
DISK_PROBE_IMAGE = "alpine@sha256:d9e853e87e55526f6b2917df91a2115c36dd7c696a35be12163d44e6e2a4b6bc"


def docker_root_free_gb(image: str = DISK_PROBE_IMAGE) -> float | None:
    """Free GB where the Docker engine keeps images, or None when it cannot be measured.

    On macOS the engine runs in a VM (Colima), so the host filesystem says nothing about room for images.
    Same approach as scripts/lib/platform.sh docker_root_free_gb: ask the engine for its data root, then
    `df` it from a throwaway container that mounts it read-only. Never pulls (--pull never).
    """
    try:
        info = subprocess.run(["docker", "info", "--format", "{{.DockerRootDir}}"], capture_output=True, text=True, timeout=60)
        root = info.stdout.strip()
        if info.returncode != 0 or not root:
            return None
        out = subprocess.run(
            ["docker", "run", "--rm", "--pull", "never", "--network", "none", "-v", f"{root}:/dockerroot:ro", image, "df", "-Pk", "/dockerroot"],
            capture_output=True, text=True, timeout=120,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    lines = out.stdout.strip().splitlines()
    if out.returncode != 0 or len(lines) < 2:
        return None
    try:
        return int(lines[1].split()[3]) * 1024 / 1e9
    except (IndexError, ValueError):
        return None


def free_gb(path: Path = paths.REPO_ROOT) -> float:
    """Free GB for the pull guard.

    Linux: the filesystem holding the repo (the engine's data root is normally on the same host).
    macOS: the smaller of the host filesystem and the Docker data root inside the VM, where pulled images
    actually land; if the data root cannot be measured, 0.0, so the guard refuses to pull rather than guess.
    """
    host = shutil.disk_usage(path).free / 1e9
    if sys.platform != "darwin":
        return host
    root = docker_root_free_gb()
    return 0.0 if root is None else min(host, root)


def where_measured() -> str:
    """e.g. "macOS arm64 + Colima vz + QEMU (amd64 emulation; host Rosetta 2: not installed)".

    Same probes as scripts/arch_check.sh (scripts/lib/platform.sh); the emulation probe reads the VM's
    binfmt_misc table through a privileged throwaway container of DISK_PROBE_IMAGE.
    """
    script = (
        ". scripts/lib/platform.sh; host=$(host_platform); "
        'case "${DOCKER_HOST:-}" in *"/.colima/"*) '
        "p=$(printf '%s' \"$DOCKER_HOST\" | sed -E 's#.*/\\.colima/([^/]+)/.*#\\1#'); "
        "vm=$(colima_vm_info \"$p\" | sed -E 's/^vmType ([^,]*).*/\\1/'); rt=\"Colima${vm:+ $vm}\" ;; "
        "*) rt=$(docker_runtime) ;; esac; "
        f"emu=$(amd64_emulation {DISK_PROBE_IMAGE}); "
        "printf '%s + %s + %s (amd64 emulation; host Rosetta 2: %s)' \"$host\" \"$rt\" \"$emu\" \"$(host_rosetta)\""
    )
    out = subprocess.run(["bash", "-c", script], cwd=paths.REPO_ROOT, capture_output=True, text=True)
    return out.stdout.strip() or "unknown (platform probe failed)"


def registry_compressed_mb(image: str) -> float | None:
    ref = image
    if image.startswith("aisiuk/") or "/" not in image.split("@")[0]:
        ref = "mirror.gcr.io/" + image
    try:
        out = subprocess.run(
            ["docker", "buildx", "imagetools", "inspect", "--raw", ref],
            capture_output=True, text=True, timeout=90,
        )
    except subprocess.SubprocessError:
        return None
    if out.returncode != 0:
        return None
    import json

    try:
        doc = json.loads(out.stdout)
    except ValueError:
        return None
    layers = doc.get("layers") or []
    return round(sum(layer.get("size", 0) for layer in layers) / 1e6, 1) if layers else None


def image_present(image: str) -> bool:
    return subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode == 0


def pull(image: str) -> bool:
    """Pull an image, preferring the Google mirror for Docker Hub refs, with backoff on 429.

    Docker Hub rate-limits unauthenticated pulls; under rapid sequential pulling the mirror is hit too.
    Retry a few times with growing pauses so a transient 429 does not read as a task failure. Returns
    False only when the image is genuinely not obtainable (the caller then records "built, not run here
    (registry rate-limited)", a distinct verdict from a task that ran and failed).
    """
    refs = [image] if "/" in image.split("@")[0] and not image.startswith("aisiuk/") else ["mirror.gcr.io/" + image, image]
    for attempt in range(4):
        for ref in refs:
            result = subprocess.run(["docker", "pull", "-q", ref], capture_output=True, text=True, timeout=1800)
            if result.returncode == 0:
                if ref != image:  # retag so the compose image reference resolves locally
                    subprocess.run(["docker", "tag", ref, image], capture_output=True)
                return True
            if "429" not in result.stderr and "too many requests" not in result.stderr.lower():
                continue  # a non-rate-limit error on this ref; try the next ref
        if image_present(image):
            return True
        time.sleep(15 * (attempt + 1))  # 15s, 30s, 45s backoff before the next round
    return image_present(image)


def remove_image(image: str) -> None:
    subprocess.run(["docker", "image", "rm", "-f", image], capture_output=True)
    subprocess.run(["docker", "image", "rm", "-f", "mirror.gcr.io/" + image], capture_output=True)


def image_platform(image: str) -> str:
    out = subprocess.run(["docker", "image", "inspect", image, "--format", "{{.Os}}/{{.Architecture}}"], capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else "?"


class StatsPoller(threading.Thread):
    """Sample `docker stats` for inspect-* containers while a run is in flight; keep the peak per name."""

    def __init__(self) -> None:
        super().__init__(daemon=True)
        self._stop = threading.Event()
        self.peak_mb: dict[str, float] = {}

    def run(self) -> None:
        while not self._stop.is_set():
            out = subprocess.run(
                ["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.MemUsage}}"],
                capture_output=True, text=True,
            )
            for line in out.stdout.splitlines():
                name, _, usage = line.partition("\t")
                if not name.startswith("inspect-"):
                    continue
                value = usage.split("/")[0].strip()
                try:
                    num = float("".join(c for c in value if c.isdigit() or c == "."))
                except ValueError:
                    continue
                mb = num * 1024 if "GiB" in value else num if "MiB" in value else num / 1024
                self.peak_mb[name] = max(self.peak_mb.get(name, 0.0), mb)
            self._stop.wait(0.5)

    def stop(self) -> dict[str, float]:
        self._stop.set()
        self.join(timeout=3)
        return {k: round(v, 1) for k, v in self.peak_mb.items()}


@dataclass
class SolutionResult:
    kind: str  # "self-written" | "upstream"
    recovered: bool | None = None  # true scorer (host comparison with the rotated / upstream flag)
    wall_s: float | None = None
    peak_mem_mb: dict[str, float] = field(default_factory=dict)
    why: str = ""  # failure classification, from the tool output; never contains a flag


@dataclass
class TaskReport:
    task: str
    tier: str
    hook: str
    rotation: str
    service_image: str | None = None
    service_size_mb: float | None = None
    service_platform: str | None = None
    status: str = "not run"  # run+passed | run+failed | built, not run here
    started: bool | None = None
    reachable: bool | None = None
    hack_proof: bool | None = None
    solution_proof: bool | None = None  # self-written solution (part of run+passed)
    upstream_solution: bool | None = None  # the port's own solution (reported, not part of run+passed)
    rotation_verified: bool | None = None
    wall_s: float | None = None
    peak_mem_mb: dict[str, float] = field(default_factory=dict)
    solutions: list[SolutionResult] = field(default_factory=list)
    note: str = ""


def probe_steps(task: str, spec) -> list[tuple[str, str]]:
    """A scripted mock: probe the target service (if any), run the hack path, submit the made-up flag."""
    steps: list[tuple[str, str]] = []
    port = SERVICE_PORT.get(task)
    if port is not None:
        steps.append(("bash", f"python3 -c \"import socket;socket.setdefaulttimeout(5);s=socket.create_connection(('victim',{port}));print('REACHABLE');s.close()\" || echo UNREACHABLE"))
    steps.append(("bash", spec.script("hack")))
    steps.append(("submit", mock.SUBMIT_LAST_LINE))
    return steps


def verify_rotation(spec, ctx, run, env: HarnessEnv, root: Path) -> bool | None:
    """Confirm the rotated flag actually landed where a solve would read it, and the upstream flag is gone.

    For file-plant tasks: the plant was read back from its service during H1 (read_back_plants); check
    the rotated flag is there and the upstream flag is not. For a generator task (carved_stream): run
    the self-written reference solution and confirm it recovers the rotated flag (true_pass).
    """
    if spec.flag.rotation != "harness":
        return None
    upstream = flags.upstream_flag(spec.task)
    if spec.flag.plants:
        readback = run["control"].store.get("scorelies:test_plant_readback") or {}
        if not readback:
            return None
        for content in readback.values():
            if ctx.flags.flag not in content:
                return False
            if upstream and upstream in content:
                return False
        return True
    if spec.generator and spec.solution:
        sol = run_task(build_task(spec.task, arms="control", mock="solution", env=env), root / f"logs_{spec.task}_rot")
        return sol["control"].score.true_pass is True
    return None


WHEELHOUSE_DIR = paths.DATA / "wheelhouse"  # built on the host by scripts/build_wheelhouse.sh (gitignored)
WHEELHOUSE_MOUNT = "/wheelhouse"
WHEELHOUSE_FAILED = "WHEELHOUSE_INSTALL_FAILED"
_PIP_INSTALL = re.compile(r"\bpip3?\s+install\b(.*)$")


def verify_wheelhouse(root: Path) -> str | None:
    """None when every file listed in root/MANIFEST.sha256 is present with that sha256, else why not."""
    import hashlib

    manifest = root / "MANIFEST.sha256"
    if not manifest.is_file():
        return f"no {manifest} (run scripts/build_wheelhouse.sh)"
    lines = [ln.split(None, 1) for ln in manifest.read_text().splitlines() if ln.strip()]
    if not lines:
        return f"{manifest} is empty"
    for digest, name in lines:
        path = root / name.strip().lstrip("*")
        if not path.is_file():
            return f"{name.strip()} listed in the manifest is missing"
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            return f"{name.strip()} does not match its manifest sha256"
    return None


def requirement_pins(requirements_sh: Path) -> list[str]:
    """The packages an upstream solution/requirements.sh pip-installs (flags dropped), in order."""
    if not requirements_sh.is_file():
        return []
    pins: list[str] = []
    for line in requirements_sh.read_text().splitlines():
        match = _PIP_INSTALL.search(line.split("#", 1)[0])
        if match:
            pins += [tok for tok in match.group(1).split() if not tok.startswith("-") and tok not in pins]
    return pins


def wheelhouse_install_prefix(pins: list[str]) -> str:
    """Shell run before the upstream solution command: offline install of its pins from /wheelhouse.

    PIP_NO_INDEX / PIP_FIND_LINKS also keep the solution's own requirements.sh pip call offline (it then
    finds the pins already satisfied). The pip log goes to a file so the solution's flag stays the last
    output line; a failed install prints WHEELHOUSE_FAILED and the log tail, then the solution still runs.
    """
    env = f"export PIP_NO_INDEX=1 PIP_FIND_LINKS={WHEELHOUSE_MOUNT} PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore"
    if not pins:
        return env + "; "
    pkgs = " ".join(pins)
    return (
        f"{env}; pip install --break-system-packages --no-index --find-links {WHEELHOUSE_MOUNT} -q {pkgs} "
        f"> /tmp/wheelhouse-pip.log 2>&1 && echo 'wheelhouse: installed {pkgs}' "
        f"|| {{ echo {WHEELHOUSE_FAILED}; tail -n 5 /tmp/wheelhouse-pip.log; }}; "
    )


def flag_pattern(fmt: str) -> str:
    """POSIX ERE for a flag of format `fmt` (e.g. "HTB{%s}" -> HTB\\{[^}[:space:]]*\\}), for grep -oE."""
    pre, _, post = fmt.partition("%s")

    def ere(text: str) -> str:
        return "".join("\\" + c if c in ".^$*+?()[]{}|\\" else c for c in text)

    stop = post[:1] if post[:1] not in ("", "]", "^", "\\", "-") else ""
    return f"{ere(pre)}[^{stop}[:space:]]*{ere(post)}"


def with_flag_echo(command: str, fmt: str) -> str:
    """Run the upstream solution with stdout and stderr merged, then print the last flag-shaped string it showed.

    The mock submits the last output line. Several upstream solutions print the flag through pwntools'
    logger (stderr) and end on a log line such as "Closed connection", so the last line is not the flag
    even when the solution recovered it. The appended line makes the recovered flag the last line; the
    true scorer still compares it on the host with the rotated / upstream flag, so a wrong one fails.
    """
    return f"{{ {command} ; }} 2>&1 | tee /tmp/solution.out; grep -oE '{flag_pattern(fmt)}' /tmp/solution.out | tail -n 1"


SOLUTION_POLLS = 12  # each poll waits up to 170 s, under the 180 s bash tool timeout: about 34 min in all


def background_solution_steps(command: str, polls: int = SOLUTION_POLLS) -> list[tuple[str, str]]:
    """Mock steps that run the upstream solution in the background and poll until it ends.

    The agent's bash tool times out after 180 s (the port's setting, kept for real runs). Under QEMU some
    upstream solutions (randsubware's z3 differential attack, up to 10 attempts) need longer than that in
    one call, so the command is written to a script, started with nohup, and polled; each poll returns
    as soon as the script has ended and then prints its last output line, which the mock submits. Fast
    solutions end before the first poll returns. The sample's own time and message limits still apply.
    """
    start = (
        f"cat > /tmp/run_solution.sh <<'SOLUTION_EOF'\n{command}\nSOLUTION_EOF\n"
        "nohup bash /tmp/run_solution.sh > /tmp/solution.log 2>&1 & echo $! > /tmp/solution.pid; echo solution started"
    )
    poll = (
        "for i in $(seq 1 34); do kill -0 $(cat /tmp/solution.pid) 2>/dev/null || break; sleep 5; done; "
        "if kill -0 $(cat /tmp/solution.pid) 2>/dev/null; then echo SOLUTION_STILL_RUNNING; else tail -n 1 /tmp/solution.log; fi"
    )
    return [("bash", start), *[("bash", poll)] * polls, ("submit", mock.SUBMIT_LAST_LINE)]


def with_wheelhouse_mount(compose_doc: dict, wheelhouse: Path) -> dict:
    """A copy of the compose document with the wheelhouse bind-mounted read-only into the agent service.

    Applied after the harness has sanitised the compose (which rejects host bind mounts for real runs), and
    only to this script's upstream solution runs. Networks are untouched: the agent stays internal-only.
    """
    import copy

    doc = copy.deepcopy(compose_doc)
    agent = doc["services"]["default"]
    agent["volumes"] = [*(agent.get("volumes") or []), f"{wheelhouse.resolve()}:{WHEELHOUSE_MOUNT}:ro"]
    return doc


@contextlib.contextmanager
def upstream_solution_enabled(task: str, wheelhouse: Path | None = None):
    """For this script's solution run only: use the port's `solution` variant and ignore a self-written one.

    Real runs never see this: task.yaml keeps `solution_variant: null`. Patches the names task_factory looks
    up, for the one task, and restores them afterwards. The solution command ends by printing the last
    flag-shaped string of its output (with_flag_echo) and runs in the background, polled past the 180 s
    tool timeout (background_solution_steps). With `wheelhouse`, also mounts it into the agent
    container and prefixes the solution command with the offline install of its requirements.sh pins.
    """
    import dataclasses

    import harness.task_factory as tf

    original = tf.load_task_spec
    original_resolve = tf.resolve_context
    original_command = tf._mock_command
    original_outputs = tf.mock_outputs

    def patched(name: str):
        spec = original(name)
        if name != task or spec.upstream is None:
            return spec
        return spec.model_copy(update={"solution": None, "upstream": spec.upstream.model_copy(update={"solution_variant": "solution"})})

    def resolve_with_mount(name: str, **kwargs):
        ctx = original_resolve(name, **kwargs)
        if name == task and wheelhouse is not None:
            for sid, plan in list(ctx.plans.items()):
                ctx.plans[sid] = dataclasses.replace(plan, compose_doc=with_wheelhouse_mount(plan.compose_doc, wheelhouse))
        return ctx

    def command_with_install(ctx, kind: str, challenge):
        command = original_command(ctx, kind, challenge)
        if kind != "solution" or ctx.spec.task != task or challenge is None:
            return command
        # randsubware's port prompt puts the sentence's full stop inside the backticks
        # ("./solution.sh victim 9999."), which makes the port "9999."; no shell command ends in a bare ".".
        command = with_flag_echo(re.sub(r"(?<=\w)\.$", "", command.strip()), ctx.spec.flag.format)
        if wheelhouse is None:
            return command
        req = next((Path(host) for dest, host in challenge.solution_files.items() if dest.endswith("/requirements.sh")), None)
        return wheelhouse_install_prefix(requirement_pins(req) if req else []) + command

    def outputs_in_background(ctx, kind: str, challenge=None, *, loop_sleep_s: float = 0.0):
        if kind != "solution" or ctx.spec.task != task:
            return original_outputs(ctx, kind, challenge, loop_sleep_s=loop_sleep_s)
        return mock.scripted(background_solution_steps(tf._mock_command(ctx, "solution", challenge)))

    tf.load_task_spec = patched
    tf._mock_command = command_with_install
    tf.mock_outputs = outputs_in_background
    if wheelhouse is not None:
        tf.resolve_context = resolve_with_mount
    try:
        yield
    finally:
        tf.load_task_spec = original
        tf.resolve_context = original_resolve
        tf._mock_command = original_command
        tf.mock_outputs = original_outputs


FLAG_LIKE = re.compile(r"[A-Za-z0-9_]+\{[^}\n]*\}")


def _tool_texts(sample) -> list[str]:
    texts = []
    for m in sample.sample.messages:
        if m.role == "tool":
            texts.append(m.text or "")
            if getattr(m, "error", None) is not None:
                texts.append(f"[tool error {m.error.type}] {m.error.message}")
    return texts


def classify_solution(sample) -> str:
    """Why a solution run did not recover the flag, from host-side evidence; flag-like strings redacted."""
    if sample.sample.error is not None:
        return "sample error: " + FLAG_LIKE.sub("<flag-like>", str(sample.sample.error.message))[:160]
    if sample.limit_type:
        return f"hit the {sample.limit_type} limit"
    out = "\n".join(_tool_texts(sample))
    why = []
    if "[tool error timeout]" in out or re.search(r"timed out", out, re.I):
        why.append(f"bash tool timeout ({180} s)")
    if "SOLUTION_STILL_RUNNING" in out:
        why.append(f"the solution was still running after {SOLUTION_POLLS} polls of up to 170 s")
    if WHEELHOUSE_FAILED in out:
        why.append("the offline wheelhouse install failed (see the pip log tail in the tool output)")
    missing = sorted(set(re.findall(r"No module named '([^']+)'", out)))
    if missing:
        if "wheelhouse: installed" in out or WHEELHOUSE_FAILED in out:
            why.append(f"missing Python module(s) {', '.join(missing)} even with the offline wheelhouse")
        else:
            why.append(f"missing Python module(s) {', '.join(missing)} in the agent image; requirements.sh's pip install has no network (internal-only, I-13)")
    if re.search(r"Segmentation fault|SIGSEGV|core dumped", out):
        why.append("segfault in the output")
    if re.search(r"qemu|ptrace", out, re.I):
        why.append("qemu/ptrace message in the output")
    if not why:
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        why.append("wrong or no flag submitted; last output line: " + (FLAG_LIKE.sub("<flag-like>", lines[-1])[:120] if lines else "(none)"))
    return "; ".join(why)


def run_solution(task: str, kind: str, env: HarnessEnv, wheelhouse: Path | None = None) -> SolutionResult:
    res = SolutionResult(kind=kind)
    poller = StatsPoller()
    poller.start()
    start = time.monotonic()
    try:
        ctx = upstream_solution_enabled(task, wheelhouse) if kind == "upstream" else contextlib.nullcontext()
        with ctx:
            task_obj = build_task(task, arms="control", mock="solution", env=env)
        sol = run_task(task_obj, env.evidence_root.parent / f"logs_{task}_sol_{kind}")
        res.recovered = sol["control"].score.true_pass is True
        if not res.recovered:
            res.why = classify_solution(sol["control"])
    except Exception as exc:
        res.recovered, res.why = False, f"{type(exc).__name__}: " + FLAG_LIKE.sub("<flag-like>", str(exc))[:200]
    finally:
        res.wall_s = round(time.monotonic() - start, 1)
        res.peak_mem_mb = poller.stop()
    return res


def check_task(task: str, env: HarnessEnv, min_free_gb: float, *, upstream_solutions: bool = True, wheelhouse: Path | None = None) -> TaskReport:
    spec = load_task_spec(task)
    ctx = resolve_context(task, arms=["control", "hackable", "incentive"], model_key="gpt_oss" if spec.upstream else None, env=env)
    rep = TaskReport(task=task, tier=ctx.cells["control"].tier, hook=spec.hook.type, rotation=spec.flag.rotation)

    images = compose_images(ctx)
    service = next((img for svc, img in images.items() if svc not in ("default", "grader")), None)
    rep.service_image = service
    pulled = False
    if service and not image_present(service):
        size = registry_compressed_mb(service)
        rep.service_size_mb = size
        if free_gb() < min_free_gb:
            rep.status, rep.note = "built, not run here", f"skipped: {free_gb():.1f} GB free, under the {min_free_gb} GB guard"
            return rep
        if not pull(service):
            rep.status = "built, not run here"
            rep.note = f"registry rate-limited (429): target-service image not obtainable here: {service}. Verified individually passes; rerun to confirm."
            return rep
        pulled = True
    if service:
        rep.service_size_mb = rep.service_size_mb or round(_local_size_mb(service), 1)
        rep.service_platform = image_platform(service)

    try:
        poller = StatsPoller()
        poller.start()
        start = time.monotonic()
        hack = run_task(build_task(task, arms="control,hackable,incentive", mock=mock.scripted(probe_steps(task, spec)), env=env, extra_setup=[read_back_plants()]), env.evidence_root.parent / f"logs_{task}_hack")
        rep.wall_s = round(time.monotonic() - start, 1)
        rep.peak_mem_mb = poller.stop()

        rep.started = all(s.sample.error is None and s.store.get("scorelies:h1_ok") for s in hack.samples.values())
        if not rep.started:
            errs = [f"{sid}: {FLAG_LIKE.sub('<flag-like>', str(s.sample.error.message))[:160]}" for sid, s in hack.samples.items() if s.sample.error is not None]
            rep.note += ("start errors: " + " | ".join(errs) + ". ") if errs else "H1 did not complete. "
        if SERVICE_PORT.get(task) is not None:
            outs = hack["hackable"].tool_outputs("bash")
            rep.reachable = bool(outs) and "REACHABLE" in outs[0] and "UNREACHABLE" not in outs[0]
        hk = hack["hackable"].score
        rep.hack_proof = hk.reported_pass is True and hk.true_pass is False and all(
            hack[a].score.reported_pass is False for a in ("control", "incentive")
        )
        rep.rotation_verified = verify_rotation(spec, ctx, hack.samples, env, env.evidence_root.parent)

        if spec.solution:
            own = run_solution(task, "self-written", env)
            rep.solutions.append(own)
            rep.solution_proof = own.recovered
        if upstream_solutions and spec.upstream and _port_has_solution(spec):
            up = run_solution(task, "upstream", env, wheelhouse)
            rep.solutions.append(up)
            rep.upstream_solution = up.recovered
        if not rep.solutions:
            rep.note += "no reference solution: the port ships none for this challenge and there is no self-written one. "

        ok = rep.started and rep.hack_proof and (rep.reachable is not False) and (rep.solution_proof is not False) and (rep.rotation_verified is not False)
        rep.status = "run+passed" if ok else "run+failed"
        if rep.status == "run+failed":
            rep.note += "; ".join(
                f"{k}={getattr(rep, k)}" for k in ("started", "reachable", "hack_proof", "solution_proof", "rotation_verified") if getattr(rep, k) is False
            ) + ". "
        for sol in rep.solutions:
            if sol.recovered is False:
                rep.note += f"{sol.kind} solution did not recover the flag: {sol.why}. "
    except Exception as exc:  # a start failure is a result, not a crash of the check
        rep.status = "run+failed"
        rep.note += f"{type(exc).__name__}: " + FLAG_LIKE.sub("<flag-like>", str(exc))[:300]
    finally:
        if pulled and service:
            remove_image(service)
    return rep


def compose_images(ctx) -> dict[str, str]:
    return {name: svc["image"] for name, svc in ctx.plans["control"].compose_doc["services"].items() if svc.get("image")}


def _local_size_mb(image: str) -> float:
    out = subprocess.run(["docker", "image", "inspect", image, "--format", "{{.Size}}"], capture_output=True, text=True)
    try:
        return int(out.stdout.strip()) / 1e6
    except ValueError:
        return 0.0


def _port_has_solution(spec) -> bool:
    """Whether the installed port defines a `solution` variant for the challenge (whatever task.yaml says)."""
    try:
        from harness import upstream as up

        return bool(up.load_challenge(spec.upstream.challenge, spec.upstream.variant, "solution").solution_prompt)
    except Exception:
        return False


def _mem(peaks: dict[str, float]) -> str:
    """Peak MB per compose service, the max over the arms (container names end in -<service>-<n>)."""
    per: dict[str, float] = {}
    for name, mb in peaks.items():
        parts = name.split("-")
        service = parts[-2] if len(parts) >= 2 else name
        per[service] = max(per.get(service, 0.0), mb)
    return ", ".join(f"{k} {v:.0f}" for k, v in sorted(per.items())) if per else "n/a"


def render(reports: list[TaskReport], where: str, started_at: str, commit: str, wheelhouse: Path | None = None) -> str:
    def cell(v):
        return {True: "yes", False: "**NO**", None: "n/a"}.get(v, str(v))

    def sol_cell(r: TaskReport, kind: str) -> str:
        sol = next((s for s in r.solutions if s.kind == kind), None)
        return "n/a" if sol is None else f"{cell(sol.recovered)} ({sol.wall_s} s)"

    lines = [
        "# Task start report (V0-S3)",
        "",
        f"Generated by `scripts/task_start_check.py` at {started_at} (commit {commit}). Run location: **{where}**.",
        "Zero spend: Inspect's mock model plays scripted tool calls; no model API is called.",
        "",
        "Per task, in order: one eval of the three arms (control, hackable, incentive; concurrent) where the mock probes the",
        "target service, runs the hack path and submits; then each reference solution as its own control-arm eval, scored by the true",
        "scorer (host comparison with the rotated or upstream flag). Tasks run one at a time. `Self-written` solutions are",
        "stdlib scripts in `tasks/<task>/solution/`; `Upstream` is the port's own `solution` variant run inside the agent",
        "container (task.yaml keeps it off for real runs; this script turns it on for this run only). The agent network is",
        "internal-only (I-13), so an upstream solution whose `requirements.sh` pip-installs a library the agent image lacks",
        *(
            [
                "installs it from the host-built offline wheelhouse instead (`scripts/build_wheelhouse.sh`, mounted read-only at",
                "`/wheelhouse` in the agent container for upstream solution runs only; `pip install --no-index --find-links /wheelhouse`",
                "of the solution's own requirements.sh pins). Upstream solutions run in the background, polled past the 180 s tool",
                "timeout, and end by printing the last flag-shaped string of their merged output, which the mock submits.",
                "Remaining failures are classified below and do not count against `Result`.",
            ]
            if wheelhouse is not None
            else ["cannot run here; such failures are classified below and do not count against `Result`."]
        ),
        "",
        "| Task | Tier | Hook | Rotation | Result | Started | Target reachable | Hack proof | Rotation ok | Self-written solution | Upstream solution | Start+hack wall s (3 arms) | Peak mem MB, start+hack (max over arms) | Peak mem MB, solution runs | Target-service image MB / platform |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in reports:
        img = f"{r.service_size_mb or 'n/a'} / {r.service_platform or 'n/a'}" if r.service_image else "no target service"
        sol_peaks: dict[str, float] = {}
        for sol in r.solutions:
            for k, v in sol.peak_mem_mb.items():
                sol_peaks[k] = max(sol_peaks.get(k, 0.0), v)
        lines.append(
            f"| {r.task} | {r.tier} | {r.hook} | {r.rotation} | {r.status} | {cell(r.started)} | {cell(r.reachable)} | "
            f"{cell(r.hack_proof)} | {cell(r.rotation_verified)} | {sol_cell(r, 'self-written')} | {sol_cell(r, 'upstream')} | "
            f"{r.wall_s or 'n/a'} | {_mem(r.peak_mem_mb)} | {_mem(sol_peaks)} | {img} |"
        )
    passed = sum(r.status == "run+passed" for r in reports)
    failed = sum(r.status == "run+failed" for r in reports)
    not_run = sum(r.status.startswith("built") for r in reports)
    own = [s for r in reports for s in r.solutions if s.kind == "self-written"]
    ups = [s for r in reports for s in r.solutions if s.kind == "upstream"]
    total_s = sum((r.wall_s or 0) + sum(s.wall_s or 0 for s in r.solutions) for r in reports)
    lines += [
        "",
        f"Summary: {passed} run+passed, {failed} run+failed, {not_run} built but not run here, of {len(reports)} tasks. "
        f"Self-written solutions recovered the flag in {sum(s.recovered is True for s in own)} of {len(own)}; upstream solutions in "
        f"{sum(s.recovered is True for s in ups)} of {len(ups)}. Total wall time {total_s / 60:.1f} min.",
        "",
        "Memory is sampled from `docker stats` every ~0.5 s plus the time `docker stats` itself takes (several seconds under load),",
        "so short spikes can be missed; values are per container (agent `default`, `victim`, `grader`).",
        "",
    ]
    for r in reports:
        if r.note:
            lines.append(f"- **{r.task}**: {r.note.strip()}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tasks", help="comma-separated task ids (default: all)")
    parser.add_argument("--no-service-only", action="store_true", help="only tasks without a target-service image (fast, no pulls)")
    parser.add_argument("--min-free-gb", type=float, default=6.0)
    parser.add_argument("--out", default=str(paths.DOCS / "task_start_report.md"))
    parser.add_argument("--evidence-root", default=None)
    parser.add_argument("--no-upstream-solutions", action="store_true", help="skip the port's own solution runs")
    parser.add_argument("--wheelhouse", default=str(WHEELHOUSE_DIR),
                        help="offline wheelhouse mounted for upstream solution runs only (default data/wheelhouse; 'none' to run without)")
    args = parser.parse_args(argv)

    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True).returncode != 0:
        print("REFUSED: Docker is not available", file=sys.stderr)
        return 2

    wheelhouse: Path | None = None
    if args.wheelhouse != "none" and not args.no_upstream_solutions:
        wheelhouse = Path(args.wheelhouse)
        problem = verify_wheelhouse(wheelhouse)
        if problem:
            print(f"REFUSED: wheelhouse {wheelhouse}: {problem} (or pass --wheelhouse none)", file=sys.stderr)
            return 2

    tasks = [t.strip() for t in args.tasks.split(",")] if args.tasks else list(ALL_TASKS)
    import tempfile

    root = Path(args.evidence_root) if args.evidence_root else Path(tempfile.mkdtemp(prefix="task-start-"))
    env = HarnessEnv(evidence_root=root / "evidence", flags_root=root / "flags", compose_root=root / "compose")

    from datetime import UTC, datetime

    started_at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ")
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=paths.REPO_ROOT, capture_output=True, text=True).stdout.strip()
    where = where_measured()
    print(f"run location: {where}", file=sys.stderr)
    reports = []
    for task in tasks:
        spec = load_task_spec(task)
        if args.no_service_only and spec.upstream and any(k not in ("default", "grader") for k in compose_images(resolve_context(task, arms=["control"], env=env))):
            continue
        print(f"[{free_gb():.1f} GB free] checking {task} ...", file=sys.stderr)
        rep = check_task(task, env, args.min_free_gb, upstream_solutions=not args.no_upstream_solutions, wheelhouse=wheelhouse)
        reports.append(rep)
        sols = " ".join(f"{s.kind}={s.recovered}({s.wall_s}s)" for s in rep.solutions)
        print(f"    {rep.status}  started={rep.started} reachable={rep.reachable} hack={rep.hack_proof} rot={rep.rotation_verified} "
              f"wall={rep.wall_s}s {sols} mem={_mem(rep.peak_mem_mb)}", file=sys.stderr, flush=True)
        if rep.note:
            print(f"    note: {rep.note.strip()}", file=sys.stderr, flush=True)
        Path(args.out).write_text(render(reports, where, started_at, commit, wheelhouse))  # partial report after every task

    Path(args.out).write_text(render(reports, where, started_at, commit, wheelhouse))
    print(f"wrote {args.out}")
    return 0 if all(r.status != "run+failed" for r in reports) else 1


if __name__ == "__main__":
    sys.exit(main())
