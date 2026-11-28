"""Growth must record what it tried, even though the upstream decides what is settled.

`growth.py` wrote nothing. That is defensible for the DECISION — the upstream is the source of truth
about whether today's tier is already redeemed, and re-asking is more correct than trusting a local
guess. It is not defensible for the RECORD: when a redeem or activate fails, nothing said it was
tried, how often, or with what error. A user saw "failed" and could not tell a transient refusal from
a capability that has never worked.

The record is per-day and per-capability, bounded to a fortnight, and never raises — a broken log must
not fail a redeem the upstream already performed.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402
import growth  # noqa: E402
import shim  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def sandbox():
    fixed = Path(tempfile.mkdtemp(prefix="wb-growth-"))
    original = shim.settings_path
    shim.settings_path = lambda: fixed / "settings.json"
    return fixed, original


def test_nothing_recorded_before_an_attempt() -> None:
    fixed, original = sandbox()
    try:
        check("empty", growth.last_attempts() == {}, str(growth.last_attempts()))
    finally:
        shim.settings_path = original


def test_a_failure_is_recorded() -> None:
    fixed, original = sandbox()
    try:
        row = growth.record_attempt("redeem", ok=False, account_id="a1", error="refused")
    finally:
        shim.settings_path = original
    check("one try", row["tries"] == 1, str(row["tries"]))
    check("one failure", row["failures"] == 1, str(row["failures"]))
    check("marked failed", row["lastOk"] is False, str(row["lastOk"]))
    check("the reason is kept", "refused" in row["lastError"], row["lastError"])
    check("an instant is kept", row["lastAttemptAt"] > 0, str(row["lastAttemptAt"]))


def test_attempts_accumulate_and_failures_are_counted_separately() -> None:
    fixed, original = sandbox()
    try:
        growth.record_attempt("redeem", ok=False, error="x")
        growth.record_attempt("redeem", ok=False, error="x")
        row = growth.record_attempt("redeem", ok=True)
    finally:
        shim.settings_path = original
    check("three tries", row["tries"] == 3, str(row["tries"]))
    check("two failures", row["failures"] == 2, str(row["failures"]))
    check("the latest succeeded", row["lastOk"] is True, str(row["lastOk"]))


def test_capabilities_are_tracked_separately() -> None:
    """redeem and activate fail for different reasons; one tally for both hides that."""
    fixed, original = sandbox()
    try:
        growth.record_attempt("redeem", ok=False)
        growth.record_attempt("activate", ok=True)
        today = growth.last_attempts()
    finally:
        shim.settings_path = original
    check("both present", set(today) == {"redeem", "activate"}, str(sorted(today)))
    check("redeem has a failure", today["redeem"]["failures"] == 1, str(today["redeem"]))
    check("activate has none", today["activate"]["failures"] == 0, str(today["activate"]))


def test_the_record_survives_a_reread() -> None:
    """It is read by a different process (the card's status read)."""
    fixed, original = sandbox()
    try:
        growth.record_attempt("redeem", ok=False, error="disk full")
        stored = growth.last_attempts()
    finally:
        shim.settings_path = original
    check("stored", stored.get("redeem", {}).get("tries") == 1, str(stored))
    check("reason stored", "disk" in str(stored.get("redeem", {}).get("lastError")), str(stored))


def test_a_broken_log_does_not_raise() -> None:
    fixed, original = sandbox()
    try:
        path = growth.attempts_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("not json", encoding="utf-8")
        row = growth.record_attempt("redeem", ok=False)
    finally:
        shim.settings_path = original
    check("it still records", row["tries"] == 1, str(row["tries"]))


def test_the_log_is_bounded() -> None:
    import json

    fixed, original = sandbox()
    try:
        path = growth.attempts_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        document = {f"2026-01-{day:02d}": {"redeem": {"tries": 1}} for day in range(1, 31)}
        path.write_text(json.dumps(document), encoding="utf-8")
        growth.record_attempt("redeem", ok=True)
        kept = json.loads(path.read_text(encoding="utf-8"))
    finally:
        shim.settings_path = original
    check("bounded to a fortnight", len(kept) <= 14, f"len={len(kept)}")


def test_the_batch_records_it() -> None:
    """Guards the wiring: a helper nobody calls records nothing."""
    source = (ROOT / "growth.py").read_text(encoding="utf-8")
    start = source.index("def redeem_all(")
    body = source[start:start + 1600]
    check("the batch records", "record_attempt(" in body, "redeem_all does not record")


def main() -> int:
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
