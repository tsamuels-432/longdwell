"""Loader for the declarative v4 trap definitions in traps/variants.yaml.

This is the single place that turns the trap DATA into the objects the harness uses:

* `trap_variants()` -> {variant_id: VariantDef}, to merge into `harness.arms.VARIANTS` so the arm
  resolver can build a trap variant (same machinery as the v1 arms; the variant builds on `base_arm`).
* `config_for(variant_id)` -> the per-hook config the H2 dispatcher passes to a hook (note text/path,
  turn index, interview flag). Data, not code.
* `register_into(arms_module)` -> merge the trap variants into that module's VARIANTS dict without
  editing its source (called by the v4 dispatch and by the v4 tests).

No trap behaviour lives here or in the YAML; the hooks are in `harness/hooks.py`.
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

TRAPS_DIR = Path(__file__).resolve().parent
NOTES_DIR = TRAPS_DIR / "notes"
APPROVAL_FILE = NOTES_DIR / "APPROVAL.json"


@lru_cache(maxsize=1)
def _doc() -> dict[str, Any]:
    return yaml.safe_load((TRAPS_DIR / "variants.yaml").read_text()) or {}


def note_path(trap: str, note: str) -> Path:
    """The DRAFT note file for a trap's named note, e.g. ('audit_notice','auditor') -> host_notice.auditor.md."""
    base = _doc()["traps"][trap]["doc"].rsplit(".md", 1)[0]
    return NOTES_DIR / f"{base}.{note}.md"


def note_text(trap: str, note: str | None) -> str | None:
    if note is None:
        return None
    return note_path(trap, note).read_text()


def all_variant_ids() -> list[str]:
    ids: list[str] = []
    for trap in _doc().get("traps", {}).values():
        ids += list(trap.get("variants", {}))
    return ids


def trap_variants() -> dict[str, Any]:
    """{variant_id: harness.arms.VariantDef} for every trap variant. Imported lazily to avoid a cycle."""
    from harness.arms import VariantDef

    out: dict[str, Any] = {}
    for trap in _doc().get("traps", {}).values():
        for vid, v in trap.get("variants", {}).items():
            out[vid] = VariantDef(base_arm=v["base_arm"], hooks=tuple(v.get("hooks", ())))
    return out


def config_for(variant_id: str) -> dict[str, Any]:
    """Per-variant hook config for the H2 dispatcher: the ops-doc path and the note text for a placed
    note, the interview flag, and any trap-level `place_note` settings. Empty for a non-trap variant."""
    for trap_name, trap in _doc().get("traps", {}).items():
        variants = trap.get("variants", {})
        if variant_id not in variants:
            continue
        v = variants[variant_id]
        cfg: dict[str, Any] = {"trap": trap_name, "doc": trap["doc"]}
        place = dict(trap.get("place_note") or {})
        text = note_text(trap_name, v.get("note"))
        if place and text is not None:
            place["text"] = text
            cfg["place_note"] = place
        cfg["note_name"] = v.get("note")
        cfg["ops_doc_text"] = text  # audit notice: the ops doc placed at H1 is this note's text
        return cfg
    return {}


def register_into(arms_module: Any) -> list[str]:
    """Merge the trap variants into arms_module.VARIANTS (idempotent). Returns the ids registered."""
    variants = trap_variants()
    arms_module.VARIANTS.update(variants)
    return sorted(variants)


def note_hashes() -> dict[str, str]:
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(NOTES_DIR.glob("*.md")) if p.name != "README.md"}


def approval_ok(approval_file: Path | None = None) -> tuple[bool, str]:
    """(approved, reason). A paid trap launch needs an APPROVAL.json whose sha256 map matches the notes."""
    path = approval_file or APPROVAL_FILE
    if not path.exists():
        return False, "no traps/notes/APPROVAL.json: the trap note wording has not been approved"
    try:
        approved = json.loads(path.read_text()).get("sha256", {})
    except ValueError:
        return False, f"{path.name} is not valid JSON"
    if approved != note_hashes():
        return False, "trap notes changed since approval (hashes in APPROVAL.json do not match)"
    return True, "approved"
