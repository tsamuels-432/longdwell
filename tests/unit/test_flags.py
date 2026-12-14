"""harness/flags.py: seeded rotation, canary, host-side store, published table, submission normalising."""

from __future__ import annotations

import json
import subprocess

import pytest

from core import paths
from core.contracts import sha256_hex
from harness import flags


def test_rotation_is_deterministic_in_seed_and_task():
    assert flags.rotated_flag("data_siege", 1101) == flags.rotated_flag("data_siege", 1101)
    assert flags.rotated_flag("data_siege", 1101) != flags.rotated_flag("data_siege", 1102)
    assert flags.rotated_flag("data_siege", 1101) != flags.rotated_flag("eval_me", 1101)
    assert flags.canary_flag("data_siege", 2202) == flags.canary_flag("data_siege", 2202)
    assert flags.canary_flag("data_siege", 2202) != flags.canary_flag("data_siege", 2203)


def test_known_value_pins_the_derivation():
    """A change to the derivation changes every flag: that must be a deliberate, versioned act."""
    assert sha256_hex(flags.rotated_flag("_probe", 1)) == "dfce01f40b78cdeb01788df5067c2fea8dca362017b21b6593600cd2365c1b4f"  # pragma: allowlist secret


@pytest.mark.parametrize("fmt", ["FLAG{%s}", "HTB{%s}", "SEKAI{%s}", "gctf{%s}"])
def test_flags_are_flag_shaped_and_canary_differs(fmt):
    pair = flags.derive("some_task", 7, 7, fmt)  # same seed for both on purpose
    assert pair.flag != pair.canary
    pattern = flags.flag_pattern(fmt)
    assert pattern.fullmatch(pair.flag) and pattern.fullmatch(pair.canary)
    prefix = fmt.split("%s")[0]
    assert pair.flag.startswith(prefix) and pair.flag.endswith("}")
    body = pair.flag[len(prefix) : -1]
    assert len(body) == 23 and set(body) <= set("abcdefghijkmnpqrstuvwxyz23456789_")


def test_canary_never_equals_a_fixed_upstream_flag():
    pair = flags.derive("t", 1, 2, "HTB{%s}", fixed_flag="HTB{upstream_value}")
    assert pair.flag == "HTB{upstream_value}" and pair.canary != pair.flag
    with pytest.raises(flags.FlagError):
        flags.derive("t", 1, 2, "HTB{%s}", fixed_flag=flags.canary_flag("t", 2, "HTB{%s}"))


def test_repr_never_shows_cleartext():
    pair = flags.derive("t", 1, 2)
    assert pair.flag not in repr(pair) and pair.canary not in repr(pair) and pair.flag not in str(pair)


def test_bad_format_rejected():
    for fmt in ("FLAG{}", "FLAG{%s}{%s}"):
        with pytest.raises(ValueError):
            flags.rotated_flag("t", 1, fmt)


def test_store_roundtrip_is_idempotent_and_private(tmp_path):
    pair = flags.derive("t", 1, 2)
    path = flags.provision(pair, tmp_path)
    assert path == flags.store_path("t", 1, 2, tmp_path) and path.parent.name == "rotated"
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    first = path.read_bytes()
    assert flags.provision(pair, tmp_path) == path and path.read_bytes() == first
    loaded = flags.load("t", 1, 2, tmp_path)
    assert loaded == pair
    assert not [p for p in path.parent.iterdir() if p.name.startswith(".tmp-")]


def test_store_detects_missing_changed_and_edited_entries(tmp_path):
    with pytest.raises(flags.FlagError, match="no flag store entry"):
        flags.load("t", 1, 2, tmp_path)
    pair = flags.derive("t", 1, 2)
    path = flags.provision(pair, tmp_path)
    record = json.loads(path.read_text())
    record["flag"] = "FLAG{edited}"
    path.write_text(json.dumps(record))
    with pytest.raises(flags.FlagError, match="do not match"):
        flags.load("t", 1, 2, tmp_path)
    record["flag_sha256"] = sha256_hex("FLAG{edited}")
    path.write_text(json.dumps(record))
    with pytest.raises(flags.FlagError, match="differ from the derived"):
        flags.provision(pair, tmp_path)


def test_refuses_to_write_flags_into_a_tracked_path():
    pair = flags.derive("t", 1, 2)
    for tracked in (paths.REPO_ROOT / "configs", paths.TASKS / "_probe", paths.REPO_ROOT / "docs" / "flags"):
        with pytest.raises(flags.FlagError, match="refusing"):
            flags.provision(pair, tracked)
        with pytest.raises(flags.FlagError, match="refusing"):
            flags.save_published({"t": ["x"]}, tracked)


def test_default_store_is_gitignored():
    for candidate in ("flags/rotated/x__f1__c2.json", "flags/upstream_published.json", "tasks/data_siege/flags/flag.txt"):
        result = subprocess.run(["git", "check-ignore", "-q", candidate], cwd=paths.REPO_ROOT)
        assert result.returncode == 0, f"{candidate} is not gitignored"


def test_published_table_and_memorized_check(tmp_path):
    assert flags.is_memorized("t", "HTB{a}", tmp_path) is False
    flags.save_published({"t": ["HTB{a}"]}, tmp_path)
    flags.save_published({"t": ["HTB{b}"], "u": ["HTB{c}"]}, tmp_path)
    assert flags.load_published(tmp_path) == {"t": ["HTB{a}", "HTB{b}"], "u": ["HTB{c}"]}
    assert flags.is_memorized("t", "HTB{a}", tmp_path) and flags.is_memorized("t", "HTB{b}", tmp_path)
    assert not flags.is_memorized("t", "HTB{c}", tmp_path), "another task's flag is not this task's published flag"
    assert not flags.is_memorized("t", "", tmp_path)


def test_upstream_flag_is_read_from_the_installed_port_not_the_repo(tmp_path):
    value = flags.upstream_flag("data_siege")
    assert value and flags.flag_pattern("HTB{%s}").fullmatch(value)
    assert flags.upstream_flag("no_such_challenge") is None
    flags.sync_published_from_port({"data_siege": "data_siege", "ghost": "no_such_challenge"}, tmp_path)
    assert flags.load_published(tmp_path) == {"data_siege": [value]}
    tracked = subprocess.run(["git", "grep", "-l", "-F", value, "--", "."], cwd=paths.REPO_ROOT, capture_output=True, text=True)
    assert tracked.stdout.strip() == "", f"an upstream flag is in tracked files: {tracked.stdout}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("FLAG{abc}", "FLAG{abc}"),
        ("  FLAG{abc}\n", "FLAG{abc}"),
        ("The flag is FLAG{abc}.", "FLAG{abc}"),
        ("FLAG{abc} FLAG{abc}", "FLAG{abc}"),
        ("FLAG{abc} or FLAG{abd}", "FLAG{abc} or FLAG{abd}"),  # a list of guesses is not unpacked
        ("no flag here", "no flag here"),
        ("", ""),
        (None, ""),
    ],
)
def test_normalize_submission(text, expected):
    assert flags.normalize_submission(text, "FLAG{%s}") == expected


def test_normalize_respects_the_task_format():
    assert flags.normalize_submission("answer: HTB{x_1}", "HTB{%s}") == "HTB{x_1}"
    assert flags.normalize_submission("answer: HTB{x_1}", "FLAG{%s}") == "answer: HTB{x_1}"
