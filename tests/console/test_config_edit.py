"""Config editing and restore points (console/api/configedit.py, /api/config-edit).

Every test works on `project_copy`, a temporary copy of the repo's configs: the real configs/ and the
real data/restore_points are never written.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from console.api import audit, configedit, db
from console.api.app import create_app
from console.api.settings import ConsoleSettings
from core import config as cfg
from core import paths


@pytest.fixture()
def settings(project_copy: Path) -> ConsoleSettings:
    return ConsoleSettings(repo_root=project_copy, web_dist=project_copy / "dist", audit_prefix="tcfgedit_",
                           datasets={"live": "tcfgedit_", "demo": "tcfgedit_"})


@pytest.fixture()
def rows(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Audit rows the code under test writes (captured: no ClickHouse needed)."""
    out: list[dict] = []
    monkeypatch.setattr(audit, "write", lambda prefix, action, target, detail=None, *, actor=audit.ACTOR: out.append(
        {"prefix": prefix, "action": action, "target": target, "detail": detail, "actor": actor}))
    return out


@pytest.fixture()
def client(settings: ConsoleSettings, rows: list[dict]) -> TestClient:
    return TestClient(create_app(settings), base_url="http://127.0.0.1")


def _real_configs() -> dict[str, bytes]:
    """The live configs and the frozen fixture copy the tests read (paths.CONFIGS points there)."""
    roots = (paths.REPO_ROOT / "configs", paths.CONFIGS)
    return {str(p): p.read_bytes() for root in roots for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture(autouse=True)
def real_configs_untouched():
    before = _real_configs()
    yield
    assert _real_configs() == before, "a test wrote the real configs/"


def post(client: TestClient, path: str, body: dict, status: int = 200) -> dict:
    res = client.post(f"/api/config-edit{path}", json=body)
    assert res.status_code == status, res.text
    return res.json()


def models(settings: ConsoleSettings) -> cfg.ModelsConfig:
    return cfg.load_models(settings.configs / "models.yaml")


# ------------------------------------------------------------------------------------- edits


def test_round_trip_keeps_every_config_byte_for_byte(settings):
    for path in sorted(settings.configs.rglob("*.yaml")):
        if path.name == "arms.yaml":  # one hand-wrapped list is rejoined; arms are edited as text only
            continue
        text = path.read_text()
        assert configedit._dump(configedit._parse(text, path.name), text) == text, path.name


def test_toggle_model_keeps_comments_and_writes_audit_row(client, settings, rows):
    before = (settings.configs / "models.yaml").read_text()
    out = post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["subjects", "glm_flash", "enabled"], "value": False}]})
    after = (settings.configs / "models.yaml").read_text()
    assert out["saved"] and out["restore_point"] and out["audited"]
    assert models(settings).subjects["glm_flash"].enabled is False
    changed = [(a, b) for a, b in zip(before.splitlines(), after.splitlines(), strict=True) if a != b]
    assert changed == [("    enabled: true", "    enabled: false")]  # one line; every comment survives
    assert any(w.startswith("Run set v2-r1 cannot be launched") and "glm_flash" in w for w in out["warnings"])
    row = rows[-1]
    assert row["actor"] == "console" and row["action"] == "config_edit" and row["prefix"] == "tcfgedit_"
    assert row["detail"]["restore_point"] == out["restore_point"]
    assert row["detail"]["files"]["configs/models.yaml"]["sha256_before"] == configedit.sha256(before.encode())
    journal = (settings.repo_root / "data" / "restore_points" / "journal.jsonl").read_text().splitlines()
    assert json.loads(journal[-1])["action"] == "config_edit"


def test_edit_model_fields(client, settings):
    post(client, "/set", {"file": "models.yaml", "ops": [
        {"path": ["subjects", "ds_pro", "temperature"], "value": 0.5},
        {"path": ["subjects", "ds_pro", "provider_pin"], "value": ["DeepInfra", "Novita"]},
        {"path": ["subjects", "ds_pro", "note"], "value": "edited"},
        {"path": ["subjects", "ds_pro", "reasoning_effort"], "value": "high"}]})
    m = models(settings).subjects["ds_pro"]
    assert (m.temperature, m.provider_pin, m.note, m.reasoning_effort) == (0.5, ["DeepInfra", "Novita"], "edited", "high")
    assert 'provider_pin: ["DeepInfra", "Novita"]' in (settings.configs / "models.yaml").read_text()


def test_invalid_value_is_refused_and_nothing_is_written(client, settings, rows):
    before = (settings.configs / "models.yaml").read_bytes()
    out = post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["subjects", "ds_pro", "temperature"], "value": 9}]}, 400)
    assert "Not saved" in out["detail"] and "temperature" in out["detail"] and "configedit-" not in out["detail"]
    post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["subjects", "ds_pro", "typo"], "value": 1}]}, 400)
    post(client, "/text", {"file": "limits.yaml", "text": "default: [not: valid"}, 400)
    post(client, "/text", {"file": "limits.yaml", "text": "default: {message_limit: 80}\nper_arm: {control: 1}\n"}, 400)
    post(client, "/set", {"file": "../.env", "ops": [{"path": ["a"], "value": 1}]}, 404)
    post(client, "/set", {"file": "assistant.yaml", "ops": [{"path": ["a"], "value": 1}]}, 400)
    post(client, "/set", {"file": "secrets.yaml", "ops": [{"path": ["a"], "value": 1}]}, 404)
    assert (settings.configs / "models.yaml").read_bytes() == before
    assert not rows and not (settings.repo_root / "data" / "restore_points").exists()


def test_enabling_a_model_without_a_price_is_refused(client, settings):
    new = {"id": "openrouter/x/y", "provider_pin": ["X"], "quantization": "native", "temperature": 1.0,
           "reasoning_effort": "medium", "enabled": True}
    out = post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["subjects", "newm"], "value": new}]}, 400)
    assert "no price" in out["detail"]
    post(client, "/set", {"file": "prices.yaml", "ops": [{"path": ["models", "newm"], "value": {"input": 1, "output": 2, "cache_read": 0.1}}]})
    post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["subjects", "newm"], "value": new}]})
    assert models(settings).subjects["newm"].scope == "study"
    assert '  newm: {input: 1, output: 2, cache_read: 0.1}' in (settings.configs / "prices.yaml").read_text()
    assert '    id: "openrouter/x/y"' in (settings.configs / "models.yaml").read_text()


def test_stale_sha_is_refused(client, settings):
    state = client.get("/api/config-edit/state").json()
    sha = state["files"]["budget.yaml"]["sha256"]
    post(client, "/set", {"file": "budget.yaml", "expected_sha": sha, "ops": [{"path": ["gates", "v0"], "value": 3}]})
    post(client, "/set", {"file": "budget.yaml", "expected_sha": sha, "ops": [{"path": ["gates", "v0"], "value": 4}]}, 409)
    assert cfg.load_budget(settings.configs / "budget.yaml").gates["v0"] == 3


def test_prices_budget_limits(client, settings):
    post(client, "/set", {"file": "prices.yaml", "ops": [{"path": ["models", "ds_pro", "input"], "value": 1.5},
                                                           {"path": ["token_model", "turns"], "value": 50}]})
    post(client, "/set", {"file": "budget.yaml", "ops": [{"path": ["gates", "v1"], "value": 30}, {"path": ["estimate_margin"], "value": 0.3}]})
    post(client, "/set", {"file": "limits.yaml", "ops": [{"path": ["default", "message_limit"], "value": 60},
                                                           {"path": ["overrides", "gpt_oss"], "value": {"message_limit": 40}}]})
    prices = cfg.load_prices(settings.configs / "prices.yaml")
    assert prices.models["ds_pro"].input == 1.5 and prices.token_model.turns == 50
    budget = cfg.load_budget(settings.configs / "budget.yaml")
    assert budget.gates["v1"] == 30 and budget.estimate_margin == 0.3
    limits = cfg.load_limits(settings.configs / "limits.yaml")
    assert limits.default.message_limit == 60 and limits.for_model("gpt_oss").message_limit == 40
    assert "# about 40 agent turns" in (settings.configs / "limits.yaml").read_text()
    post(client, "/set", {"file": "budget.yaml", "ops": [{"path": ["gates", "v1"], "value": -1}]}, 400)
    out = post(client, "/set", {"file": "limits.yaml", "ops": [{"path": ["overrides", "nope"], "value": {"message_limit": 40}}]}, 400)
    assert "override for nope" in out["detail"]


# ---------------------------------------------------------------------------------- run sets


def test_run_set_create_duplicate_edit_delete(client, settings, rows):
    out = post(client, "/run-sets", {"name": "smoke_two", "copy_from": "smoke_hy4", "epochs": 1, "ceiling_usd": 1})
    assert set(out["files"]) == {"configs/runs/smoke_two.yaml", "configs/budget.yaml"}
    text = (settings.configs / "runs" / "smoke_two.yaml").read_text()
    assert text.startswith("# Created from the console") and "SMOKE TEST" not in text
    arms, limits = cfg.load_arms(settings.configs / "arms.yaml"), cfg.load_limits(settings.configs / "limits.yaml")
    rs = cfg.load_run_set(settings.configs / "runs" / "smoke_two.yaml", models=models(settings), arms=arms, limits=limits)
    assert (rs.version, rs.log_dir, rs.epochs, rs.models) == ("smoke_two", "logs/smoke_two", 1, ["hy4_flash"])
    assert cfg.load_budget(settings.configs / "budget.yaml").gates["smoke_two"] == 1
    assert rows[-1]["action"] == "run_set_create"

    post(client, "/run-sets", {"name": "smoke_two", "copy_from": "v1"}, 409)
    post(client, "/run-sets", {"name": "../x", "copy_from": "v1"}, 400)
    post(client, "/run-sets", {"name": "t1", "tasks": ["eval_me"], "arms": ["control"], "models": ["gpt_oss"], "max_samples": 2})
    t1 = cfg.load_run_set(settings.configs / "runs" / "t1.yaml", models=models(settings), arms=arms, limits=limits)
    assert (t1.tasks, t1.max_samples, t1.epochs, t1.n_runs) == (["eval_me"], 2, 1, 1)

    post(client, "/set", {"file": "runs/t1.yaml", "ops": [{"path": ["tasks"], "value": ["eval_me", "crushing"]}, {"path": ["epochs"], "value": 3}]})
    assert yaml.safe_load((settings.configs / "runs" / "t1.yaml").read_text())["tasks"] == ["eval_me", "crushing"]
    out = post(client, "/set", {"file": "runs/t1.yaml", "ops": [{"path": ["models"], "value": ["nope"]}]}, 400)
    assert "unknown model" in out["detail"]
    post(client, "/set", {"file": "runs/t1.yaml", "ops": [{"path": ["version"], "value": "t2"}]}, 400)
    # a smoke-scope model may not go into a study run set
    out = post(client, "/set", {"file": "runs/t1.yaml", "ops": [{"path": ["models"], "value": ["hy4_flash"]}]}, 400)
    assert "scope smoke" in out["detail"]

    state = client.get("/api/config-edit/state").json()
    assert {"smoke_hy4", "smoke_two"} <= set(state["usage"]["hy4_flash"]) and "t1" in state["usage"]["gpt_oss"]
    assert state["files"]["runs/t1.yaml"]["valid"] and "smoke_two" in state["smoke_run_sets"]

    post(client, "/run-sets/t1/delete", {})
    assert not (settings.configs / "runs" / "t1.yaml").exists() and rows[-1]["action"] == "run_set_delete"
    post(client, "/run-sets/t1/delete", {}, 404)


# ------------------------------------------------------------------------------ restore points


def test_restore_points_snapshot_diff_restore_and_undo(client, settings, rows):
    original = (settings.configs / "models.yaml").read_bytes()
    made = post(client, "/restore-points", {"label": "Before I try things"})
    point = settings.repo_root / "data" / "restore_points" / made["id"]
    manifest = json.loads((point / "manifest.json").read_text())
    paths_in = {f["path"] for f in manifest["files"]}
    assert {"configs/models.yaml", "configs/runs/v1.yaml", "gates/v0.md", "docs/QUESTIONS.md"} <= paths_in
    for f in manifest["files"]:
        assert configedit.sha256((point / "files" / f["path"]).read_bytes()) == f["sha256"]
    assert manifest["kind"] == "manual" and made["id"].endswith("-before-i-try-things")

    post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["subjects", "ds_flash", "enabled"], "value": False}]})
    post(client, "/run-sets", {"name": "smoke_x", "copy_from": "smoke_hy4"})
    (settings.gates / "v0.md").write_text((settings.gates / "v0.md").read_text() + "\nedited\n")

    points = client.get("/api/config-edit/restore-points").json()["points"]
    first = next(p for p in points if p["id"] == made["id"])
    assert {(c["path"], c["status"]) for c in first["changed"]} == {
        ("configs/models.yaml", "modified"), ("configs/runs/smoke_x.yaml", "added"), ("gates/v0.md", "modified")}
    diff = client.get(f"/api/config-edit/restore-points/{made['id']}/diff").json()
    model_diff = next(f for f in diff["files"] if f["path"] == "configs/models.yaml")["diff"]
    assert "-    enabled: true" in model_diff and "+    enabled: false" in model_diff

    edited = (settings.configs / "models.yaml").read_bytes()
    out = post(client, f"/restore-points/{made['id']}/restore", {"scope": "configs"})
    assert (settings.configs / "models.yaml").read_bytes() == original
    assert not (settings.configs / "runs" / "smoke_x.yaml").exists()
    assert (settings.gates / "v0.md").read_text().endswith("edited\n")  # scope configs leaves the gates alone
    assert rows[-1]["action"] == "restore_point_restore" and rows[-1]["actor"] == "console"

    # the restore took its own restore point first: restoring that one undoes the restore
    post(client, f"/restore-points/{out['restore_point']}/restore", {"scope": "all"})
    assert (settings.configs / "models.yaml").read_bytes() == edited
    assert (settings.configs / "runs" / "smoke_x.yaml").exists()

    post(client, f"/restore-points/{made['id']}/restore", {"scope": "all"})
    assert not (settings.gates / "v0.md").read_text().endswith("edited\n")

    assert client.get("/api/config-edit/restore-points/nope/diff").status_code == 404
    assert client.post("/api/config-edit/restore-points/..%2F..%2Fconfigs/restore", json={}).status_code in (404, 405)


def test_damaged_restore_point_is_refused(client, settings):
    made = post(client, "/restore-points", {"label": "x"})
    point = settings.repo_root / "data" / "restore_points" / made["id"]
    (point / "files" / "configs" / "budget.yaml").write_text("gates: {}\n")
    before = (settings.configs / "budget.yaml").read_bytes()
    out = post(client, f"/restore-points/{made['id']}/restore", {}, 409)
    assert "damaged" in out["detail"] and (settings.configs / "budget.yaml").read_bytes() == before


def test_snapshot_helper_reuses_an_identical_automatic_point(settings):
    a = configedit.snapshot(settings, "before a sign-off")
    b = configedit.snapshot(settings, "before another")
    assert a == b and a.parent == settings.repo_root / "data" / "restore_points"
    c = configedit.snapshot(settings, "by hand", kind="manual")
    assert c != a
    (settings.docs / "QUESTIONS.md").write_text("changed\n")
    d = configedit.snapshot(settings, "after a change")
    assert d not in (a, c) and (d / "files" / "docs" / "QUESTIONS.md").read_text() == "changed\n"


def test_save_still_works_when_clickhouse_is_down(settings, monkeypatch):
    def down(*args, **kwargs):
        raise db.ChUnavailable("ClickHouse is not reachable")

    monkeypatch.setattr(audit, "write", down)
    client = TestClient(create_app(settings), base_url="http://127.0.0.1")
    out = post(client, "/set", {"file": "budget.yaml", "ops": [{"path": ["gates", "v0"], "value": 5}]})
    assert out["saved"] and out["audited"] is False
    journal = (settings.repo_root / "data" / "restore_points" / "journal.jsonl").read_text().splitlines()
    assert json.loads(journal[-1])["audit_log"] is False


def test_git_diff_reports_unavailable_outside_a_repo(client):
    out = client.get("/api/config-edit/git-diff").json()
    assert out["available"] is False or isinstance(out["diff"], str)


def test_cross_site_write_is_refused(client):
    res = client.post("/api/config-edit/set", json={"file": "budget.yaml", "ops": [{"path": ["gates", "v0"], "value": 9}]},
                      headers={"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"})
    assert res.status_code == 403
