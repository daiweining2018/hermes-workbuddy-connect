"""Promotion windows: accept `24:00`, honour the timezone, and drop only the broken window.

Three defects verified before the fix:

1. **`24:00` was rejected.** `_hhmm` required `hour <= 23`, so the ordinary "runs until end of day"
   spelling parsed to None — and a None start or end made the whole schedule count as ACTIVE, which
   is the opposite of the intended window. A promotion meant to end at midnight was shown all day.

2. **`schedule.timezone` was ignored.** The function's own docstring quotes
   `"timezone": "Asia/Shanghai"` while the code compared against local time, so a promotion written
   in another zone read active at the wrong hours for everyone outside it.

3. **One unparseable window made everything active.** `return True` inside the loop let a single
   malformed entry mask the others.

The documented default is kept: a schedule where NOTHING can be read still counts as active, because
a badge we cannot read is still a badge the user should see.
"""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def at(hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(2026, 3, 1, hour, minute)


def test_midnight_end_is_accepted() -> None:
    """`24:00` is the ordinary 'until end of day' spelling."""
    parsed = upstream._hhmm("24:00")  # noqa: SLF001
    check("24:00 parses", parsed is not None, str(parsed))
    check("it sorts after 23:59", parsed > dt.time(23, 59), str(parsed))


def test_ordinary_times_still_parse() -> None:
    check("00:00", upstream._hhmm("00:00") == dt.time(0, 0))  # noqa: SLF001
    check("09:30", upstream._hhmm("09:30") == dt.time(9, 30))  # noqa: SLF001
    check("23:59", upstream._hhmm("23:59") == dt.time(23, 59))  # noqa: SLF001


def test_impossible_times_are_still_rejected() -> None:
    for value in ("25:00", "24:30", "12:60", "abc", "", "12"):
        check(f"{value!r} rejected", upstream._hhmm(value) is None, str(value))  # noqa: SLF001


def test_a_window_ending_at_midnight_is_enforced() -> None:
    """The defect: this read as active all day."""
    schedule = {"daily": [{"start": "09:00", "end": "24:00"}]}
    check("before the window is inactive", upstream.window_active(schedule, at(8)) is False)
    check("inside is active", upstream.window_active(schedule, at(10)) is True)
    check("late evening is active", upstream.window_active(schedule, at(23)) is True)


def test_an_unreadable_window_does_not_mask_a_readable_one() -> None:
    mixed = {"daily": [{"start": "bad", "end": "worse"},
                       {"start": "09:00", "end": "17:00"}]}
    check("outside the good window is inactive",
          upstream.window_active(mixed, at(20)) is False)
    check("inside the good window is active",
          upstream.window_active(mixed, at(10)) is True)


def test_a_wholly_unreadable_schedule_still_counts_as_active() -> None:
    """The documented default: a badge we cannot read is still a badge to show."""
    for schedule in ({"daily": [{"start": "x", "end": "y"}]}, {"weird": 1}, {}, None, "text"):
        check(f"{schedule!r} is active", upstream.window_active(schedule, at(12)) is True,
              str(schedule))


def test_the_timezone_is_honoured() -> None:
    """A window written on the author's clock must be read on that clock."""
    # 09:00-17:00 in Tokyo is 00:00-08:00 UTC. At 01:00 UTC the window is OPEN in Tokyo.
    schedule = {"daily": [{"start": "09:00", "end": "17:00"}], "timezone": "Asia/Tokyo"}
    open_utc = dt.datetime(2026, 3, 1, 1, 0, tzinfo=dt.timezone.utc)
    closed_utc = dt.datetime(2026, 3, 1, 12, 0, tzinfo=dt.timezone.utc)
    check("01:00 UTC is inside 09:00-17:00 Tokyo",
          upstream.window_active(schedule, open_utc) is True)
    check("12:00 UTC is outside it",
          upstream.window_active(schedule, closed_utc) is False)


def test_an_unknown_timezone_falls_back_to_local() -> None:
    """An unreadable zone must not break the badge."""
    schedule = {"daily": [{"start": "09:00", "end": "17:00"}],
                "timezone": "Not/AZone"}
    try:
        result = upstream.window_active(schedule, at(10))
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(f"an unknown zone raised: {exc}") from exc
    check("it still answers", isinstance(result, bool), str(result))


def test_a_wrapping_window_still_works() -> None:
    """The nightly discount wraps midnight; that must keep working."""
    schedule = {"daily": [{"start": "23:00", "end": "07:50"}]}
    check("midnight is inside", upstream.window_active(schedule, at(0)) is True)
    check("23:30 is inside", upstream.window_active(schedule, at(23, 30)) is True)
    check("noon is outside", upstream.window_active(schedule, at(12)) is False)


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
