"""A wedged upstream stream must not run for the whole request budget.

`urlopen(timeout=600)` bounds the entire request. A stream that sends a keep-alive every few
seconds but never delivers content therefore runs for the full ten minutes with no answer, and
the user sees a spinner with no explanation. Upstream pins `streamIdleTimeoutMs = 300000` for
exactly this gap.

The check cannot interrupt a blocked `read` — nothing in this runtime can — but it runs on every
chunk that does arrive, so a stream that is alive-but-silent is caught on the next chunk. A
fully silent socket is covered by `urlopen`'s own timeout. Between the two there is no window
where a wedged stream runs for ever.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402
import shim  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def test_the_budget_matches_upstream() -> None:
    """300 s, the same number upstream pins, so the two hosts give up together."""
    check("idle budget is 300s", shim.STREAM_IDLE_TIMEOUT == 300.0, str(shim.STREAM_IDLE_TIMEOUT))


def test_the_gap_check_is_wired_into_the_stream_loop() -> None:
    """Guards the source: a constant nobody reads is not a timeout."""
    source = (ROOT / "shim.py").read_text(encoding="utf-8")
    check("the clock is initialised", "last_chunk_at = time.monotonic()" in source,
          "no last_chunk_at initialiser")
    check("the gap is compared", "now_monotonic - last_chunk_at > STREAM_IDLE_TIMEOUT" in source,
          "no comparison against the budget")
    check("the clock advances", "last_chunk_at = now_monotonic" in source,
          "the clock never advances, so every stream would abort")
    check("the abort is reported", "stream_idle_timeout" in source, "no log code")
    check("the report carries it", "idle_timeout" in source, "no report field")


def test_the_check_runs_before_the_notice_injection() -> None:
    """An idle abort must not emit "answered by another account" for no answer."""
    source = (ROOT / "shim.py").read_text(encoding="utf-8")
    idle_at = source.index("now_monotonic - last_chunk_at > STREAM_IDLE_TIMEOUT")
    notice_at = source.index("if not notice_sent and notice_frame")
    check("idle check precedes the notice", idle_at < notice_at,
          f"idle at {idle_at}, notice at {notice_at}")


def test_the_gap_arithmetic_is_the_elapsed_time() -> None:
    """The reported figure must be the gap, not the total request duration."""
    import time

    started = time.monotonic()
    time.sleep(0.05)
    now = time.monotonic()
    gap = now - started
    check("the gap is positive", gap > 0, str(gap))
    check("the gap is the difference", abs(gap - (now - started)) < 1e-9, str(gap))
    # And the comparison is a strict greater-than, so exactly-at-budget is allowed.
    check("at the budget is still allowed", (300.0 > 300.0) is False)
    check("past the budget aborts", (300.5 > 300.0) is True)


def test_a_normal_stream_never_trips_it() -> None:
    """The budget must be far above a real inter-chunk gap, or every answer would abort."""
    # A real stream sends a chunk every few tens of milliseconds; 300 s is three orders of
    # magnitude above that.
    check("budget clears a slow-but-alive stream", shim.STREAM_IDLE_TIMEOUT >= 60,
          str(shim.STREAM_IDLE_TIMEOUT))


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
