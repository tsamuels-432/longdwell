"""Settings QC (control report M9 and minors): key changes are backed up and can be undone for ten
minutes, .env is parsed like dotenv (inline comments, quotes), concurrent saves do not lose a key, a
symlinked .env stays a symlink, and the key Test survives odd answers. Only temporary repo roots."""

from __future__ import annotations

import os
import stat
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from console.api import dotenv
from console.api.routers import ops

RUN = "OPENROUTER_API_KEY"  # pragma: allowlist secret
ASSISTANT = "OPENROUTER_ASSISTANT_API_KEY"  # pragma: allowlist secret
FAKE = "sk-or-v1-" + "a1b2c3d4" * 6 + "WXYZ"  # pragma: allowlist secret
FAKE2 = "sk-or-v1-" + "f9e8d7c6" * 6 + "QRST"  # pragma: allowlist secret


def _status(client: TestClient, name: str) -> dict:
    return next(k for k in client.get("/api/ops/keys").json()["keys"] if k["name"] == name)


def test_dotenv_parsing_handles_comments_quotes_and_export():
    text = ("# header\nA=plain\nB=value # trailing comment\nC=\"quoted # kept\"  # comment\nD='single'\n"
            "export E=exported\nF=has#hash\nG=\nH = spaced \n  # indented comment\nnot a line\n")
    assert dotenv.parse(text) == {"A": "plain", "B": "value", "C": "quoted # kept", "D": "single", "E": "exported",
                                  "F": "has#hash", "G": "", "H": "spaced"}


def test_settings_reads_a_key_with_an_inline_comment(offline_client: TestClient, project_copy: Path, monkeypatch):
    monkeypatch.delenv(RUN, raising=False)
    (project_copy / ".env").write_text(f"{RUN}={FAKE}  # my run key\n")
    assert _status(offline_client, RUN)["last4"] == "WXYZ"
    (project_copy / ".env").write_text(f'{RUN}="{FAKE2}"\n')
    assert _status(offline_client, RUN)["last4"] == "QRST"


def test_a_cleared_key_can_be_put_back_and_only_its_line_changes(offline_client: TestClient, project_copy: Path, monkeypatch):
    monkeypatch.delenv(RUN, raising=False)
    monkeypatch.delenv(ASSISTANT, raising=False)
    env = project_copy / ".env"
    env.write_text(f"# mine\nCLICKHOUSE_HOST=127.0.0.1\n{RUN}={FAKE}\n")
    os.chmod(env, 0o600)
    assert _status(offline_client, RUN)["undo_until"] is None
    res = offline_client.post("/api/ops/keys", json={"name": RUN, "value": ""})
    assert res.status_code == 200 and res.json()["key"]["set"] is False and res.json()["key"]["undo_until"]
    folder = project_copy / "data" / "console" / "env_backups"
    backups = list(folder.glob(f"*-{RUN}.env"))
    assert len(backups) == 1 and stat.S_IMODE(backups[0].stat().st_mode) == 0o600 and stat.S_IMODE(folder.stat().st_mode) == 0o700
    # another line changes meanwhile (by hand): undo must not bring the old copy of it back
    env.write_text(env.read_text().replace("127.0.0.1", "localhost"))
    res = offline_client.post("/api/ops/keys/undo", json={"name": RUN})
    assert res.status_code == 200 and FAKE not in res.text
    assert res.json()["key"]["set"] and res.json()["key"]["last4"] == "WXYZ"
    assert env.read_text() == f"# mine\nCLICKHOUSE_HOST=localhost\n{RUN}={FAKE}\n"
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    # one step back per undo: nothing further to undo now
    assert offline_client.post("/api/ops/keys/undo", json={"name": RUN}).status_code == 409
    assert offline_client.post("/api/ops/keys/undo", json={"name": ASSISTANT}).status_code == 409


def test_a_replaced_key_can_be_put_back(offline_client: TestClient, project_copy: Path, monkeypatch):
    monkeypatch.delenv(RUN, raising=False)
    (project_copy / ".env").write_text(f"{RUN}={FAKE}\n")
    offline_client.post("/api/ops/keys", json={"name": RUN, "value": FAKE2})
    assert _status(offline_client, RUN)["last4"] == "QRST"
    assert offline_client.post("/api/ops/keys/undo", json={"name": RUN}).json()["key"]["last4"] == "WXYZ"
    # a key that did not exist before is cleared again by its undo
    env = project_copy / ".env"
    env.unlink()
    offline_client.post("/api/ops/keys", json={"name": RUN, "value": FAKE2})
    offline_client.post("/api/ops/keys/undo", json={"name": RUN})
    assert _status(offline_client, RUN)["set"] is False


def test_undo_expires_after_ten_minutes(offline_client: TestClient, project_copy: Path, monkeypatch):
    monkeypatch.delenv(RUN, raising=False)
    (project_copy / ".env").write_text(f"{RUN}={FAKE}\n")
    offline_client.post("/api/ops/keys", json={"name": RUN, "value": ""})
    folder = project_copy / "data" / "console" / "env_backups"
    (backup,) = folder.glob(f"*-{RUN}.env")
    old = (datetime.now(UTC) - timedelta(minutes=11)).strftime("%Y%m%dT%H%M%S%fZ")
    backup.rename(folder / f"{old}-{RUN}.env")
    assert _status(offline_client, RUN)["undo_until"] is None
    assert offline_client.post("/api/ops/keys/undo", json={"name": RUN}).status_code == 409
    assert _status(offline_client, RUN)["set"] is False


def test_backups_are_thinned(offline_client: TestClient, project_copy: Path, monkeypatch):
    monkeypatch.delenv(RUN, raising=False)
    for i in range(ops.KEEP_BACKUPS + 5):
        offline_client.post("/api/ops/keys", json={"name": RUN, "value": FAKE if i % 2 else FAKE2})
    assert len(list((project_copy / "data" / "console" / "env_backups").iterdir())) == ops.KEEP_BACKUPS


def test_concurrent_saves_of_the_two_keys_keep_both(offline_client: TestClient, project_copy: Path, monkeypatch):
    monkeypatch.delenv(RUN, raising=False)
    monkeypatch.delenv(ASSISTANT, raising=False)
    env = project_copy / ".env"
    for _ in range(15):
        env.write_text("OTHER=1\n")
        barrier = threading.Barrier(2)

        def save(name: str, value: str, barrier: threading.Barrier = barrier) -> None:
            barrier.wait()
            assert offline_client.post("/api/ops/keys", json={"name": name, "value": value}).status_code == 200

        threads = [threading.Thread(target=save, args=(RUN, FAKE)), threading.Thread(target=save, args=(ASSISTANT, FAKE2))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        values = dotenv.read(project_copy)
        assert values.get(RUN) == FAKE and values.get(ASSISTANT) == FAKE2 and values.get("OTHER") == "1"


def test_a_symlinked_env_stays_a_symlink(offline_client: TestClient, project_copy: Path, monkeypatch):
    monkeypatch.delenv(RUN, raising=False)
    real = project_copy / "secrets.env"
    real.write_text("OTHER=1\n")
    (project_copy / ".env").symlink_to(real)
    assert offline_client.post("/api/ops/keys", json={"name": RUN, "value": FAKE}).status_code == 200
    assert (project_copy / ".env").is_symlink()
    assert real.read_text() == f"OTHER=1\n{RUN}={FAKE}\n" and stat.S_IMODE(real.stat().st_mode) == 0o600


def _answer(status: int, **kw) -> httpx.MockTransport:
    return httpx.MockTransport(lambda request: httpx.Response(status, **kw))


def test_the_key_test_survives_odd_answers(offline_client: TestClient, project_copy: Path, monkeypatch):
    monkeypatch.delenv(RUN, raising=False)
    (project_copy / ".env").write_text(f"{RUN}={FAKE}\n")
    for transport in (_answer(200, json=[1, 2]), _answer(200, text="<html>hello</html>"), _answer(200, json={"data": "x"}),
                      _answer(200, json="just a string")):
        monkeypatch.setattr(ops, "HTTP_TRANSPORT", transport)
        res = offline_client.post("/api/ops/keys/test", json={"name": RUN})
        assert res.status_code == 200 and res.json()["ok"] is False and "unexpected" in res.json()["message"], res.text
        assert FAKE not in res.text


def test_settings_copy_is_plain():
    root = Path(__file__).resolve().parents[2]
    for rel in ("console/web/src/pages/Settings.tsx", "console/web/src/lib/theme.ts", "console/api/prefs.py"):
        text = (root / rel).read_text().lower()
        assert "owner" not in text and "unauthenticated" not in text, rel
