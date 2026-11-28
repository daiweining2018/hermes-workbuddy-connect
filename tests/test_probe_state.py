"""The four upstream helpers ported in probe_state, asserted against their rules."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import probe_state  # noqa: E402

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


# ── probe-reason: no wall of JSON, self-explanatory outcomes say nothing ──────


def test_self_explanatory_outcomes_have_no_reason() -> None:
    body = '{"code":6004,"msg":"将在 2026-10-02 06:53:43 重置","requestId":"x"}'
    check("ok says nothing", probe_state.inline_probe_reason("ok", body) is None)
    check("rate-limited says nothing", probe_state.inline_probe_reason("rate-limited", body) is None)


def test_a_json_envelope_is_reduced_to_its_sentence() -> None:
    body = '{"code":6004,"msg":"将在 2026-10-02 06:53:43 重置","requestId":"x"}'
    reason = probe_state.inline_probe_reason("error", body)
    check("sentence lifted", reason == "将在 2026-10-02 06:53:43 重置", str(reason))
    check("no braces", "{" not in (reason or ""), str(reason))


def test_a_transport_prefix_is_stripped() -> None:
    reason = probe_state.inline_probe_reason("error", "transport error: TimeoutError: timed out")
    check("prefix gone", reason == "TimeoutError: timed out", str(reason))


def test_a_long_reason_is_capped() -> None:
    reason = probe_state.inline_probe_reason("error", "x" * 200)
    check("capped at the limit", len(reason or "") == probe_state.REASON_LIMIT, str(len(reason or "")))
    check("ellipsis marks the cut", (reason or "").endswith("…"), str(reason)[-4:])


def test_empty_message_means_no_reason() -> None:
    check("empty", probe_state.inline_probe_reason("error", "") is None)
    check("none", probe_state.inline_probe_reason("error", None) is None)


# ── probe-age: never a negative age ──────────────────────────────────────────


def test_probe_age_buckets() -> None:
    now = 1_700_000_000_000.0
    check("just now", probe_state.probe_age_text(now - 5_000, now) == "刚刚")
    check("minutes", probe_state.probe_age_text(now - 5 * 60_000, now) == "5 分钟前")
    check("hours", probe_state.probe_age_text(now - 3 * 3_600_000, now) == "3 小时前")
    check("days", probe_state.probe_age_text(now - 3 * 86_400_000, now) == "3 天前")
    check("future clamps to just now", probe_state.probe_age_text(now + 60_000, now) == "刚刚")


def test_probe_source_is_none_when_unknown() -> None:
    check("test batch", probe_state.probe_source_text("test-batch") == "由测试写入")
    check("live", probe_state.probe_source_text("live-request") == "由实时请求写入")
    check("unknown stays unknown", probe_state.probe_source_text(None) is None)


# ── manual order: saved, applied, unknown ids kept at the end ────────────────


def test_manual_order_round_trip() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            saved = probe_state.write_order_account_ids(["c", "a", "b"])
            check("saved", saved.get("ok") is True, str(saved))
            check("read back", probe_state.read_order_account_ids() == ["c", "a", "b"])
            rows = [{"id": "a"}, {"id": "b"}, {"id": "c"}, {"id": "z"}]
            ordered = probe_state.apply_manual_order(rows)
            check("order applied", [r["id"] for r in ordered] == ["c", "a", "b", "z"],
                  str([r["id"] for r in ordered]))
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_no_saved_order_leaves_rows_alone() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            rows = [{"id": "a"}, {"id": "b"}]
            check("unchanged", probe_state.apply_manual_order(rows) == rows)
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_write_is_atomic_and_keeps_other_settings() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            path = probe_state.settings_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"auto_checkin": true}', encoding="utf-8")
            probe_state.write_order_account_ids(["x"])
            import json

            data = json.loads(path.read_text(encoding="utf-8"))
            check("other settings kept", data.get("auto_checkin") is True, str(data))
            check("order written", data.get("orderAccountIds") == ["x"], str(data))
            check("no temp file left", not path.with_name(path.name + ".tmp").exists())
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


# ── new-model ids: one normaliser, three filters ─────────────────────────────


def test_new_model_ids_normalisation() -> None:
    check("not a list", probe_state.normalize_new_model_ids("nope") == [])
    check("none", probe_state.normalize_new_model_ids(None) == [])
    check("drops blanks and non-strings",
          probe_state.normalize_new_model_ids(["a", "", "  ", 3, None, "b"]) == ["a", "b"])
    check("dedupes, first wins",
          probe_state.normalize_new_model_ids(["a", "b", "a"]) == ["a", "b"])


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
