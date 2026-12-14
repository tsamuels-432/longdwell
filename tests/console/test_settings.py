"""Settings: API keys in .env (never returned), the OpenRouter key test, and preferences."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from console.api import jobs, prefs
from console.api.routers import ops
from console.api.settings import ConsoleSettings

RUN = "OPENROUTER_API_KEY"  # pragma: allowlist secret
ASSISTANT = "OPENROUTER_ASSISTANT_API_KEY"  # pragma: allowlist secret
FAKE = "sk-or-v1-" + "a1b2c3d4" * 6 + "WXYZ"  # pragma: allowlist secret
FAKE2 = "sk-or-v1-" + "f9e8d7c6" * 6 + "QRST"  # pragma: allowlist secret


def test_write_env_value_keeps_every_other_line_and_is_private(tmp_path: Path):
    env = tmp_path / ".env"
    env.write_text("# local settings\nCLICKHOUSE_HOST=127.0.0.1\nexport OPENROUTER_API_KEY=old-value\n\nOTHER=1")
    os.chmod(env, 0o644)
    ops.write_env_value(env, RUN, "new-value")
    assert env.read_text() == "# local settings\nCLICKHOUSE_HOST=127.0.0.1\nOPENROUTER_API_KEY=new-value\n\nOTHER=1"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    ops.write_env_value(env, ASSISTANT, "second")  # appended, with the missing final newline added first
    assert env.read_text().endswith("OTHER=1\nOPENROUTER_ASSISTANT_API_KEY=second\n")
    assert not [p for p in tmp_path.iterdir() if p.name != ".env"]  # no temp file left behind
    fresh = tmp_path / "sub" / ".env"
    fresh.parent.mkdir()
    ops.write_env_value(fresh, RUN, "x")
    assert fresh.read_text() == "OPENROUTER_API_KEY=x\n" and stat.S_IMODE(fresh.stat().st_mode) == 0o600


def test_a_key_is_saved_but_never_comes_back(offline_client: TestClient, project_copy: Path, monkeypatch):
    monkeypatch.delenv(RUN, raising=False)
    monkeypatch.delenv(ASSISTANT, raising=False)
    (project_copy / ".env").write_text("CLICKHOUSE_HOST=127.0.0.1\n")
    status = {k["name"]: k for k in offline_client.get("/api/ops/keys").json()["keys"]}
    assert set(status) == {RUN, ASSISTANT} and not status[RUN]["set"] and status[RUN]["last4"] == ""
    res = offline_client.post("/api/ops/keys", json={"name": RUN, "value": f"  {FAKE}\n"})
    assert res.status_code == 200 and FAKE not in res.text
    key = res.json()["key"]
    assert key["set"] and key["last4"] == "WXYZ" and key["source"] == ".env"
    assert f"{RUN}={FAKE}\n" in (project_copy / ".env").read_text() and "CLICKHOUSE_HOST=127.0.0.1\n" in (project_copy / ".env").read_text()
    assert stat.S_IMODE((project_copy / ".env").stat().st_mode) == 0o600
    listing = offline_client.get("/api/ops/keys")
    assert FAKE not in listing.text and FAKE[:12] not in listing.text
    # replace, then clear
    assert offline_client.post("/api/ops/keys", json={"name": RUN, "value": FAKE2}).json()["key"]["last4"] == "QRST"
    assert FAKE not in (project_copy / ".env").read_text()
    assert offline_client.post("/api/ops/keys", json={"name": RUN, "value": ""}).json()["key"]["set"] is False
    assert f"{RUN}=\n" in (project_copy / ".env").read_text()


def test_a_refused_key_is_not_echoed(offline_client: TestClient, project_copy: Path):
    for bad in ("short", f"{FAKE} with spaces", f'"{FAKE}"', f"{FAKE}\nOTHER=1", "x" * 500):
        res = offline_client.post("/api/ops/keys", json={"name": RUN, "value": bad})
        assert res.status_code == 422 and bad.strip() not in res.text and FAKE not in res.text, bad
    for body in ({"name": "CLICKHOUSE_ADMIN_PASSWORD", "value": FAKE}, {"name": RUN, "value": FAKE, "extra": FAKE2},
                 {"name": RUN, "value": 12345}):
        res = offline_client.post("/api/ops/keys", json=body)
        assert res.status_code == 422 and FAKE not in res.text and FAKE2 not in res.text
    assert not (project_copy / ".env").exists()


def test_a_saved_key_is_masked_in_job_output_at_once(offline_client: TestClient, project_copy: Path, monkeypatch):
    from core import paths

    monkeypatch.delenv(ASSISTANT, raising=False)
    monkeypatch.setattr(paths, "REPO_ROOT", project_copy)  # where jobs.secret_values looks for .env
    jobs.secret_values(refresh=True)
    assert jobs.mask_secrets(f"Authorization: Bearer {FAKE2}") == f"Authorization: Bearer {FAKE2}"
    assert offline_client.post("/api/ops/keys", json={"name": ASSISTANT, "value": FAKE2}).status_code == 200
    assert jobs.mask_secrets(f"Authorization: Bearer {FAKE2}") == "Authorization: Bearer ***"
    monkeypatch.undo()
    jobs.secret_values(refresh=True)


def test_only_paid_kinds_receive_the_run_key(project_copy: Path, monkeypatch):
    monkeypatch.delenv(RUN, raising=False)
    (project_copy / ".env").write_text(f"{RUN}={FAKE}\n{ASSISTANT}={FAKE2}\n")
    for kind in (*jobs.KINDS, *jobs.OPS_KINDS):
        env = jobs.job_env(kind, {}, project_copy)
        assert (env.get(RUN) == FAKE) == kind.paid, kind.id
        assert env.get(ASSISTANT, "") == "" and FAKE2 not in " ".join(env.values()), kind.id  # no job needs the assistant's key
    assert {k.id for k in jobs.OPS_KINDS if k.paid} == {"launch", "probe", "quirks"}
    monkeypatch.setenv(RUN, "exported-" + FAKE)  # .env wins over an exported value: the key Settings shows is the one used
    assert jobs.job_env(jobs.KIND_BY_ID["launch"], {}, project_copy)[RUN] == FAKE
    (project_copy / ".env").write_text(f"{ASSISTANT}={FAKE2}\n")  # nothing in the file: the exported value is used
    assert jobs.job_env(jobs.KIND_BY_ID["launch"], {}, project_copy)[RUN] == "exported-" + FAKE


def _transport(seen: list[httpx.Request], status: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json={"data": {"label": "sk-or-v1-a1b...XYZ", "usage": 1.25, "limit": 20, "limit_remaining": 18.75,
                                                     "is_free_tier": False}} if status == 200 else {"error": {"message": "no"}})
    return httpx.MockTransport(handler)


def test_the_key_test_reports_usage_and_falls_back_to_the_run_key(offline_client: TestClient, project_copy: Path, monkeypatch):
    monkeypatch.delenv(RUN, raising=False)
    monkeypatch.delenv(ASSISTANT, raising=False)
    seen: list[httpx.Request] = []
    monkeypatch.setattr(ops, "HTTP_TRANSPORT", _transport(seen))
    assert offline_client.post("/api/ops/keys/test", json={"name": RUN}).json() == {"ok": False, "name": RUN, "message": "No key is set."}
    assert not seen  # nothing is sent without a key
    (project_copy / ".env").write_text(f"{RUN}={FAKE}\n")
    res = offline_client.post("/api/ops/keys/test", json={"name": RUN})
    out = res.json()
    assert out["ok"] and (out["usage_usd"], out["limit_usd"], out["limit_remaining_usd"]) == (1.25, 20, 18.75) and not out["fell_back"]
    assert str(seen[-1].url) == "https://openrouter.ai/api/v1/key" and seen[-1].method == "GET"
    assert seen[-1].headers["authorization"] == f"Bearer {FAKE}"
    assert FAKE not in res.text and "sk-or" not in res.text  # not the key, and not OpenRouter's label for it either
    fallback = offline_client.post("/api/ops/keys/test", json={"name": ASSISTANT}).json()
    assert fallback["ok"] and fallback["fell_back"] and fallback["used"] == RUN
    monkeypatch.setattr(ops, "HTTP_TRANSPORT", _transport(seen, status=401))
    refused = offline_client.post("/api/ops/keys/test", json={"name": RUN})
    assert refused.json()["ok"] is False and "does not accept" in refused.json()["message"] and FAKE not in refused.text


def test_preferences_round_trip_and_name_the_actor(offline_client: TestClient, project_copy: Path):
    settings = ConsoleSettings(repo_root=project_copy, datasets={"live": "toffline_", "demo": "toffline_"})
    assert offline_client.get("/api/ops/prefs").json() == {"display_name": "operator", "default_dataset": "live", "auto_after_run": True,
                                                         "datasets": ["demo", "live"]}
    assert prefs.actor(settings) == "operator (console)"
    out = offline_client.post("/api/ops/prefs", json={"display_name": "  Alex Example ", "default_dataset": "demo"}).json()
    assert (out["display_name"], out["default_dataset"]) == ("Alex Example", "demo")
    assert json.loads((project_copy / "data" / "console" / "prefs.json").read_text())["display_name"] == "Alex Example"
    assert prefs.actor(settings) == "Alex Example (console)"
    for bad in ({"display_name": ""}, {"display_name": "a\nb"}, {"display_name": "x" * 61}, {"default_dataset": "prod"}, {"theme": "ink"}):
        assert offline_client.post("/api/ops/prefs", json=bad).status_code == 422, bad
    assert offline_client.get("/api/ops/prefs").json()["display_name"] == "Alex Example"
    (project_copy / "data" / "console" / "prefs.json").write_text("not json")
    assert offline_client.get("/api/ops/prefs").json()["display_name"] == "operator"


def test_the_pages_speak_plainly():
    pages = Path(__file__).resolve().parents[2] / "console" / "web" / "src" / "pages"
    for name in ("Control.tsx", "Settings.tsx", "Jobs.tsx"):
        text = (pages / name).read_text().lower()
        assert "owner" not in text and "unauthenticated" not in text, name
    settings = (pages / "Settings.tsx").read_text()
    assert 'type="password"' in settings and "resetTourSeen()" in settings and 'TOUR_KEY = "tour:seen"' in settings
