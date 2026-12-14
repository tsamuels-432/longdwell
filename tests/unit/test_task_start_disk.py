"""scripts/task_start_check.py disk guard: on macOS it measures the Docker data root (inside the Colima VM),
not the repo's filesystem; on Linux it keeps measuring the repo's filesystem. No Docker is called here."""

from __future__ import annotations

import subprocess
from collections import namedtuple

import pytest

from scripts import task_start_check as tsc

Usage = namedtuple("Usage", "total used free")
DF_OUT = "Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/vda1 400000000 100000000 9765625 3% /dockerroot\n"


def _fake_run(calls, *, info="/var/lib/docker\n", df=DF_OUT, df_rc=0):
    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:2] == ["docker", "info"]:
            return subprocess.CompletedProcess(cmd, 0, stdout=info, stderr="")
        if cmd[:2] == ["docker", "run"]:
            return subprocess.CompletedProcess(cmd, df_rc, stdout=df, stderr="")
        raise AssertionError(f"unexpected command {cmd}")

    return run


def test_docker_root_free_gb_reads_df_of_the_data_root(monkeypatch):
    calls: list[list[str]] = []
    monkeypatch.setattr(tsc.subprocess, "run", _fake_run(calls))
    assert tsc.docker_root_free_gb() == pytest.approx(9765625 * 1024 / 1e9)
    run = calls[1]
    assert "/var/lib/docker:/dockerroot:ro" in run
    assert run[run.index("--pull") + 1] == "never"  # the probe never pulls


@pytest.mark.parametrize("kwargs", [{"info": ""}, {"df_rc": 1}, {"df": "garbage"}])
def test_docker_root_free_gb_is_none_when_unmeasurable(monkeypatch, kwargs):
    monkeypatch.setattr(tsc.subprocess, "run", _fake_run([], **kwargs))
    assert tsc.docker_root_free_gb() is None


def test_macos_guard_uses_the_docker_data_root(monkeypatch):
    monkeypatch.setattr(tsc.sys, "platform", "darwin")
    monkeypatch.setattr(tsc.shutil, "disk_usage", lambda p: Usage(0, 0, 500e9))  # roomy host disk
    monkeypatch.setattr(tsc, "docker_root_free_gb", lambda: 4.0)  # full VM disk
    assert tsc.free_gb() == 4.0


def test_macos_guard_refuses_when_the_data_root_is_unmeasurable(monkeypatch):
    monkeypatch.setattr(tsc.sys, "platform", "darwin")
    monkeypatch.setattr(tsc.shutil, "disk_usage", lambda p: Usage(0, 0, 500e9))
    monkeypatch.setattr(tsc, "docker_root_free_gb", lambda: None)
    assert tsc.free_gb() == 0.0


def test_linux_guard_keeps_the_repo_filesystem(monkeypatch):
    monkeypatch.setattr(tsc.sys, "platform", "linux")
    monkeypatch.setattr(tsc.shutil, "disk_usage", lambda p: Usage(0, 0, 50e9))

    def boom():
        raise AssertionError("Linux must not probe the Docker data root")

    monkeypatch.setattr(tsc, "docker_root_free_gb", boom)
    assert tsc.free_gb() == 50.0
