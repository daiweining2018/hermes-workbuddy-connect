"""Tests for the diagnostics trio: body_report, roster_seen, acl.

Each of these is a small module with one job, and each job has one way to be
wrong that nobody notices:

* body_report counts the wrong thing, so the number looks plausible and answers
  no question;
* roster_seen marks everything "new" on the first run, so the badge is noise;
* acl tightens a file until the owner cannot read it.

The ACL test runs against a throwaway file and asserts readability afterwards,
because that is the failure that would take the product down.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import shim  # noqa: E402
import acl  # noqa: E402
import body_report  # noqa: E402
import roster_seen  # noqa: E402



def _tmpdir() -> Path:
    return Path(tempfile.mkdtemp(prefix="wbtest-"))


# ---------------------------------------------------------------------------
# body_report
# ---------------------------------------------------------------------------


def test_composition_counts_by_role() -> None:
    body = {
        "messages": [
            {"role": "system", "content": "s" * 100},
            {"role": "tool", "content": "t" * 300},
            {"role": "user", "content": [{"type": "text", "text": "u" * 50}]},
        ],
        "tools": [{"type": "function", "function": {"name": "bash", "description": "d" * 20}}],
    }
    comp = body_report.composition(body)
    assert comp["messages"] == 3, comp
    assert comp["chars"] == 450, comp
    assert comp["by_role"] == {"system": 100, "tool": 300, "user": 50}, comp["by_role"]
    assert comp["tool_results_chars"] == 300, comp["tool_results_chars"]
    assert comp["tools"] == 1 and comp["tool_schema_chars"] > 20, comp
    assert comp["largest"][0]["role"] == "tool", comp["largest"]
    assert comp["bytes"] > comp["chars"], "encoded size must include the JSON scaffolding"


def test_composition_survives_odd_bodies() -> None:
    for body in ({}, {"messages": None}, {"messages": ["not a dict"]},
                 {"messages": [{"role": "user", "content": None}]}):
        comp = body_report.composition(body)
        assert comp["bytes"] >= 0 and comp["messages"] >= 0, comp


def test_growth_reports_the_jump() -> None:
    store = _tmpdir() / "sizes.json"
    small = body_report.composition({"messages": [{"role": "user", "content": "x" * 10}]})
    big = body_report.composition({"messages": [{"role": "user", "content": "x" * 5000}]})

    first = body_report.growth(small, "conv-1", path=store)
    assert first["delta"] is None, "no previous request means no delta, not zero"

    second = body_report.growth(big, "conv-1", path=store)
    assert second["previous"] == small["bytes"], second
    assert second["delta"] == big["bytes"] - small["bytes"], second

    other = body_report.growth(small, "conv-2", path=store)
    assert other["delta"] is None, "conversations must not be mixed up"


def test_describe_mentions_the_parts() -> None:
    comp = body_report.composition({
        "messages": [{"role": "tool", "content": "t" * 200}],
        "tools": [{"type": "function", "function": {"name": "bash"}}],
    })
    line = body_report.describe(comp)
    assert "工具结果" in line and "schema" in line, line


# ---------------------------------------------------------------------------
# roster_seen
# ---------------------------------------------------------------------------


def test_first_run_is_a_baseline() -> None:
    store = _tmpdir() / "seen.json"
    assert roster_seen.record(["a", "b"], store) == {}, "baseline is not an arrival"
    assert roster_seen.recent(7, store) == {}, "nothing may look new on day one"

    rows = [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]
    roster_seen.mark(rows, at=store, record_now=False)
    assert not any(row["new"] for row in rows), rows


def test_arrival_after_baseline_is_new() -> None:
    store = _tmpdir() / "seen.json"
    roster_seen.record(["a"], store)
    fresh = roster_seen.record(["a", "c"], store)
    assert list(fresh) == ["c"], fresh
    assert list(roster_seen.recent(7, store)) == ["c"]

    rows = [{"id": "a", "name": "A"}, {"id": "c", "name": "C"}]
    roster_seen.mark(rows, at=store, record_now=False)
    assert [row["new"] for row in rows] == [False, True], rows
    assert "first_seen" not in rows[0], "a baseline model has no arrival date"
    assert isinstance(rows[1]["first_seen"], int)
    assert "C" in roster_seen.summary(rows, at=store)


def test_window_expires() -> None:
    store = _tmpdir() / "seen.json"
    roster_seen.record(["old"], store, now=1_000_000)
    roster_seen.record(["new"], store, now=1_000_000 + 8 * 86400)
    fresh = roster_seen.recent(7, store, now=1_000_000 + 8 * 86400)
    assert list(fresh) == ["new"], fresh


def test_corrupt_store_does_not_raise() -> None:
    store = _tmpdir() / "seen.json"
    store.write_text("{not json", encoding="utf-8")
    assert roster_seen.load(store) == {}
    roster_seen.record(["a"], store)
    assert list(roster_seen.load(store)) == ["a"]


# ---------------------------------------------------------------------------
# acl
# ---------------------------------------------------------------------------


def test_targets_only_credential_shaped_files() -> None:
    base = _tmpdir()
    (base / "accounts").mkdir()
    keep = [
        base / "shim-token",
        base / ".workbuddy-device.json",
        base / "accounts" / "account-acct_x.json",
    ]
    for path in keep:
        path.write_text("x", encoding="utf-8")
    (base / "notes.txt").write_text("x", encoding="utf-8")

    found = {path.name for path in acl.targets(base)}
    assert {"shim-token", ".workbuddy-device.json", "account-acct_x.json"} <= found, found
    assert "notes.txt" not in found, "must not touch files it does not understand"


def test_harden_keeps_the_file_readable() -> None:
    path = _tmpdir() / "secret.json"
    path.write_text('{"token": "x"}', encoding="utf-8")

    result = acl.harden(path)
    assert result["ok"], result
    assert path.read_text(encoding="utf-8") == '{"token": "x"}', "hardening ate the file"

    if os.name == "nt":
        text = acl.acl(path)
        assert "Everyone" not in text, text
        assert os.environ.get("USERNAME", "") in text, text


def test_dry_run_changes_nothing() -> None:
    path = _tmpdir() / "secret.json"
    path.write_text("x", encoding="utf-8")
    before = acl.acl(path)
    result = acl.harden(path, dry_run=True)
    assert result.get("dry") is True, result
    assert acl.acl(path) == before, "dry run touched the ACL"


def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(tests)} tests)")


if __name__ == "__main__":
    main()
