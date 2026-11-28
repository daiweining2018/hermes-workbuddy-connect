"""A repeated auto-check-in failure must be visible.

`run()` returned its error to the caller and recorded nothing, so only the SUCCESS path left a
timestamp. That is the wrong half to keep: a success needs no explanation, a failure does. Without a
record the panel could not say "tried 4 times today, last at 09:12, all refused", and a user could
not tell a broken switch from a signed-out account from an upstream "already signed in today".

The record is bounded to a fortnight — enough to notice a pattern, without growing one entry per day
for ever.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402
import auto_checkin  # noqa: E402
import daily_done  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def sandbox():
    fixed = Path(tempfile.mkdtemp(prefix="wb-attempt-"))
    daily_done.state_path = lambda: fixed / "daily.json"
    return fixed


def test_nothing_recorded_before_an_attempt() -> None:
    sandbox()
    check("empty", auto_checkin.last_attempt() == {},
          str(auto_checkin.last_attempt()))


def test_a_failure_is_recorded() -> None:
    sandbox()
    record = auto_checkin.record_attempt(ok=False, error="upstream refused", account_id="a1")
    check("one try", record["tries"] == 1, str(record["tries"]))
    check("marked failed", record["lastOk"] is False, str(record["lastOk"]))
    check("the reason is kept", "refused" in record["lastError"], record["lastError"])
    check("an instant is kept", record["lastAttemptAt"] > 0, str(record["lastAttemptAt"]))


def test_attempts_accumulate_within_the_day() -> None:
    sandbox()
    for _ in range(3):
        auto_checkin.record_attempt(ok=False, error="x")
    record = auto_checkin.record_attempt(ok=False, error="x")
    check("four tries", record["tries"] == 4, str(record["tries"]))


def test_a_success_is_recorded_too() -> None:
    """The tally must not only count failures, or 'tried 4 times' would exclude the working ones."""
    sandbox()
    auto_checkin.record_attempt(ok=False, error="x")
    record = auto_checkin.record_attempt(ok=True)
    check("two tries", record["tries"] == 2, str(record["tries"]))
    check("the latest is a success", record["lastOk"] is True, str(record["lastOk"]))


def test_the_record_survives_a_reread() -> None:
    """It is read by a different process (the card's status read)."""
    sandbox()
    auto_checkin.record_attempt(ok=False, error="disk full")
    stored = auto_checkin.last_attempt()
    check("a try is stored", stored.get("tries") == 1, str(stored))
    check("the reason is stored", "disk" in str(stored.get("lastError")), str(stored))


def test_the_log_is_bounded_to_a_fortnight() -> None:
    sandbox()
    import json

    path = auto_checkin.attempts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # 30 old days plus today.
    document = {f"2026-01-{day:02d}": {"tries": 1} for day in range(1, 31)}
    path.write_text(json.dumps(document), encoding="utf-8")
    auto_checkin.record_attempt(ok=True)
    kept = json.loads(path.read_text(encoding="utf-8"))
    check("bounded", len(kept) <= 14, f"len={len(kept)}")
    check("today is kept", any(k.startswith("20") for k in kept), str(sorted(kept)[-3:]))


def test_a_broken_log_does_not_break_the_attempt() -> None:
    sandbox()
    path = auto_checkin.attempts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    try:
        record = auto_checkin.record_attempt(ok=False, error="x")
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(f"a corrupt log raised: {exc}") from exc
    check("it still records", record["tries"] == 1, str(record["tries"]))


def test_run_logged_wraps_run(  ) -> None:
    """Guards the wiring: the recorder must be reachable from the path callers use."""
    check("run_logged exists", hasattr(auto_checkin, "run_logged"), "no wrapper")
    sandbox()
    # With auto-check-in disabled, run() skips — and the wrapper must still record the attempt.
    # Stubbing a module-level function is global state: restore it, or every later
    # test in the session sees "auto_checkin 未开启" no matter what it enabled.
    original_enabled = auto_checkin.enabled
    auto_checkin.enabled = lambda: False
    try:
        result = auto_checkin.run_logged(force=False)
    finally:
        auto_checkin.enabled = original_enabled
    check("it reports the skip", bool(result.get("skipped")), str(result)[:80])
    check("the attempt is attached", bool(result.get("attempt")), str(result.get("attempt")))
    check("the tally is attached", result.get("attemptsToday") == 1,
          str(result.get("attemptsToday")))


def test_the_status_publishes_it() -> None:
    """Guards the wiring on the read side."""
    source = (ROOT / "dashboard" / "status_fields.py").read_text(encoding="utf-8")
    check("the status carries it", "autoCheckinAttempt" in source, "not published")
    card = (ROOT / "desktop" / "ui" / "card.js").read_text(encoding="utf-8")
    check("the card reads it", "autoCheckinAttempt" in card, "published but never read")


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
