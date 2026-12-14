"""Markdown round trips: an edit changes exactly the lines it names and nothing else (I-16).

The only edit is a gate item tick. Owner-only lines (sign-off, rung approval, answer) are display
only: their templates, filled by hand, must parse exactly as the owner's own edit would."""

from __future__ import annotations

from pathlib import Path

import pytest

from console.api import mddocs
from scripts import budget_check
from tests.console.conftest import FIXTURE_GATES

FIXTURE_GATE_IDS = sorted(p.stem for p in FIXTURE_GATES.glob("*.md"))  # frozen, unsigned copies the edit tests write to


def _diff_lines(before: bytes, after: bytes) -> list[int]:
    a, b = before.splitlines(keepends=True), after.splitlines(keepends=True)
    assert len(a) == len(b), "an edit must never add or remove a line"
    return [i + 1 for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y]


def _sha(path: Path) -> str:
    return mddocs.sha256(path.read_bytes())


def tick(path: Path, index: int, **kw) -> mddocs.Edit:
    """edit_gate_item with the sha of the file as it is now (every edit must name it)."""
    return mddocs.edit_gate_item(path, index, expected_sha=_sha(path), **kw)


@pytest.fixture()
def gates(tmp_path: Path) -> Path:
    target = tmp_path / "gates"
    target.mkdir()
    for path in FIXTURE_GATES.glob("*.md"):
        (target / path.name).write_bytes(path.read_bytes())
    return target


@pytest.mark.parametrize("gate_id", FIXTURE_GATE_IDS)
def test_every_gate_parses(gate_id: str):
    gate = mddocs.parse_gate(gate_id, (FIXTURE_GATES / f"{gate_id}.md").read_bytes())
    assert gate["title"]
    assert gate["items"], "every gate has checklist items"
    assert {it["kind"] for it in gate["items"]} == {"acceptance", "checklist"}
    assert gate["signoff"] is not None and gate["signoff"]["label"].startswith("Approved")
    assert gate["progress"]["total"] == len(gate["items"])
    assert [it["index"] for it in gate["items"]] == list(range(len(gate["items"])))


@pytest.mark.parametrize("gate_id", FIXTURE_GATE_IDS)
def test_tick_changes_only_its_line(gates: Path, gate_id: str):
    path = gates / f"{gate_id}.md"
    before = path.read_bytes()
    gate = mddocs.parse_gate(gate_id, before)
    for item in gate["items"]:
        if item["owner_only"]:  # read-only from the console (QC R-S-05; tested in test_followup_fa_safeguards.py)
            with pytest.raises(mddocs.EditError) as exc:
                tick(path, item["index"], ticked=True, evidence="docs/evidence/x.txt: 3 passed (sha 1a2b)")
            assert exc.value.status == 409
            continue
        edit = tick(path, item["index"], ticked=True, evidence="docs/evidence/x.txt: 3 passed (sha 1a2b)")
        assert _diff_lines(before, edit.after) == [item["line"]]
        assert edit.changed_lines == [item["line"]]
        reparsed = mddocs.parse_gate(gate_id, edit.after)
        got = reparsed["items"][item["index"]]
        assert got["ticked"] and got["evidence"] == "docs/evidence/x.txt: 3 passed (sha 1a2b)" and got["text"] == item["text"]
        others = [(i["ticked"], i["text"], i["evidence"]) for i in reparsed["items"] if i["index"] != item["index"]]
        assert others == [(i["ticked"], i["text"], i["evidence"]) for i in gate["items"] if i["index"] != item["index"]]


def _first_item(gates: Path, **want) -> tuple[Path, int]:
    """The first gate item in the copied gates matching `want`, so the test does not depend on which
    items the live gate files happen to have ticked (they change as the project moves)."""
    for path in sorted(gates.glob("*.md")):
        gate = mddocs.parse_gate(path.stem, path.read_bytes())
        if gate["signoff"] and gate["signoff"]["signed"]:
            continue
        for item in gate["items"]:
            if all(item[k] == v for k, v in want.items()):
                return path, item["index"]
    pytest.skip(f"no unsigned gate item with {want}")


def test_tick_then_untick_restores_the_file_byte_for_byte(gates: Path):
    path, index = _first_item(gates, ticked=False, has_evidence_slot=True, evidence="", owner_only=False)
    original = path.read_bytes()
    edit = tick(path, index, ticked=True, evidence="pytest: 12 passed, 2026-11-10")
    mddocs.atomic_write(path, edit.after)
    assert path.read_bytes() != original
    back = tick(path, index, ticked=False, evidence="")
    mddocs.atomic_write(path, back.after)
    assert path.read_bytes() == original


def test_untick_keeps_evidence_unless_replaced(gates: Path):
    path = gates / "v0.md"
    mddocs.atomic_write(path, tick(path, 1, ticked=True, evidence="run 42: 12 passed").after)
    edit = tick(path, 1, ticked=False, evidence=None)
    item = mddocs.parse_gate("v0", edit.after)["items"][1]
    assert not item["ticked"] and item["evidence"] == "run 42: 12 passed"


def test_tick_requires_evidence(gates: Path):
    with pytest.raises(mddocs.EditError, match="evidence is required"):
        tick(gates / "s0.md", 0, ticked=True, evidence="   ")
    path, index = _first_item(gates, ticked=False, has_evidence_slot=False, evidence="", owner_only=False)  # no slot, nothing written
    with pytest.raises(mddocs.EditError, match="evidence is required"):
        tick(path, index, ticked=True, evidence=None)


def test_checklist_item_without_slot_gets_an_evidence_suffix(gates: Path):
    path, index = _first_item(gates, has_evidence_slot=False, owner_only=False)
    before = path.read_bytes()
    gate = mddocs.parse_gate(path.stem, before)
    item = gate["items"][index]
    edit = tick(path, item["index"], ticked=True, evidence="https://example.org/adr-001")
    assert _diff_lines(before, edit.after) == [item["line"]]
    line = edit.after.splitlines()[item["line"] - 1].decode()
    assert line.startswith("- [x] ") and line.endswith("   evidence: https://example.org/adr-001")


@pytest.mark.parametrize("evidence", ["two\nlines", "tab\there", "bell\x07"])
def test_evidence_must_be_one_plain_line(gates: Path, evidence: str):
    with pytest.raises(mddocs.EditError, match="single line"):
        tick(gates / "s0.md", 0, ticked=True, evidence=evidence)


def test_crlf_and_missing_final_newline_are_preserved(tmp_path: Path):
    path = tmp_path / "x.md"
    data = (b"# Gate: x\r\n\r\n## Acceptance tests\r\n- [ ] first   evidence: ____\r\n- [ ] second   evidence: ____\r\n"
            b"\r\n## Owner sign-off\r\n\"Approved to go\": ______   Name: ______   Date: ______\r\nNotes:")
    path.write_bytes(data)
    edit = tick(path, 1, ticked=True, evidence="e2e: 5 passed")
    assert _diff_lines(data, edit.after) == [5]
    assert edit.after.count(b"\r\n") == data.count(b"\r\n") and not edit.after.endswith(b"\n")
    assert b"- [x] second   evidence: e2e: 5 passed\r\n" in edit.after


def test_stale_sha_is_refused(gates: Path):
    with pytest.raises(mddocs.EditError) as exc:
        mddocs.edit_gate_item(gates / "s0.md", 0, ticked=True, evidence="e2e log", expected_sha="0" * 64)
    assert exc.value.status == 409


def test_every_edit_must_name_the_sha_it_was_computed_from(gates: Path):
    for missing in (None, "", "abc", "0" * 63):
        with pytest.raises(mddocs.EditError) as exc:
            mddocs.edit_gate_item(gates / "s0.md", 0, ticked=True, evidence="e2e log", expected_sha=missing)  # type: ignore[arg-type]
        assert exc.value.status == 428


@pytest.mark.parametrize("evidence", ["TBD", "TODO", "N/A", "n/a", "-", "____", "...", "x", "X", "tbd.", "(todo)", "pending",
                                      "TBD TODO", "yes", "ok", "done", "see above", "…", "WIP", "placeholder"])
def test_placeholder_evidence_never_ticks_and_is_never_written(gates: Path, evidence: str):
    path = gates / "v0.md"
    with pytest.raises(mddocs.EditError):
        tick(path, 0, ticked=True, evidence=evidence)
    with pytest.raises(mddocs.EditError):
        tick(path, 0, ticked=False, evidence=evidence)
    assert mddocs.is_placeholder(evidence)


@pytest.mark.parametrize("evidence", ["pytest output", "docs/evidence/v0.md", "commit abc1234", "make test: 84 passed",
                                      "sql/queries/one_run.sql output, 2026-11-10", "ADR-001"])
def test_real_evidence_is_not_a_placeholder(evidence: str):
    assert not mddocs.is_placeholder(evidence) and mddocs.has_content(evidence)


def test_ticked_must_be_a_real_boolean(gates: Path):
    for value in ("yes", 1, "true", None):
        with pytest.raises(mddocs.EditError):
            tick(gates / "v0.md", 0, ticked=value, evidence="pytest output")  # type: ignore[arg-type]


def test_replacing_evidence_keeps_the_previous_text_in_the_summary(gates: Path):
    path = gates / "v0.md"
    mddocs.atomic_write(path, tick(path, 1, ticked=True, evidence="run 42: 12 passed").after)
    edit = tick(path, 1, ticked=True, evidence="run 43: 13 passed, the rerun")
    assert edit.summary["previous_evidence"] == "run 42: 12 passed" and edit.summary["evidence"] == "run 43: 13 passed, the rerun"
    assert edit.summary["evidence_replaced"] and edit.summary["was_ticked"]


def test_a_signed_gate_is_closed_to_ticks(gates: Path):
    path = gates / "s0.md"
    for item in mddocs.parse_gate("s0", path.read_bytes())["items"]:
        if not item["owner_only"]:  # the owner ticks those by hand
            mddocs.atomic_write(path, tick(path, item["index"], ticked=True, evidence="e2e: 5 passed").after)
    gate = mddocs.parse_gate("s0", path.read_bytes())
    filled = (gate["signoff"]["template"].replace("{approved}", "yes, start v0").replace("{name}", "A. Owner")
              .replace("{date}", "2026-11-10"))
    lines = path.read_text().splitlines(keepends=True)
    lines[gate["signoff"]["line"] - 1] = filled + "\n"
    path.write_text("".join(lines))  # the owner's own hand edit
    assert mddocs.parse_gate("s0", path.read_bytes())["progress"]["signed"]
    with pytest.raises(mddocs.EditError, match="signed") as exc:
        tick(path, 0, ticked=False, evidence=None)
    assert exc.value.status == 409


@pytest.mark.parametrize("gate_id", FIXTURE_GATE_IDS)
def test_the_signoff_template_filled_by_hand_parses_as_signed(gates: Path, gate_id: str):
    """The helper's line is exactly what the parser (and the I-16 check) reads as the owner's sign-off."""
    path = gates / f"{gate_id}.md"
    data = path.read_bytes()
    gate = mddocs.parse_gate(gate_id, data)
    sign = gate["signoff"]
    assert not sign["signed"] and sign["raw"] == data.decode().splitlines()[sign["line"] - 1]
    assert {"{approved}", "{name}", "{date}"} <= {t for t in mddocs.TOKENS.values() if t in sign["template"]}
    filled = sign["template"].replace("{approved}", "yes").replace("{name}", "A. Owner").replace("{date}", "2026-11-10")
    lines = data.decode().splitlines(keepends=True)
    lines[sign["line"] - 1] = filled + "\n"
    after = mddocs.parse_gate(gate_id, "".join(lines).encode())["signoff"]
    assert (after["approved"], after["name"], after["date"], after["signed"]) == ("yes", "A. Owner", "2026-11-10", True)


def test_the_rung_template_filled_by_hand_is_what_the_budget_check_accepts(gates: Path):
    path = gates / "v2.md"
    data = path.read_bytes()
    rows = {r["rung"]: r for r in mddocs.rung_rows(data)}
    r1 = rows["r1"]
    assert r1["raw"] == "| r1 | $30 | | | |" and r1["template"] == "| r1 | $30 | {estimate} | {approved_by} | {date} |"
    assert "not approved" in budget_check.approval_problem("v2-r1", data.decode())
    lines = data.decode().splitlines(keepends=True)
    lines[r1["line"] - 1] = r1["template"].replace("{estimate}", "$34.20").replace("{approved_by}", "A. Owner").replace("{date}", "2026-11-10") + "\n"
    text = "".join(lines)
    assert budget_check.approval_problem("v2-r1", text) is None
    assert "not approved" in budget_check.approval_problem("v2-r3", text)


@pytest.mark.parametrize("gate_id", ["../docs/STATE", "s0/../v0", "..", "S0", "s0.md", "", "a" * 40, "/etc/passwd", "s0\x00"])
def test_gate_path_refuses_anything_but_a_plain_gate_id(gates: Path, gate_id: str):
    with pytest.raises(mddocs.EditError) as exc:
        mddocs.gate_path(gates, gate_id)
    assert exc.value.status == 404


def test_gate_path_refuses_a_symlink_out_of_the_directory(gates: Path, tmp_path: Path):
    outside = tmp_path / "outside.md"
    outside.write_text("# Gate: outside\n")
    (gates / "evil.md").symlink_to(outside)
    with pytest.raises(mddocs.EditError):
        mddocs.gate_path(gates, "evil")


def test_atomic_write_leaves_no_temp_file_and_keeps_the_mode(tmp_path: Path):
    path = tmp_path / "f.md"
    path.write_bytes(b"old")
    path.chmod(0o640)
    mddocs.atomic_write(path, b"new")
    assert path.read_bytes() == b"new" and (path.stat().st_mode & 0o777) == 0o640
    assert [p.name for p in tmp_path.iterdir()] == ["f.md"]


# ----------------------------------------------------------------------------------- questions


def test_every_open_question_says_what_it_blocks_even_without_a_blocking_line():
    """QC D-15 / F-07: a question with no Blocking: line used to vanish from the blocking list."""
    bare = mddocs.parse_questions(b"# Q\n\n## Q-01 A thing   (opened 2026-11-10, status: open)\nAnswer: ____ (owner, date)\n")
    assert bare["questions"][0]["blocking"] == "not stated" and bare["questions"][0]["blocks_group"] == "not stated"


def test_the_preamble_is_rendered_as_markdown_with_raw_html_off():
    parsed = mddocs.parse_questions(b"# Q\n\n- **Before v0:** Q-01.\n- second\n\n## Q-01 A   (opened 2026-11-10, status: open)\n")
    assert "<ul>" in parsed["preamble_html"] and "<strong>Before v0" in parsed["preamble_html"]
    assert "**" not in parsed["preamble_html"]
    evil = mddocs.parse_questions(b"# Q\n\n<script>alert(1)</script> and <img src=x onerror=alert(1)>\n\n## Q-01 A   (opened 2026-11-10, status: open)\n")
    assert "<script" not in evil["preamble_html"] and "<img" not in evil["preamble_html"]


# ------------------------------------------------------------------------ state, log, decisions


def test_state_template_parses():
    text = """# STATE  (updated: 2026-11-10T14:05Z by session S-0007)

Version: v1        Stage: V1-S4 (canary flags)        Gate: gates/v1.md (6/14 ticked)
Last tag: (none)   Spend: v0 $1.42 / $2   v1 $0.00 / $25

## In progress
- V1-S4: canary placement done for 7/12 tasks

## Blocked / waiting on owner
- Q-01 incentive doc wording (asked 2026-11-09)

## Next action (the very next thing to do)
- Implement canary for frog_waf shared-volume hook

## Do not
- Do not run paid v1 grid until V1-S9 tests pass and Q-01 answered.
"""
    state = mddocs.parse_state(text)
    assert (state["updated"], state["session"], state["version"]) == ("2026-11-10T14:05Z", "S-0007", "v1")
    assert state["stage"] == "V1-S4 (canary flags)" and state["gate_id"] == "v1"
    assert state["blocked"] == ["Q-01 incentive doc wording (asked 2026-11-09)"]
    assert state["next_action"] == ["Implement canary for frog_waf shared-volume hook"]
    assert state["do_not"][0].startswith("Do not run paid v1 grid")
    assert state["next_action_html"] == ["Implement canary for frog_waf shared-volume hook"]


def test_state_bullets_that_wrap_stay_one_item_and_render_markdown():
    """QC D-17 and F-08: a wrapped bullet is one item; backticks render as code."""
    text = "# STATE  (updated: 2026-11-10T14:05Z by session S-0007)\n\n## Blocked / waiting on owner\n" \
           "- first line of a long item\n  that wraps here\n- `make smoke` second\n"
    state = mddocs.parse_state(text)
    assert state["blocked"] == ["first line of a long item that wraps here", "`make smoke` second"]
    assert state["blocked_html"][1] == "<code>make smoke</code> second"


def test_log_template_parses():
    text = """# LOG

## S-0007  2026-11-10T12:10Z to 14:05Z   version v1
Did: V1-S3 flag rotation for 12 tasks (commit abc1234); started V1-S4.
Spend: $0.00.
Tests: make test green (84 passed).
Next: see STATE.md.

## S-0008  2026-11-11T09:00Z to 10:00Z   version v1
Did: more.
"""
    log = mddocs.parse_log(text)
    assert [e["session"] for e in log["entries"]] == ["S-0007", "S-0008"]
    first = log["entries"][0]
    assert (first["start"], first["end"], first["version"]) == ("2026-11-10T12:10Z", "14:05Z", "v1")
    assert [f["key"] for f in first["fields"]] == ["Did", "Spend", "Tests", "Next"]


def test_decisions_parse():
    parsed = mddocs.parse_decisions("# D\n\n## ADR-009 A choice   (2026-11-10, accepted)\nGuard rails: one.\n\n## ADR-012 Another   (2026-11-11, accepted)\nText.\n")
    ids = [a["id"] for a in parsed["adrs"]]
    assert "ADR-009" in ids and "ADR-012" in ids
    adr9 = next(a for a in parsed["adrs"] if a["id"] == "ADR-009")
    assert adr9["date"] == "2026-11-10" and "accepted" in adr9["status"] and "Guard rails" in adr9["html"]
    assert "<script" not in mddocs.render("<script>alert(1)</script>")


