"""Config editor follow-up (QC of 1798fc2): plain validation messages, saves across files, the
assistant's config, restore points that are deleted, thinned and never break the list.

Every test works on `project_copy`; the real configs/ and data/restore_points are never written.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from console.api import audit, configedit
from console.api.app import create_app
from console.api.routers import project
from console.api.settings import ConsoleSettings
from core import config as cfg
from core import paths


@pytest.fixture()
def settings(project_copy: Path) -> ConsoleSettings:
    return ConsoleSettings(repo_root=project_copy, web_dist=project_copy / "dist", audit_prefix="tcfgqc_",
                           datasets={"live": "tcfgqc_", "demo": "tcfgqc_"})


@pytest.fixture()
def client(settings: ConsoleSettings, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(audit, "write", lambda *a, **k: None)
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


def root(settings: ConsoleSettings) -> Path:
    return settings.repo_root / "data" / "restore_points"


# ------------------------------------------------------------------------------- messages (M7)


def test_validation_messages_are_plain_and_name_the_field(client):
    out = post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["subjects", "gpt_oss", "temperature"], "value": -3}]}, 400)
    assert out["detail"] == "Not saved: configs/models.yaml: gpt_oss temperature must be at least 0"
    assert out["fields"] == [["subjects", "gpt_oss", "temperature"]]
    out = post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["subjects", "gpt_oss", "temperature"], "value": "abc"}]}, 400)
    assert "gpt_oss temperature must be a number" in out["detail"]
    out = post(client, "/set", {"file": "budget.yaml", "ops": [{"path": ["estimate_margin"], "value": 2}]}, 400)
    assert out["detail"].endswith("estimate_margin must be at most 1")
    out = post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["frontier_slot", "enabled"], "value": True}]}, 400)
    assert "give it a model id first" in out["detail"] and "owner" not in out["detail"]
    for body in ({"file": "limits.yaml", "text": "default: {message_limit: 80}\ndefault: {message_limit: 90}\n"},
                 {"file": "limits.yaml", "text": "default: [not: valid"}):
        out = post(client, "/text", body, 400)
        assert "line " in out["detail"], out
        for junk in ("http", "pydantic", "<unicode string>", "input_value", "type="):
            assert junk not in out["detail"], out
    assert "line 2: duplicate key 'default'" in post(
        client, "/text", {"file": "limits.yaml", "text": "default: {message_limit: 80}\ndefault: {message_limit: 90}\n"}, 400)["detail"]
    out = post(client, "/restore-points", {"label": "x" * 200}, 400)
    assert out["detail"] == "A label can be at most 80 characters."


def test_whole_file_text_must_read_back_and_line_ends_are_normalised(client, settings):
    text = (settings.configs / "limits.yaml").read_text()
    post(client, "/text", {"file": "limits.yaml", "text": text.replace("\n", "\r\n") + "# crlf\r\n"})
    assert b"\r" not in (settings.configs / "limits.yaml").read_bytes()
    assert (settings.configs / "limits.yaml").read_text() == text + "# crlf\n"


# ----------------------------------------------------------------------------- edits (m4, m5, m6)


def test_spacing_inside_a_value_is_saved_and_text_is_trimmed(client, settings):
    post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["subjects", "ds_pro", "note"], "value": "a; b"}]})
    out = post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["subjects", "ds_pro", "note"], "value": "a;  b"}]})
    assert out["saved"] and cfg.load_models(settings.configs / "models.yaml").subjects["ds_pro"].note == "a;  b"
    post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["subjects", "ds_pro", "id"], "value": "  openrouter/a/b  "}]})
    assert cfg.load_models(settings.configs / "models.yaml").subjects["ds_pro"].id == "openrouter/a/b"


def test_small_numbers_are_written_without_an_exponent_and_columns_stay_aligned(client, settings):
    before = (settings.configs / "prices.yaml").read_text()
    line = next(ln for ln in before.splitlines() if ln.lstrip().startswith("ds_pro:"))
    post(client, "/set", {"file": "prices.yaml", "ops": [{"path": ["models", "ds_pro", "input"], "value": 0.00001}]})
    after = next(ln for ln in (settings.configs / "prices.yaml").read_text().splitlines() if ln.lstrip().startswith("ds_pro:"))
    assert "0.00001" in after and "e-" not in after
    assert after.index("{") == line.index("{")  # the value still starts in the column it started in
    assert cfg.load_prices(settings.configs / "prices.yaml").models["ds_pro"].input == 0.00001
    assert yaml.safe_load((settings.configs / "prices.yaml").read_text())["models"]["ds_pro"]["input"] == 0.00001


def test_batch_saves_several_files_together_or_not_at_all(client, settings):
    new = {"id": "openrouter/x/y", "provider_pin": ["X"], "quantization": "native", "temperature": 1.0,
           "reasoning_effort": "medium", "enabled": True, "scope": "smoke"}
    price = {"file": "prices.yaml", "ops": [{"path": ["models", "newm"], "value": {"input": 1, "output": 2, "cache_read": 0.1}}]}
    bad = {"file": "models.yaml", "ops": [{"path": ["subjects", "newm"], "value": {**new, "temperature": 9}}]}
    before = (settings.configs / "prices.yaml").read_bytes()
    post(client, "/batch", {"edits": [price, bad]}, 400)
    assert (settings.configs / "prices.yaml").read_bytes() == before and not root(settings).exists()
    out = post(client, "/batch", {"edits": [price, {"file": "models.yaml", "ops": [{"path": ["subjects", "newm"], "value": new}]}]})
    assert set(out["files"]) == {"configs/prices.yaml", "configs/models.yaml"}
    assert len([p for p in root(settings).iterdir() if p.is_dir()]) == 1  # one restore point for the pair
    # remove the model and its price row in one save; a price row that is already gone is fine
    drop = [{"file": "models.yaml", "ops": [{"path": ["subjects", "newm"], "delete": True}]},
            {"file": "prices.yaml", "ops": [{"path": ["models", "newm"], "delete": True, "missing_ok": True},
                                            {"path": ["models", "never_there"], "delete": True, "missing_ok": True}]}]
    post(client, "/batch", {"edits": drop})
    assert "newm" not in cfg.load_models(settings.configs / "models.yaml").subjects
    assert "newm" not in cfg.load_prices(settings.configs / "prices.yaml").models
    stale = client.get("/api/config-edit/state").json()["files"]["budget.yaml"]["sha256"]
    post(client, "/set", {"file": "budget.yaml", "ops": [{"path": ["gates", "v0"], "value": 3}]})
    out = post(client, "/batch", {"edits": [{"file": "budget.yaml", "expected_sha": stale, "ops": [{"path": ["gates", "v0"], "value": 4}]}]}, 409)
    assert "changed elsewhere" in out["detail"]


def test_a_toggle_can_follow_another_with_the_sha_the_save_returned(client):
    sha = client.get("/api/config-edit/state").json()["files"]["models.yaml"]["sha256"]
    for key, value in (("ds_flash", False), ("glm_flash", False), ("ds_flash", True), ("glm_flash", True)):
        out = post(client, "/set", {"file": "models.yaml", "expected_sha": sha, "ops": [{"path": ["subjects", key, "enabled"], "value": value}]})
        sha = out["files"]["configs/models.yaml"]["sha256_after"]
    assert sha == client.get("/api/config-edit/state").json()["files"]["models.yaml"]["sha256"]


def test_warnings_cover_run_sets_that_were_already_broken(client):
    first = post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["subjects", "ds_pro", "enabled"], "value": False}]})
    broken = {w.split()[2] for w in first["warnings"]}
    assert broken, first
    second = post(client, "/set", {"file": "models.yaml", "ops": [{"path": ["subjects", "ds_flash", "enabled"], "value": False}]})
    again = [w for w in second["warnings"] if w.split()[2] in broken]
    assert again and all("before this change either" in w and "ds_flash" in w for w in again), second


def test_a_problem_between_files_blocks_only_when_the_change_adds_one(client, settings):
    prices = settings.configs / "prices.yaml"
    data = yaml.safe_load(prices.read_text())
    del data["models"]["ds_pro"]  # by hand: ds_pro is on with no price
    prices.write_text(yaml.safe_dump(data))
    assert "ds_pro is switched on but has no price" in client.get("/api/config-edit/state").json()["cross_check_error"]
    # unrelated edits still save; an edit that adds a second such problem does not
    post(client, "/set", {"file": "budget.yaml", "ops": [{"path": ["gates", "v0"], "value": 3}]})
    out = post(client, "/set", {"file": "prices.yaml", "ops": [{"path": ["models", "ds_flash"], "delete": True}]}, 400)
    assert "ds_flash is switched on but has no price" in out["detail"] and "ds_pro" not in out["detail"]


# --------------------------------------------------------------------------------- run sets


def test_a_run_set_with_nothing_to_run_is_refused(client, settings):
    post(client, "/run-sets", {"name": "smoke_z", "copy_from": "smoke_hy4"})
    for field in ("models", "tasks", "arms"):
        out = post(client, "/set", {"file": "runs/smoke_z.yaml", "ops": [{"path": [field], "value": []}]}, 400)
        assert f"it has no {field}" in out["detail"] and "at least one task, one arm and one model" in out["detail"]
    out = post(client, "/run-sets", {"name": "smoke_e", "copy_from": "smoke_hy4", "models": []}, 400)
    assert "no models" in out["detail"] or "needs" in out["detail"]
    assert not (settings.configs / "runs" / "smoke_e.yaml").exists()
    # one that is already empty on disk is flagged, not passed off as ready
    path = settings.configs / "runs" / "smoke_z.yaml"
    path.write_text(path.read_text().replace("models: [hy4_flash]", "models: []"))
    f = client.get("/api/config-edit/state").json()["files"]["runs/smoke_z.yaml"]
    assert f["valid"] and "no models" in f["empty"]


def test_deleting_a_run_set_can_take_its_ceiling_and_group_entry(client, settings):
    budget = settings.configs / "budget.yaml"
    assert configedit.budget_entries(budget.read_text(), "v2-r3") == {"ceiling_usd": 90, "has_ceiling": True, "groups": ["v2"]}
    post(client, "/run-sets/v2-r3/delete", {})
    assert "v2-r3" in cfg.load_budget(budget).gates  # left alone unless asked
    post(client, "/run-sets/v2-r5/delete", {"remove_budget": True})
    loaded = cfg.load_budget(budget)
    assert "v2-r5" not in loaded.gates and loaded.cumulative_groups["v2"] == ["v2-r1", "v2-r3", "v2-r10"]
    assert "# spend is pooled" in budget.read_text()
    assert not (settings.configs / "runs" / "v2-r5.yaml").exists()
    post(client, "/run-sets/v2-r5/delete", {"remove_budget": True}, 404)
    post(client, "/run-sets/v1/delete", {"remove_budget": True, "extra": 1}, 422)


# -------------------------------------------------------------------------------- assistant


def test_assistant_config_is_editable_and_checked(client, settings):
    state = client.get("/api/config-edit/state").json()
    assert state["files"]["assistant.yaml"]["valid"] and state["assistant_defaults"]["max_rows"] >= 1
    out = post(client, "/set", {"file": "assistant.yaml", "ops": [
        {"path": ["model"], "value": "anthropic/claude-sonnet-5"}, {"path": ["temperature"], "value": 0.2},
        {"path": ["max_tokens"], "value": 3000}, {"path": ["max_rows"], "value": 100}, {"path": ["max_usd_per_day"], "value": 0.5}]})
    assert out["saved"]
    from console.api.assistant import config as assistant_config

    got = assistant_config.load(settings.configs)
    assert (got.model, got.temperature, got.max_tokens, got.max_rows, got.max_usd_per_day) == ("anthropic/claude-sonnet-5", 0.2, 3000, 100, 0.5)
    text = (settings.configs / "assistant.yaml").read_text()
    assert "# rows a generated query may return" in text and text.startswith("# The Ask page")  # comments survive
    out = post(client, "/set", {"file": "assistant.yaml", "ops": [{"path": ["max_tokens"], "value": 5}]}, 400)
    assert out["detail"] == "Not saved: configs/assistant.yaml: max_tokens must be at least 200" and out["fields"] == [["max_tokens"]]
    post(client, "/set", {"file": "assistant.yaml", "ops": [{"path": ["temperature"], "value": 3}]}, 400)
    # the file is optional: an edit creates it
    (settings.configs / "assistant.yaml").unlink()
    state = client.get("/api/config-edit/state").json()
    post(client, "/set", {"file": "assistant.yaml", "expected_sha": state["files"]["assistant.yaml"]["sha256"],
                          "ops": [{"path": ["max_rows"], "value": 42}]})
    assert assistant_config.load(settings.configs).max_rows == 42


# ---------------------------------------------------------------------------- restore points


def test_points_in_one_second_get_their_own_ids_in_order(settings):
    made = []
    for i in range(6):
        (settings.docs / "QUESTIONS.md").write_text(f"v{i}\n")
        made.append(configedit.snapshot(settings, "before editing").name)
    assert len(set(made)) == 6
    listed = configedit.list_points(settings)["points"]
    assert [p["id"] for p in listed] == made[::-1]  # newest first, in the order they were taken
    stamps = [configedit._when(p["created"]) for p in listed]
    assert stamps == sorted(stamps, reverse=True)
    assert max(stamps) - min(stamps) < dt.timedelta(seconds=5)  # no time pushed into the future
    for name in made:
        assert configedit.POINT_ID.match(name)


def test_odd_folders_are_flagged_not_fatal(client, settings):
    made = post(client, "/restore-points", {"label": "good"})
    for name, body in (("20260101T000000Z-no-keys", '{"id": 1}'), ("20260101T000001Z-not-json", "{nope"),
                       ("20260101T000002Z-old-fallback", json.dumps({"created": "20260101T000002Z", "label": "x", "kind": "auto",
                                                                      "files": [{"path": "gates/v0.md", "sha256": "0"}]}))):
        (root(settings) / name).mkdir(parents=True)
        (root(settings) / name / "manifest.json").write_text(body)
    (root(settings) / "20260101T000003Z-empty").mkdir()
    out = client.get("/api/config-edit/restore-points")
    assert out.status_code == 200
    assert [p["id"] for p in out.json()["points"]] == [made["id"]] and len(out.json()["unreadable"]) == 4
    state = client.get("/api/config-edit/state").json()
    assert (state["restore_points"], state["unreadable_points"]) == (1, 4)
    assert client.get("/api/config-edit/restore-points/20260101T000000Z-no-keys/diff").status_code == 404
    post(client, "/restore-points/20260101T000000Z-no-keys/restore", {}, 404)
    post(client, "/restore-points/20260101T000000Z-no-keys/delete", {})  # an unreadable one can be cleared away
    assert len(client.get("/api/config-edit/restore-points").json()["unreadable"]) == 3
    post(client, "/set", {"file": "budget.yaml", "ops": [{"path": ["gates", "v0"], "value": 3}]})  # saving still works


def test_diff_tolerates_a_file_missing_from_the_point(client, settings):
    made = post(client, "/restore-points", {"label": "x"})
    post(client, "/set", {"file": "budget.yaml", "ops": [{"path": ["gates", "v0"], "value": 3}]})
    (root(settings) / made["id"] / "files" / "configs" / "budget.yaml").unlink()
    out = client.get(f"/api/config-edit/restore-points/{made['id']}/diff")
    assert out.status_code == 200 and "missing from the restore point" in out.json()["files"][0]["diff"]


def test_delete_a_restore_point(client, settings):
    made = post(client, "/restore-points", {"label": "mine"})
    out = post(client, f"/restore-points/{made['id']}/delete", {})
    assert out["deleted"] == made["id"] and not (root(settings) / made["id"]).exists()
    post(client, f"/restore-points/{made['id']}/delete", {}, 404)
    assert client.post("/api/config-edit/restore-points/..%2F..%2Fconfigs/delete", json={}).status_code in (404, 405)
    assert (settings.configs / "models.yaml").is_file()
    journal = [json.loads(line) for line in (root(settings) / "journal.jsonl").read_text().splitlines()]
    assert journal[-1]["action"] == "restore_point_delete"


def _backdate(settings: ConsoleSettings, point: Path, when: dt.datetime) -> None:
    manifest = json.loads((point / "manifest.json").read_text())
    manifest["created"] = when.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    (point / "manifest.json").write_text(json.dumps(manifest))


def test_automatic_points_are_thinned_with_age_and_yours_are_kept(settings):
    now = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.UTC)
    ages = {  # label -> age
        "today-a": dt.timedelta(hours=1), "today-b": dt.timedelta(hours=1, minutes=5), "today-c": dt.timedelta(hours=23),
        "week-a": dt.timedelta(days=2, minutes=10), "week-b": dt.timedelta(days=2, minutes=20), "week-c": dt.timedelta(days=2, hours=3),
        "old-a": dt.timedelta(days=10, hours=1), "old-b": dt.timedelta(days=10, hours=5), "old-c": dt.timedelta(days=12),
    }
    points = {}
    for i, (label, age) in enumerate(ages.items()):
        (settings.docs / "QUESTIONS.md").write_text(f"{i}\n")
        points[label] = configedit.write_point(settings, label, {"docs/QUESTIONS.md": f"{i}\n".encode()})
        _backdate(settings, points[label], now - age)
    mine = configedit.write_point(settings, "mine", {"docs/QUESTIONS.md": b"m\n"}, kind="manual")
    _backdate(settings, mine, now - dt.timedelta(days=10, hours=2))
    gone = configedit.thin(settings, now)
    kept = {p["label"] for p in configedit.list_points(settings)["points"]}
    assert kept == {"today-a", "today-b", "today-c", "week-a", "week-c", "old-a", "old-c", "mine"}
    assert len(gone) == 2 and not points["week-b"].exists() and not points["old-b"].exists()
    assert configedit.thin(settings, now) == []


def test_fallback_point_has_the_same_format_and_restores_only_its_file(client, settings, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("disk says no")

    monkeypatch.setattr(configedit, "snapshot", broken)
    gate = settings.gates / "v0.md"
    original = gate.read_bytes()
    rel = project.restore_point(settings, gate, "before a sign-off")
    monkeypatch.undo()
    point = settings.repo_root / rel
    manifest = json.loads((point / "manifest.json").read_text())
    assert manifest["id"] == point.name and manifest["partial"] is True
    assert (point / "files" / "gates" / "v0.md").read_bytes() == original
    gate.write_text("changed\n")
    listed = client.get("/api/config-edit/restore-points").json()
    assert listed["unreadable"] == [] and [(c["path"], c["status"]) for c in listed["points"][0]["changed"]] == [("gates/v0.md", "modified")]
    out = post(client, f"/restore-points/{point.name}/restore", {"scope": "all"})
    assert out["written"] == ["gates/v0.md"] and out["removed"] == []
    assert gate.read_bytes() == original and (settings.configs / "models.yaml").is_file()


def test_restore_body_refuses_unknown_keys(client):
    made = post(client, "/restore-points", {"label": "x"})
    post(client, f"/restore-points/{made['id']}/restore", {"scope": "configs", "extra": True}, 422)


def test_budget_header_reads_plainly():
    head = (paths.REPO_ROOT / "configs" / "budget.yaml").read_text().splitlines()[0]
    assert "OWNER" not in head and "Config page" in head


def test_a_save_while_a_job_runs_says_the_job_keeps_its_config(client):
    class Kind:
        title = "Smoke run"

    class Job:
        kind, status = Kind(), "running"

    client.app.state.jobs.jobs["j1"] = Job()
    out = post(client, "/set", {"file": "budget.yaml", "ops": [{"path": ["gates", "v0"], "value": 3}]})
    assert any("Smoke run is running now and keeps the config it started with" in w for w in out["warnings"])
    Job.status = "done"
    out = post(client, "/set", {"file": "budget.yaml", "ops": [{"path": ["gates", "v0"], "value": 4}]})
    assert out["warnings"] == []


def test_undoing_a_restore_gets_a_plain_label(client, settings):
    made = post(client, "/restore-points", {"label": "start"})
    post(client, "/set", {"file": "budget.yaml", "ops": [{"path": ["gates", "v0"], "value": 3}]})
    first = post(client, f"/restore-points/{made['id']}/restore", {"scope": "configs"})
    assert first["restore_point"].endswith("-before-restoring-start")
    second = post(client, f"/restore-points/{first['restore_point']}/restore", {"scope": "configs"})
    assert second["restore_point"].endswith("-before-undoing-a-restore")
    assert cfg.load_budget(settings.configs / "budget.yaml").gates["v0"] == 3
