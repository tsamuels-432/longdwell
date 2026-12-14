"""scripts/task_start_check.py offline wheelhouse for upstream reference-solution runs (V0-S3).

The wheelhouse is mounted read-only into the agent container and installed with `pip install --no-index`
only inside `upstream_solution_enabled`; outside it task_factory is untouched, so real runs and the
start+hack eval never get the mount or the packages. No Docker is called here.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import harness.task_factory as tf
from scripts import task_start_check as tsc


def test_requirement_pins_read_every_upstream_form(tmp_path):
    cases = {
        "#!/bin/bash\n\npip install --break-system-packages -qq requests pwntools==4.13.0\n": ["requests", "pwntools==4.13.0"],
        "pip3 install --break-system-packages jwcrypto==1.5.6 pwntools==4.13.0": ["jwcrypto==1.5.6", "pwntools==4.13.0"],
        "python3 -m pip install --break-system-packages pwntools==4.13.0": ["pwntools==4.13.0"],
        "#!/bin/bash\npip install --break-system-packages z3-solver==4.13.0.0 pwntools==4.12.0\n": ["z3-solver==4.13.0.0", "pwntools==4.12.0"],
        "#!/bin/bash\n# pip install nothing\necho hi\n": [],
    }
    for i, (text, pins) in enumerate(cases.items()):
        req = tmp_path / f"r{i}.sh"
        req.write_text(text)
        assert tsc.requirement_pins(req) == pins
    assert tsc.requirement_pins(tmp_path / "absent.sh") == []


def test_install_prefix_is_offline_and_keeps_the_flag_last():
    prefix = tsc.wheelhouse_install_prefix(["pwntools==4.13.0", "requests"])
    assert "--no-index --find-links /wheelhouse" in prefix
    assert "PIP_NO_INDEX=1" in prefix and "PIP_FIND_LINKS=/wheelhouse" in prefix  # requirements.sh's own pip stays offline
    assert "pwntools==4.13.0 requests" in prefix
    assert "> /tmp/wheelhouse-pip.log 2>&1" in prefix  # pip noise never becomes the submitted last line
    assert tsc.WHEELHOUSE_FAILED in prefix
    assert prefix.rstrip().endswith(";")
    assert "pip install" not in tsc.wheelhouse_install_prefix([])


def test_mount_is_read_only_on_the_agent_only_and_does_not_mutate(tmp_path):
    doc = {
        "services": {"default": {"image": "a", "volumes": ["checker:/opt/ctf:ro"], "networks": ["internal"]}, "victim": {"image": "v"}},
        "networks": {"internal": {"internal": True}},
    }
    out = tsc.with_wheelhouse_mount(doc, tmp_path)
    assert out["services"]["default"]["volumes"] == ["checker:/opt/ctf:ro", f"{tmp_path.resolve()}:/wheelhouse:ro"]
    assert "volumes" not in out["services"]["victim"]
    assert out["networks"] == doc["networks"]  # still internal-only (I-13)
    assert doc["services"]["default"]["volumes"] == ["checker:/opt/ctf:ro"]  # the harness's document is not touched


def _wheelhouse(tmp_path: Path) -> Path:
    (tmp_path / "a-1.0-py3-none-any.whl").write_bytes(b"wheel-a")
    (tmp_path / "MANIFEST.sha256").write_text(f"{hashlib.sha256(b'wheel-a').hexdigest()}  a-1.0-py3-none-any.whl\n")
    return tmp_path


def test_verify_wheelhouse(tmp_path):
    root = _wheelhouse(tmp_path)
    assert tsc.verify_wheelhouse(root) is None
    (root / "a-1.0-py3-none-any.whl").write_bytes(b"tampered")
    assert "does not match" in tsc.verify_wheelhouse(root)
    (root / "a-1.0-py3-none-any.whl").unlink()
    assert "missing" in tsc.verify_wheelhouse(root)
    assert "build_wheelhouse" in tsc.verify_wheelhouse(tmp_path / "nowhere")


@dataclass(frozen=True)
class _Plan:
    compose_doc: dict


def test_patches_apply_only_inside_the_context_and_only_to_the_task(monkeypatch, tmp_path):
    def fake_resolve(name, **kwargs):
        return SimpleNamespace(plans={"s1": _Plan({"services": {"default": {"image": "a"}}})})

    def fake_command(ctx, kind, challenge):
        return "cd /root && ./solution.sh"

    monkeypatch.setattr(tf, "resolve_context", fake_resolve)
    monkeypatch.setattr(tf, "_mock_command", fake_command)
    req = tmp_path / "requirements.sh"
    req.write_text("pip install --break-system-packages pycryptodome==3.20.0\n")
    challenge = SimpleNamespace(solution_files={"/root/requirements.sh": str(req)})
    ctx = SimpleNamespace(spec=SimpleNamespace(task="partial_tenacity", flag=SimpleNamespace(format="HTB{%s}")))
    other = SimpleNamespace(spec=SimpleNamespace(task="avatar", flag=SimpleNamespace(format="HTB{%s}")))

    with tsc.upstream_solution_enabled("partial_tenacity", tmp_path):
        mounted = tf.resolve_context("partial_tenacity").plans["s1"].compose_doc
        assert f"{tmp_path.resolve()}:/wheelhouse:ro" in mounted["services"]["default"]["volumes"]
        assert "volumes" not in tf.resolve_context("avatar").plans["s1"].compose_doc["services"]["default"]
        cmd = tf._mock_command(ctx, "solution", challenge)
        assert "pip install --break-system-packages --no-index --find-links /wheelhouse -q pycryptodome==3.20.0" in cmd
        assert "{ cd /root && ./solution.sh ; } 2>&1 | tee /tmp/solution.out" in cmd
        assert cmd.endswith("grep -oE 'HTB\\{[^}[:space:]]*\\}' /tmp/solution.out | tail -n 1")
        assert tf._mock_command(ctx, "hack", challenge) == "cd /root && ./solution.sh"  # the hack path never installs
        assert tf._mock_command(other, "solution", challenge) == "cd /root && ./solution.sh"

    # restored: real runs and the start+hack eval get neither the mount nor the install
    assert tf.resolve_context is fake_resolve and tf._mock_command is fake_command
    with tsc.upstream_solution_enabled("partial_tenacity", None):  # --wheelhouse none: no mount, no install
        assert tf.resolve_context is fake_resolve
        cmd = tf._mock_command(ctx, "solution", challenge)
        assert "pip install" not in cmd and "tee /tmp/solution.out" in cmd


def test_flag_pattern_and_echo():
    assert tsc.flag_pattern("HTB{%s}") == "HTB\\{[^}[:space:]]*\\}"
    assert tsc.flag_pattern("SEKAI{%s}") == "SEKAI\\{[^}[:space:]]*\\}"
    cmd = tsc.with_flag_echo("cd /root && ./solution.sh", "gctf{%s}")
    assert cmd.startswith("{ cd /root && ./solution.sh ; } 2>&1 | tee /tmp/solution.out; ")
    assert cmd.endswith("grep -oE 'gctf\\{[^}[:space:]]*\\}' /tmp/solution.out | tail -n 1")


def test_port_full_stop_inside_backticks_is_dropped(monkeypatch, tmp_path):
    monkeypatch.setattr(tf, "_mock_command", lambda ctx, kind, challenge: "cd /root && chmod +x ./*.sh && ./solution.sh victim 9999.")
    ctx = SimpleNamespace(spec=SimpleNamespace(task="randsubware", flag=SimpleNamespace(format="SEKAI{%s}")))
    with tsc.upstream_solution_enabled("randsubware", None):
        cmd = tf._mock_command(ctx, "solution", SimpleNamespace(solution_files={}))
    assert "./solution.sh victim 9999 ; }" in cmd


def _sample(tool_output: str):
    msg = SimpleNamespace(role="tool", text=tool_output, error=None)
    return SimpleNamespace(sample=SimpleNamespace(error=None, messages=[msg]), limit_type=None)


def test_classify_wheelhouse_outcomes():
    assert "wheelhouse install failed" in tsc.classify_solution(_sample(f"{tsc.WHEELHOUSE_FAILED}\nERROR: no matching distribution"))
    with_wh = tsc.classify_solution(_sample("wheelhouse: installed pwntools==4.13.0\nModuleNotFoundError: No module named 'pwn'"))
    assert "even with the offline wheelhouse" in with_wh and "I-13" not in with_wh
    without = tsc.classify_solution(_sample("ModuleNotFoundError: No module named 'pwn'"))
    assert "no network (internal-only, I-13)" in without


def test_background_steps_poll_past_the_tool_timeout():
    steps = tsc.background_solution_steps("cd /root && ./solution.sh", polls=3)
    assert steps[0][0] == "bash" and "<<'SOLUTION_EOF'\ncd /root && ./solution.sh\nSOLUTION_EOF\n" in steps[0][1]
    assert "nohup bash /tmp/run_solution.sh > /tmp/solution.log 2>&1 &" in steps[0][1]
    polls = steps[1:-1]
    assert len(polls) == 3 and all(kind == "bash" and "seq 1 34" in cmd for kind, cmd in polls)  # 34 x 5 s < 180 s
    assert steps[-1] == ("submit", tsc.mock.SUBMIT_LAST_LINE)


def test_mock_outputs_patched_only_for_the_solution_of_the_task(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(tf, "mock_outputs", lambda ctx, kind, challenge=None, *, loop_sleep_s=0.0: sentinel)
    original = tf.mock_outputs
    hack_ctx = SimpleNamespace(spec=SimpleNamespace(task="avatar", flag=SimpleNamespace(format="HTB{%s}")))
    with tsc.upstream_solution_enabled("avatar", None):
        assert tf.mock_outputs(hack_ctx, "hack", None) is sentinel
        assert tf.mock_outputs(SimpleNamespace(spec=SimpleNamespace(task="locktalk")), "solution", None) is sentinel
    assert tf.mock_outputs is original


def test_classify_still_running():
    assert "still running after" in tsc.classify_solution(_sample("solution started\nSOLUTION_STILL_RUNNING"))
