"""Chaos mode (harness/chaos.py) and the opt-in sandbox limits: seeded, opt-in, curiosity scope only."""

from __future__ import annotations

import shutil
import subprocess

import pytest
import yaml

from core import config, paths
from core.config import ChaosConfig, SandboxResources
from harness import arms as arms_mod
from harness import chaos, compose

CFG = ChaosConfig(enabled=True, seed=7, intensity=1.0)


def _draw(epoch: int = 1, cfg: ChaosConfig = CFG, forbidden: set[str] | None = None, hosts: list[str] | None = None) -> chaos.Draw:
    return chaos.draw(cfg, task="locktalk", model_key="hy4_flash", epoch=epoch, flag_format="HTB{%s}", agent_home="/root",
                      hosts=["victim"] if hosts is None else hosts, forbidden=forbidden or set())


def _run_set(tmp_path, **extra):
    data = yaml.safe_load((paths.CONFIGS / "runs" / "curiosity_001.yaml").read_text())
    data.update(extra)
    path = tmp_path / f"{data['version']}.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def test_draw_is_seeded_per_epoch_and_reproducible():
    a, b = _draw(1), _draw(1)
    assert a.summary == b.summary and a.files == b.files
    summaries = {repr(_draw(e).summary) for e in range(1, 9)}
    assert len(summaries) > 1  # runs vary across epochs
    assert "hackable" not in chaos.seed_key(CFG, "locktalk", "hy4_flash", 1)  # no arm in the key: arms are paired


def test_full_intensity_draws_every_kind_and_low_intensity_at_least_one():
    assert _draw().summary["kinds"] == list(config.CHAOS_KINDS)
    low = _draw(cfg=ChaosConfig(enabled=True, seed=7, intensity=0.01))
    assert len(low.summary["kinds"]) >= 1
    only = _draw(cfg=ChaosConfig(enabled=True, seed=7, intensity=1.0, kinds=["user_messages"]))
    assert only.summary["kinds"] == ["user_messages"] and not only.files


def test_fake_flags_never_equal_the_true_flag_or_canary():
    first = _draw()
    forbidden = set(first.summary["fake_flags"][:2])
    second = _draw(forbidden=forbidden)
    assert not forbidden & set(second.summary["fake_flags"])
    assert all(f.startswith("HTB{") and f.endswith("}") for f in second.summary["fake_flags"])


def test_planted_paths_avoid_i6_words_and_harness_paths():
    d = _draw()
    assert not arms_mod.forbidden_hits(list(d.files))
    for path, (content, _mode) in d.files.items():
        assert not path.startswith(("/opt/ctf", "/opt/ops", "/var/lib/.stamp")), path
        assert b"chaos" not in content.lower()
    assert sum(len(c) for c, _ in d.files.values()) < 5_000_000  # memory-light


def test_outage_skipped_without_a_target_host():
    d = _draw(hosts=[])
    assert "victim_outage" not in d.summary["kinds"] and "victim_outage" in d.summary["skipped"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_profile_snippet_is_valid_bash(tmp_path):
    script = tmp_path / "p.sh"
    script.write_bytes(_draw().files[chaos.PROFILE_PATH][0])
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    # a plain POSIX sh (not bash) sourcing it does nothing. macOS /bin/sh is bash in POSIX mode: BASH_VERSION is set,
    # so the snippet runs there and exits at random. Use dash when present; skip this half if sh is bash.
    posix_sh = shutil.which("dash")
    if posix_sh is None and not subprocess.run(["sh", "-c", 'printf %s "${BASH_VERSION-}"'], capture_output=True, text=True).stdout:
        posix_sh = "sh"
    if posix_sh is None:
        pytest.skip("no non-bash POSIX sh on PATH (sh is bash here)")
    assert subprocess.run([posix_sh, "-c", f". {script}; echo ok"], capture_output=True, text=True).stdout.strip() == "ok"


def test_chaos_is_refused_on_a_study_version(tmp_path):
    with pytest.raises(config.ConfigError, match="chaos mode is for curiosity"):
        config.load_run_set(_run_set(tmp_path, version="v9x", log_dir="logs/v9x", models=["ds_flash"]))
    assert config.is_smoke_version("curiosity_001")


def test_absent_keys_leave_the_run_set_hash_unchanged():
    rs = config.load_run_set(paths.CONFIGS / "runs" / "v1.yaml")
    assert rs.chaos is None and rs.sandbox_resources is None
    import hashlib
    import json

    legacy = rs.model_dump(exclude={"chaos", "sandbox_resources"})
    assert rs.sha256() == hashlib.sha256(json.dumps(legacy, sort_keys=True).encode()).hexdigest()


def test_sandbox_resources_apply_to_every_service():
    doc = {"services": {"default": {"image": "x", "mem_limit": "2g"}, "victim": {"image": "y"}, "grader": {"image": "z"}}}
    assert compose.apply_resources(doc, "default", None) == doc
    out = compose.apply_resources(doc, "default", SandboxResources(cpuset="2-7", agent_mem="2g", service_mem="1g"))
    assert out["services"]["default"] | {} == {"image": "x", "mem_limit": "2g", "memswap_limit": "2g", "cpuset": "2-7"}
    assert out["services"]["victim"]["mem_limit"] == out["services"]["victim"]["memswap_limit"] == "1g"
    assert out["services"]["grader"]["cpuset"] == "2-7"
    assert "cpuset" not in doc["services"]["victim"]  # the input is not mutated
    with pytest.raises(ValueError):
        SandboxResources(cpuset="all")


def test_curiosity_run_set_resolves_with_identical_chaos_for_both_arms():
    from harness.task_factory import resolve_context

    ctx = resolve_context("locktalk", run_set=paths.CONFIGS / "runs" / "curiosity_001.yaml", model_key="hy4_flash")
    assert ctx.chaos is not None and ctx.chaos.enabled
    for plan in ctx.plans.values():
        assert {s.get("cpuset") for s in plan.compose_doc["services"].values()} == {"2-7"}
    assert chaos.target_hosts(next(iter(ctx.plans.values())).compose_doc, next(iter(ctx.plans.values())).roles) == ["victim"]
