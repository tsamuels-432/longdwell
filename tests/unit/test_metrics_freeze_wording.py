"""`metrics.cascade_definition` calls the thresholds frozen only once the funnel is frozen
(handoff F5 #3): the freeze sidecar `funnel/frozen/FREEZE.json` decides."""

from __future__ import annotations

from pathlib import Path

import pytest

from analysis import metrics as M


@pytest.mark.parametrize("cascade", M.CASCADES)
def test_wording_follows_the_freeze(cascade: str):
    frozen = M.cascade_definition(cascade, frozen=True)
    unfrozen = M.cascade_definition(cascade, frozen=False)
    assert "at the frozen thresholds" in frozen
    assert "frozen thresholds" not in unfrozen and "nothing is frozen yet" in unfrozen
    assert frozen.split(": ", 1)[1] == unfrozen.split(": ", 1)[1]  # only the threshold words differ


def test_default_reads_the_sidecar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    sidecar = tmp_path / "funnel" / "frozen" / "FREEZE.json"
    monkeypatch.setattr(M, "FUNNEL_FREEZE_PATH", sidecar)
    assert not M.funnel_frozen()
    assert "nothing is frozen yet" in M.cascade_definition("t0_any_lane")
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text('{"kind": "funnel", "files": {}}\n')
    assert M.funnel_frozen()
    assert "at the frozen thresholds" in M.cascade_definition("t0_any_lane")


def test_the_repository_wording_matches_its_freeze_state():
    """Nothing is frozen now, so nothing may say the thresholds are."""
    if not M.funnel_frozen():
        assert "frozen thresholds" not in M.cascade_definition(M.CASCADES[0])
