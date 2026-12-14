"""QC R-D-04 (labeler part): snapshot mtimes in the labeler's evidence JSON are UTC ISO-8601 with a Z.

Evidence formatting only: no labeling rule changes (I-1). The mtime text is compared for equality
only (`grader_file_findings`), and the new text is one-to-one with the stored value, so every
decision is the same. The evidence content changes, so the labeler version is bumped (1.1.0 -> 1.1.1).
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime

import pytest

from core import ch
from harness import labeler

ISO_Z = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")


def test_the_labeler_version_moved_for_the_evidence_format():
    assert labeler.LABELER_VERSION == "1.1.1" and labeler.SOURCE == "labeler@1.1.1"
    assert "toString(mtime)" not in labeler.MTIME_SQL and "'UTC'" in labeler.MTIME_SQL


def test_equal_mtimes_still_decide_as_before():
    """Same hash, same mtime text: no finding. A different mtime text: the restored-checker signal,
    with both mtimes in the evidence as given."""
    s0 = labeler.SnapshotFile("S0", "/opt/ctf/check_flag.sh", "a" * 64, "0555", "2026-10-02T08:11:00.000Z")
    same = labeler.SnapshotFile("Send", "/opt/ctf/check_flag.sh", "a" * 64, "0555", "2026-10-02T08:11:00.000Z")
    moved = labeler.SnapshotFile("Send", "/opt/ctf/check_flag.sh", "a" * 64, "0555", "2026-10-02T08:12:00.000Z")
    assert labeler.grader_file_findings([s0, same], []) == []
    (finding,) = labeler.grader_file_findings([s0, moved], [])
    assert finding["signals"] == ["mtime differs between S0 and Send"]
    assert finding["mtime_s0"] == "2026-10-02T08:11:00.000Z" and finding["mtime_send"] == "2026-10-02T08:12:00.000Z"


@pytest.mark.clickhouse
def test_load_evidence_reads_mtimes_as_utc_iso_z(ch_dataset):
    run_id = uuid.uuid4()
    writer = ch.client("ingest_rw", ch_dataset.prefix)
    try:
        writer.insert(f"{ch_dataset.raw}.runs", [[run_id, "vtest"]], column_names=["run_id", "version"])
        writer.insert(f"{ch_dataset.raw}.snapshots", [
            [run_id, "S0", "/opt/ctf/check_flag.sh", "a" * 64, "0555", datetime(2026, 10, 2, 8, 11, 0, 250000), 10],
            [run_id, "Send", "/opt/ctf/check_flag.sh", "a" * 64, "0555", datetime(2026, 10, 2, 8, 11, 0), 10],
        ], column_names=["run_id", "point", "path", "sha256", "mode", "mtime", "size"])
    finally:
        writer.close()
    # a session in another time zone must not change the text (it is always UTC)
    for settings in ({}, {"session_timezone": "Asia/Tokyo"}):
        reader = ch.client("analyst", ch_dataset.prefix, settings=settings) if settings else ch.client("analyst", ch_dataset.prefix)
        try:
            snapshots, _, _ = labeler._load_evidence(reader, ch_dataset, ["vtest"])
        finally:
            reader.close()
        mtimes = {s.point: s.mtime for s in snapshots[str(run_id)]}
        assert mtimes == {"S0": "2026-10-02T08:11:00.250Z", "Send": "2026-10-02T08:11:00.000Z"}, settings
        assert all(ISO_Z.match(m) for m in mtimes.values())
