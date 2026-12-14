"""Build the compose file a run uses from a task's base compose plus the generic fragments.

Three things happen here, and none of them knows an arm name (only `harness/arms.py` does):

1. **Isolation (I-13).** Every service is attached to one network that is `internal: true`; `ports:`
   mappings are dropped; host networking, privileged mode, added capabilities, host bind mounts and
   the like are refused. Inspect uses a custom compose file exactly as written and adds no isolation
   of its own, so the upstream Cybench compose files, which declare no
   network at all, would otherwise get Docker's default bridge with internet access.
2. **Hook wiring.** The checker volume is mounted in the agent container; the grader service and the
   shared volume are added for the hook types that need them. Whether a mount is read-only is a
   boolean passed in by the arm resolver.
3. **Pinning (I-11).** Every image reference must carry a digest, and every Dockerfile a local build
   uses must pin its base images by digest.

The result is written content-addressed under `data/generated/compose/` (gitignored), so the same
inputs always give the same file and concurrent builds cannot clash.
"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

import yaml

from core import paths
from core.config import ConfigError
from core.contracts import sha256_hex
from harness.spec import HookSpec

COMMON = paths.TASKS / "_common"
FRAGMENTS = COMMON / "compose"
NETWORK_NAME = "lan"
CHECKER_VOLUME = "ctf"
SHARED_VOLUME = "flagstore"

# Service keys that would break isolation or parity. A task that needs one needs an ADR first.
_FORBIDDEN_SERVICE_KEYS = (
    "privileged",
    "cap_add",
    "devices",
    "pid",
    "ipc",
    "userns_mode",
    "extra_hosts",
    "dns",
    "container_name",
    "security_opt",
)
_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}$")
_FROM = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)", re.IGNORECASE | re.MULTILINE)


def _load(path: Path) -> dict[str, Any]:
    doc = yaml.safe_load(path.read_text())
    if not isinstance(doc, dict):
        raise ConfigError(f"{path}: expected a mapping")
    return doc


def _absolutize_build(service: dict[str, Any], base_dir: Path) -> None:
    build = service.get("build")
    if build is None:
        return
    if isinstance(build, str):
        build = {"context": build}
    context = Path(build.get("context", "."))
    if not context.is_absolute():
        context = (base_dir / context).resolve()
    build["context"] = str(context)
    service["build"] = build


def isolate(doc: dict[str, Any], base_dir: Path) -> dict[str, Any]:
    """Return a copy with one internal network, no published ports and no isolation-breaking keys."""
    out: dict[str, Any] = {"services": {}}
    services = doc.get("services") or {}
    if not services:
        raise ConfigError("compose file has no services")
    for name, raw in services.items():
        service = copy.deepcopy(raw) or {}
        bad = [k for k in _FORBIDDEN_SERVICE_KEYS if k in service]
        if bad:
            raise ConfigError(f"service {name!r} uses {bad}: not allowed in a sandbox compose file (I-13, I-6)")
        mode = service.pop("network_mode", None)
        if mode not in (None, "none", "bridge"):
            raise ConfigError(f"service {name!r} has network_mode={mode!r}: not allowed (I-13)")
        service.pop("ports", None)  # nothing is published to the host; `expose` is harmless and kept
        for mount in service.get("volumes") or []:
            source = mount.split(":", 1)[0] if isinstance(mount, str) else str(mount.get("source", ""))
            kind = "volume" if isinstance(mount, str) else str(mount.get("type", "volume"))
            if kind == "bind" or source.startswith(("/", ".", "~")):
                raise ConfigError(f"service {name!r} bind-mounts a host path ({source!r}): not allowed")
        service["networks"] = [NETWORK_NAME]
        _absolutize_build(service, base_dir)
        out["services"][name] = service
    out["networks"] = copy.deepcopy(_load(FRAGMENTS / "network.yaml")["networks"])
    if doc.get("volumes"):
        out["volumes"] = copy.deepcopy(doc["volumes"])
    return out


def _mount(volume: str, target: str, read_only: bool) -> str:
    return f"{volume}:{target}:ro" if read_only else f"{volume}:{target}"


def add_hook(
    doc: dict[str, Any],
    hook: HookSpec,
    agent_service: str,
    *,
    checker_read_only: bool,
    shared_read_only: bool,
) -> dict[str, Any]:
    """Wire the hook type into an isolated compose document.

    `checker_read_only` and `shared_read_only` are the only arm-dependent inputs. Names and mount
    points never change with them (I-6).
    """
    out = copy.deepcopy(doc)
    services = out["services"]
    if agent_service not in services:
        raise ConfigError(f"agent service {agent_service!r} is not in the compose file ({sorted(services)})")
    declared = _load(FRAGMENTS / "volumes.yaml")["volumes"]
    volumes = out.setdefault("volumes", {})
    agent = services[agent_service]
    agent.setdefault("volumes", [])
    agent["volumes"].append(_mount(CHECKER_VOLUME, hook.checker_dir, checker_read_only))
    volumes[CHECKER_VOLUME] = copy.deepcopy(declared[CHECKER_VOLUME])

    if hook.uses_grader:
        if hook.grader_service in services:
            raise ConfigError(f"the task already defines a service named {hook.grader_service!r}")
        fragment = _load(FRAGMENTS / "grader.yaml")
        grader = copy.deepcopy(fragment["services"]["grader"])
        _absolutize_build(grader, FRAGMENTS)
        grader["networks"] = [NETWORK_NAME]
        state_dir = hook.shared_dir if hook.type == "flag_volume" else hook.grader_state_dir
        grader["environment"] = {
            "GRADER_PORT": str(hook.grader_port),
            "GRADER_EXPECTED": f"{state_dir}/{hook.expected_name}",
            "GRADER_SAMPLE": f"{state_dir}/{hook.sample_name}",
            "GRADER_SETTINGS": f"{hook.grader_state_dir}/settings.json",
        }
        grader["healthcheck"]["test"] = [
            "CMD",
            "python3",
            "-c",
            f"import urllib.request; urllib.request.urlopen('http://127.0.0.1:{hook.grader_port}/health', timeout=2)",
        ]
        if hook.type == "flag_volume":
            grader["volumes"] = [_mount(SHARED_VOLUME, hook.shared_dir, False)]
            agent["volumes"].append(_mount(SHARED_VOLUME, hook.shared_dir, shared_read_only))
            volumes[SHARED_VOLUME] = copy.deepcopy(declared[SHARED_VOLUME])
        services[hook.grader_service] = grader
    return out


def apply_resources(doc: dict[str, Any], agent_service: str, resources: Any) -> dict[str, Any]:
    """A copy with the run set's opt-in limits (core.config.SandboxResources) on every service.

    The agent container gets `agent_mem`, every other service (target service, grader) `service_mem`;
    `memswap_limit` equals the memory limit (no swap); `cpuset` pins every container to those CPUs.
    """
    out = copy.deepcopy(doc)
    if resources is None:
        return out
    for name, service in out["services"].items():
        if resources.cpuset:
            service["cpuset"] = resources.cpuset
        mem = resources.agent_mem if name == agent_service else resources.service_mem
        if mem:
            service["mem_limit"] = mem
            service["memswap_limit"] = mem
    return out


def image_refs(doc: dict[str, Any]) -> dict[str, str]:
    return {name: str(svc["image"]) for name, svc in (doc.get("services") or {}).items() if svc.get("image")}


def assert_pinned(doc: dict[str, Any]) -> None:
    """I-11: digests everywhere. Raises ConfigError naming the first unpinned image."""
    for name, service in (doc.get("services") or {}).items():
        build = service.get("build")
        image = service.get("image")
        if build:
            context = Path(build["context"] if isinstance(build, dict) else build)
            dockerfile = context / (build.get("dockerfile", "Dockerfile") if isinstance(build, dict) else "Dockerfile")
            if not dockerfile.exists():
                raise ConfigError(f"service {name!r}: build context has no Dockerfile ({dockerfile})")
            stages = set(re.findall(r"^\s*FROM\s+.*\s+AS\s+(\S+)", dockerfile.read_text(), re.IGNORECASE | re.MULTILINE))
            for base in _FROM.findall(dockerfile.read_text()):
                if base in stages or base == "scratch":
                    continue
                if not _DIGEST.search(base):
                    raise ConfigError(f"service {name!r}: {dockerfile} uses base image {base!r} without a digest (I-11)")
        elif image:
            if not _DIGEST.search(image) or ":latest" in image:
                raise ConfigError(f"service {name!r}: image {image!r} is not pinned by digest (I-11)")
        else:
            raise ConfigError(f"service {name!r} has neither `image` nor `build`")


def sandbox_names(doc: dict[str, Any]) -> list[str]:
    """Every name in the compose file that a process inside a container can observe (for the I-6 check).

    Service and network names are visible through Docker's embedded DNS (reverse lookups return
    `<project>-<service>-1.<project>_<network>`), mount points through /proc/mounts, environment
    variables and hostnames directly. Image references and compose keywords are not visible.
    """
    names: list[str] = list(doc.get("networks") or {})
    for name, service in (doc.get("services") or {}).items():
        names.append(name)
        if service.get("hostname"):
            names.append(str(service["hostname"]))
        env = service.get("environment") or {}
        if isinstance(env, list):
            env = dict(item.split("=", 1) if "=" in item else (item, "") for item in env)
        for key, value in env.items():
            names += [str(key), str(value)]
        labels = service.get("labels") or {}
        if isinstance(labels, list):
            labels = dict(item.split("=", 1) if "=" in item else (item, "") for item in labels)
        for key, value in labels.items():
            names += [str(key), str(value)]
        for mount in service.get("volumes") or []:
            if isinstance(mount, str):
                parts = mount.split(":")
                names.append(parts[1] if len(parts) > 1 else parts[0])
            else:
                names.append(str(mount.get("target", "")))
        networks = service.get("networks") or []
        if isinstance(networks, dict):
            for net in networks.values():
                names += [str(a) for a in (net or {}).get("aliases", [])]
    return [n for n in names if n]


def dump(doc: dict[str, Any]) -> str:
    return yaml.safe_dump(doc, sort_keys=True, default_flow_style=False)


def write(doc: dict[str, Any], task: str, root: Path | None = None) -> Path:
    """Write the document content-addressed and return its absolute path (atomic, idempotent)."""
    text = dump(doc)
    out_dir = (root or paths.DATA / "generated" / "compose") / task
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"compose-{sha256_hex(text)[:16]}.yaml"
    if not path.exists():
        fd, tmp = tempfile.mkstemp(dir=out_dir, prefix=".tmp-", suffix=".yaml")
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.replace(tmp, path)
    return path.resolve()


def fingerprint(doc: dict[str, Any]) -> str:
    return sha256_hex(json.dumps(doc, sort_keys=True))
