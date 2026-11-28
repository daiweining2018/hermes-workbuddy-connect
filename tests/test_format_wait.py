"""A wait must be shown in the unit a person would use.

Minutes only is wrong in both directions, and both were verified in the code (`exp // 60`):

* a **30-hour** cooldown read as "1800 分钟" — nobody converts that in their head;
* a **20-second** wait read as "0 分钟" — which reads as already expired.

The tiers each exist because the next unit up would lose information the reader wants:

| range | unit | why |
|---|---|---|
| < 1 min | seconds | rounding to 0 is a lie |
| < 1 hour | minutes | the unit a short wait is planned in |
| < 2 days | hours | a cooldown is planned in hours |
| beyond | days | |

A negative or unreadable value answers "" rather than a number: an elapsed cooldown should render as
nothing, not as "0 分钟".
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import device  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def test_seconds_below_a_minute() -> None:
    """Rounding 20s to '0 分钟' reads as expired, which it is not."""
    check("20s", device.format_wait(20) == "20 秒", device.format_wait(20))
    check("1s", device.format_wait(1) == "1 秒", device.format_wait(1))
    check("59s", device.format_wait(59) == "59 秒", device.format_wait(59))


def test_minutes_below_an_hour() -> None:
    check("60s", device.format_wait(60) == "1 分钟", device.format_wait(60))
    check("30m", device.format_wait(1800) == "30 分钟", device.format_wait(1800))
    check("59m", device.format_wait(3599) == "59 分钟", device.format_wait(3599))


def test_hours_below_two_days() -> None:
    check("1h", device.format_wait(3600) == "1 小时", device.format_wait(3600))
    check("1.5h keeps a decimal", device.format_wait(5400) == "1.5 小时", device.format_wait(5400))
    # Above ten hours a decimal is noise; the reader plans in whole hours.
    check("17h rounds", device.format_wait(61200) == "17 小时", device.format_wait(61200))


def test_days_beyond_two_days() -> None:
    check("2d", device.format_wait(2 * 86400) == "2 天", device.format_wait(2 * 86400))
    check("30h is still hours",
          "小时" in device.format_wait(30 * 3600), device.format_wait(30 * 3600))


def test_an_elapsed_wait_renders_as_nothing() -> None:
    """A negative cooldown must not read as '0 分钟'."""
    for value in (-1, -3600, None, "abc", float("nan")):
        check(f"{value!r} is empty", device.format_wait(value) == "",
              repr(device.format_wait(value)))


def test_zero_is_a_real_wait() -> None:
    """0 is 'now', which is a second, not an error."""
    check("0s", device.format_wait(0) == "0 秒", repr(device.format_wait(0)))


def test_the_token_sentence_uses_it() -> None:
    """Guards the wiring: a formatter nobody calls changes nothing."""
    readout = {"tier": "virtual", "action": "ok", "salt": {"state": "ok"},
               "token": {"state": "ok", "expires_in_s": 200000}}
    rendered = device.describe_state(readout)
    check("a long expiry reads in days", "2 天" in rendered, rendered[:60])
    readout["token"]["expires_in_s"] = 5400
    check("a medium one reads in hours", "1.5 小时" in device.describe_state(readout),
          device.describe_state(readout)[:60])
    readout["token"]["expires_in_s"] = 20
    check("a short one reads in seconds", "20 秒" in device.describe_state(readout),
          device.describe_state(readout)[:60])


def test_the_old_minutes_only_form_is_gone() -> None:
    source = (ROOT / "device.py").read_text(encoding="utf-8")
    check("exp // 60 is no longer the renderer", "exp // 60" not in source,
          "the minutes-only arithmetic is still there")
    check("format_wait is used", "format_wait(exp)" in source, "not wired")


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
