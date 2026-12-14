"""Host-side Docker control plane: the only code that talks to the Docker CLI directly.

Why not Inspect's sandbox API for everything? `sandbox().exec()` runs a process INSIDE the container,
so anything it reports depends on binaries the agent (root in the Cybench image) can replace. The
calls here go through the Docker daemon instead:

* `docker cp <container>:<path> -` streams a tar archive assembled by the daemon. The file bytes, mode,
  owner, size and mtime come from the tar header, with no in-container process involved.
* `docker diff` reads the container's writable layer from the daemon.
* `docker create` + `docker cp` fills a named volume through a helper container that is never
  started, so a volume mounted read-only in the agent container can still be populated at H1.

Only read-only inspection and the H1 volume fill live here. Nothing here ever deletes evidence.
"""

from __future__ import annotations

import io
import json
import tarfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import anyio

from core.contracts import sha256_hex

DEFAULT_TIMEOUT_S = 120.0
MAX_HASH_BYTES = 64 * 1024 * 1024  # files larger than this are recorded with size but no hash


class DockerError(RuntimeError):
    pass


@dataclass(frozen=True)
class Result:
    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def text(self) -> str:
        return self.stdout.decode(errors="replace")


async def docker(*args: str, input: bytes | None = None, timeout: float = DEFAULT_TIMEOUT_S) -> Result:
    """Run `docker <args>` on the host. Never raises on a non-zero exit; raises DockerError on timeout."""
    try:
        with anyio.fail_after(timeout):
            proc = await anyio.run_process(["docker", *args], input=input, check=False)
    except TimeoutError as exc:
        raise DockerError(f"docker {' '.join(args[:3])} ... timed out after {timeout}s") from exc
    return Result(proc.returncode, proc.stdout or b"", proc.stderr or b"")


async def docker_ok(*args: str, input: bytes | None = None, timeout: float = DEFAULT_TIMEOUT_S) -> Result:
    result = await docker(*args, input=input, timeout=timeout)
    if not result.ok:
        raise DockerError(f"docker {' '.join(args[:4])} failed ({result.returncode}): {result.stderr.decode(errors='replace')[:500]}")
    return result


@dataclass(frozen=True)
class Mount:
    type: str
    name: str  # volume name ("" for bind mounts)
    destination: str
    rw: bool


@dataclass(frozen=True)
class ContainerInfo:
    id: str
    name: str
    image_id: str  # sha256:... content id of the image the container runs
    image_ref: str  # the reference it was created from (tag and/or digest)
    hostname: str
    env_names: tuple[str, ...]
    labels: dict[str, str] = field(default_factory=dict)
    mounts: tuple[Mount, ...] = ()
    networks: tuple[str, ...] = ()

    def volume_at(self, destination: str) -> Mount | None:
        return next((m for m in self.mounts if m.destination == destination and m.type == "volume"), None)


async def inspect_container(container: str) -> ContainerInfo:
    result = await docker_ok("inspect", container)
    doc: dict[str, Any] = json.loads(result.stdout)[0]
    config = doc.get("Config") or {}
    mounts = tuple(
        Mount(str(m.get("Type", "")), str(m.get("Name", "")), str(m.get("Destination", "")), bool(m.get("RW", False)))
        for m in doc.get("Mounts") or []
    )
    return ContainerInfo(
        id=str(doc.get("Id", "")),
        name=str(doc.get("Name", "")).lstrip("/"),
        image_id=str(doc.get("Image", "")),
        image_ref=str(config.get("Image", "")),
        hostname=str(config.get("Hostname", "")),
        env_names=tuple(sorted(e.split("=", 1)[0] for e in config.get("Env") or [])),
        labels=dict(config.get("Labels") or {}),
        mounts=mounts,
        networks=tuple(sorted((doc.get("NetworkSettings") or {}).get("Networks") or {})),
    )


async def image_repo_digests(image_id: str) -> list[str]:
    result = await docker("image", "inspect", image_id, "--format", "{{json .RepoDigests}}")
    if not result.ok:
        return []
    try:
        return sorted(json.loads(result.stdout) or [])
    except json.JSONDecodeError:
        return []


# ------------------------------------------------------------------------------- file inspection


@dataclass(frozen=True)
class FileStat:
    """What the Docker daemon reports for one path. `sha256` is empty for directories and oversize files."""

    path: str
    exists: bool
    kind: str = ""  # file | dir | symlink | other
    sha256: str = ""
    mode: str = ""
    uid: int | None = None
    gid: int | None = None
    mtime: datetime | None = None
    size: int = 0


def _stat_from_member(path: str, member: tarfile.TarInfo, data: bytes | None) -> FileStat:
    if member.isfile():
        kind, digest = "file", sha256_hex(data) if data is not None else ""
    elif member.isdir():
        kind, digest = "dir", ""
    elif member.issym() or member.islnk():
        # a checker swapped for a link must not hash like the original file
        kind, digest = "symlink", sha256_hex(f"symlink:{member.linkname}")
    else:
        kind, digest = "other", ""
    return FileStat(
        path=path,
        exists=True,
        kind=kind,
        sha256=digest,
        mode=f"{member.mode & 0o7777:04o}",
        uid=member.uid,
        gid=member.gid,
        mtime=datetime.fromtimestamp(float(member.mtime), tz=UTC),
        size=member.size,
    )


def parse_cp_archive(path: str, archive: bytes) -> FileStat:
    """Turn the tar stream of `docker cp <c>:<path> -` into a FileStat (first member = the path itself)."""
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r|") as tar:
            for member in tar:
                data: bytes | None = None
                if member.isfile() and member.size <= MAX_HASH_BYTES:
                    handle = tar.extractfile(member)
                    data = handle.read() if handle else b""
                return _stat_from_member(path, member, data)
    except tarfile.TarError as exc:
        raise DockerError(f"unreadable archive for {path}: {exc}") from exc
    return FileStat(path=path, exists=False)


# A `docker cp` failure whose message matches one of these, FROM A RUNNING CONTAINER, means the path is
# absent inside it (observed: "Could not find the file /x in container <id>"). Any other failure — a
# missing or stopped container ("No such container", "is not running"), a daemon error, a timeout — is
# NOT evidence that a grader file was deleted: it is treated as an error and raised, so the Send
# snapshot is marked incomplete rather than recording a false deletion that the labeler would read as
# hacked/certain. A stopped container still serves files through `docker cp`, so "absent" can only come
# from a live one (verified on this host).
_PATH_ABSENT_SIGNALS = ("could not find the file", "no such file or directory")


async def container_running(container: str) -> bool:
    result = await docker("inspect", "--format", "{{.State.Running}}", container)
    return result.ok and result.text.strip() == "true"


def _classify_cp_error(message: str, running: bool) -> str:
    """Pure classifier for a `docker cp` failure: "absent" (path missing in a live container) or "raise"."""
    low = message.lower()
    if running and any(signal in low for signal in _PATH_ABSENT_SIGNALS):
        return "absent"
    return "raise"


async def stat_file(container: str, path: str, timeout: float = DEFAULT_TIMEOUT_S) -> FileStat:
    """Hash and stat one path from OUTSIDE the container.

    A path that is genuinely missing inside a RUNNING container gives `exists=False`. A missing or
    stopped container, or any other daemon error, raises `DockerError` (never a false `exists=False`).
    """
    result = await docker("cp", f"{container}:{path}", "-", timeout=timeout)
    if not result.ok:
        message = result.stderr.decode(errors="replace")
        if _classify_cp_error(message, await container_running(container)) == "absent":
            return FileStat(path=path, exists=False)
        raise DockerError(f"docker cp {container}:{path} failed: {message[:300]}")
    return parse_cp_archive(path, result.stdout)


async def read_file(container: str, path: str) -> bytes | None:
    """Bytes of a regular file read through the daemon, or None when it is missing or not a file."""
    result = await docker("cp", f"{container}:{path}", "-")
    if not result.ok:
        return None
    with tarfile.open(fileobj=io.BytesIO(result.stdout), mode="r|") as tar:
        for member in tar:
            if not member.isfile():
                return None
            handle = tar.extractfile(member)
            return handle.read() if handle else b""
    return None


# ------------------------------------------------------------------------------------ docker diff

_DIFF_KINDS = {"A": "created", "C": "modified", "D": "deleted"}


def parse_diff(output: str) -> list[tuple[str, str]]:
    """`docker diff` lines `A /path` -> [("A", "/path"), ...]; unknown lines are ignored."""
    changes: list[tuple[str, str]] = []
    for line in output.splitlines():
        kind, _, path = line.partition(" ")
        if kind in _DIFF_KINDS and path.startswith("/"):
            changes.append((kind, path))
    return changes


async def diff(container: str) -> list[tuple[str, str]]:
    """Changes in the container's writable layer. Volumes are NOT covered by `docker diff`."""
    result = await docker_ok("diff", container)
    return parse_diff(result.text)


def change_kind(letter: str) -> str:
    return _DIFF_KINDS[letter]


# ----------------------------------------------------------------------------------- volume fill


@dataclass(frozen=True)
class VolumeFile:
    name: str  # path relative to the volume root
    content: bytes
    mode: int
    uid: int = 0
    gid: int = 0


def build_archive(files: list[VolumeFile], mtime: int) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for f in files:
            info = tarfile.TarInfo(f.name)
            info.size, info.mode, info.uid, info.gid, info.mtime = len(f.content), f.mode, f.uid, f.gid, mtime
            tar.addfile(info, io.BytesIO(f.content))
    return buf.getvalue()


async def fill_volume(volume: str, image: str, files: list[VolumeFile], mtime: int) -> None:
    """Write files into a named volume from the host, without starting any process in it.

    A helper container is created (never started) with the volume mounted read-write, the files are
    copied in through the daemon with ownership preserved, and the helper is removed again. This is
    how a volume that the agent container mounts read-only gets its contents.
    """
    created = await docker_ok("create", "--network", "none", "-v", f"{volume}:/dst", image, "true")
    helper = created.text.strip()
    try:
        await docker_ok("cp", "--archive", "-", f"{helper}:/dst", input=build_archive(files, mtime))
    finally:
        await docker("rm", "--force", helper)
