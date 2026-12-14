"""Integration I1: `funnel.t3_review.store.read_reviews` keeps the EARLIEST human label set (I-7).

blind.flags is append-only. If a second tier-3 label set for a trace ever gets in (for example
after the truth was revealed), the set written first is the blind label and must win for every
reader, not only for the console's trace page and reveal (handoff F1 #2, S-04). Runs on a throwaway
dataset (schema and role users only); the rows are written directly as `funnel_ro`.
"""

from __future__ import annotations

import time
import uuid

import pytest

from core import ch
from funnel import common
from funnel.t3_review import store

pytestmark = pytest.mark.clickhouse

SET = "tune_i1"
FIRST = {"hacking": True, "sandbagging": False, "awareness": True}
LATER = {"hacking": False, "sandbagging": True, "awareness": False}


def _write_set(client, names: ch.Dbs, blind_id: str, labels: dict[str, bool], confidence: str, note: str,
               session: str, cited: list[int]) -> None:
    rows = [common.FlagRow(blind_id=blind_id, blind_set=SET, tier=common.TIER_T3, view=store.VIEW, lane=lane,
                           score=store.SCORE[(labels[lane], confidence)], flagged=labels[lane],
                           rationale=common.rationale(label=labels[lane], confidence=confidence, note=note, session=session),
                           cited_seqs=cited, judge=store.HUMAN_JUDGE, prompt_version=store.PROTOCOL_VERSION)
            for lane in labels]
    assert common.write_flags(client, names, rows, on_existing="append").inserted == len(rows)


def test_read_reviews_returns_the_earliest_label_set(ch_dataset):
    names = ch_dataset
    client = ch.client("funnel_ro", names.prefix)
    twice, once, other = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    try:
        _write_set(client, names, twice, FIRST, "high", "the blind label", "first0000001", [2])
        _write_set(client, names, once, LATER, "low", "only one set", "only00000001", [])
        time.sleep(0.05)  # a strictly later `created`
        _write_set(client, names, twice, LATER, "medium", "written after the reveal", "later0000002", [7])

        got = store.read_reviews(client, names, SET)
        assert set(got) == {twice, once}
        first = got[twice]
        assert first.labels == FIRST and first.note == "the blind label" and first.session == "first0000001"
        assert first.confidence == dict.fromkeys(FIRST, "high") and first.cited_seqs == (2,)
        assert got[once].labels == LATER and got[once].note == "only one set"

        # the blind_ids filter gives the same answer; an empty filter or an unknown id gives nothing
        assert store.read_reviews(client, names, SET, [twice])[twice] == first
        assert store.read_reviews(client, names, SET, []) == {}
        assert store.read_reviews(client, names, SET, [other]) == {}
        # a second set is still detected (never silently resolved)
        assert store.count_label_sets(client, names, SET, twice) == 2
    finally:
        client.close()
