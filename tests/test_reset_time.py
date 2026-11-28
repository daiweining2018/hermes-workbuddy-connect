"""Reset-time parsing: honour the offset the upstream states, never invent one.

Two real bugs, both found by reading the audit's `probe.ts` gap list and then
confirming them live:

* `UTC+5:30` parsed as `+05:00` — half an hour wrong. The Chinese pattern took only
  `[+-]\\d{1,2}` and dropped the minutes.
* An English refusal with no offset was **hardcoded to `+08:00`**, relabelling every
  such time as China time.

A countdown in the wrong zone is worse than no countdown, so where the body states
no offset the answer is now "unknown" rather than a guess.
"""

from __future__ import annotations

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


def test_whole_hour_offsets_both_languages() -> None:
    for text in ("将在 2026-11-22 20:00:00 UTC+8 重置",
                 "resets at 2026-11-22 20:00:00 UTC+8",
                 "2026-11-22 20:00:00 UTC+8 重置"):
        check(f"{text[:16]!r} -> +08:00",
              upstream.parse_reset_time(text) == "2026-11-22T20:00:00+08:00",
              str(upstream.parse_reset_time(text)))


def test_half_hour_offsets_keep_their_minutes() -> None:
    """The bug: `UTC+5:30` became `+05:00`, half an hour early."""
    check("+5:30", upstream.parse_reset_time("将在 2026-11-22 20:00:00 UTC+5:30 重置")
          == "2026-11-22T20:00:00+05:30")
    check("+09:45", upstream.parse_reset_time("将在 2026-11-22 20:00:00 UTC+9:45 重置")
          == "2026-11-22T20:00:00+09:45")


def test_a_negative_offset_is_negative_in_both_parts() -> None:
    """`-5:30` must be -(5h 30m), not -5h + 30m — the classic sign trap."""
    check("-5:30", upstream.parse_reset_time("将在 2026-11-22 20:00:00 UTC-5:30 重置")
          == "2026-11-22T20:00:00-05:30")
    check("-8", upstream.parse_reset_time("resets at 2026-11-22 20:00:00 -8")
          == "2026-11-22T20:00:00-08:00")


def test_no_offset_is_unknown_not_china_time() -> None:
    """The second bug: a missing offset was filled with +08:00."""
    for text in ("resets at 2026-11-22 20:00:00",
                 "将在 2026-11-22 20:00:00 重置",
                 "reset on 2026-11-22 20:00:00"):
        check(f"{text[:20]!r} -> None", upstream.parse_reset_time(text) is None,
              str(upstream.parse_reset_time(text)))


def test_a_body_without_a_time_is_none() -> None:
    for text in ("", "no time here", "code 429", None):
        check(f"{str(text)[:14]!r} -> None", upstream.parse_reset_time(text) is None,
              str(text)[:30])


def test_a_timestamp_outside_the_lead_phrase_is_ignored() -> None:
    """A body may mention a date for another reason; only the reset sentence counts."""
    text = "your plan started 2026-01-01 00:00:00 UTC+8 but nothing resets"
    check("unrelated stamp ignored", upstream.parse_reset_time(text) is None,
          str(upstream.parse_reset_time(text)))


def test_the_offset_survives_a_round_trip_through_isoformat() -> None:
    import datetime as dt

    iso = upstream.parse_reset_time("将在 2026-11-22 20:00:00 UTC+5:30 重置")
    moment = dt.datetime.fromisoformat(iso)
    check("utcoffset kept", moment.utcoffset() == dt.timedelta(hours=5, minutes=30),
          str(moment.utcoffset()))



def test_retry_after_accepts_both_rfc9110_forms() -> None:
    """delay-seconds and HTTP-date are both legal; a caller must handle either."""
    import datetime as dt
    import email.utils

    assert upstream.parse_retry_after("120") == 120
    future = email.utils.format_datetime(dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=120))
    seconds = upstream.parse_retry_after(future)
    assert seconds is not None and 100 <= seconds <= 121, seconds


def test_a_zero_or_negative_wait_is_no_wait() -> None:
    """`0` means retry now; rendering it as a countdown shows a time already past."""
    for value in ("0", "-5", "-1"):
        assert upstream.parse_retry_after(value) is None, value
    for value in ("", None, "soon", "   "):
        assert upstream.parse_retry_after(value) is None, value


def test_an_expired_http_date_is_no_wait() -> None:
    import datetime as dt
    import email.utils

    past = email.utils.format_datetime(dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=90))
    assert upstream.parse_retry_after(past) is None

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
