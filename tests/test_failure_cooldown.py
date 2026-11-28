"""A recorded failure must expire, or one probe benches an account for ever.

Verified defect: the recorded-probe branch of `_is_limited` returned True whenever the stored outcome
was `fail`, with no look at WHEN. The only escape was a later success replacing the record — which
cannot happen for an account the pool has stopped offering. So one refusal benched an otherwise
healthy account indefinitely, and the pool silently shrank to whichever accounts had never been
probed.

Two rules, both asserted here:

* a **stated** `retry_at` wins, because the upstream said when;
* with no statement, the default window applies — 900s, a floor rather than a guess.

A transport failure is still not a bench: it says nothing about the account (round 40).
"""

from __future__ import annotations

import contextlib
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402
import pool  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


@contextlib.contextmanager
def sandbox():
    directory = Path(tempfile.mkdtemp(prefix="wb-cooldown-"))
    # `pool.root` too: the legacy pool.json adoption reads it directly, so a test
    # that redirects only the region files still adopts the user's real settings.
    original = (pool.probes_path, pool.state_path, pool.hidden_path, pool.root)
    pool.root = lambda: directory
    pool.probes_path = lambda region=None: directory / f"pool-probes-{pool.normalize_region(region)}.json"
    pool.state_path = lambda region=None: directory / f"pool-{pool.normalize_region(region)}.json"
    pool.hidden_path = lambda region=None: directory / f"pool-hidden-{pool.normalize_region(region)}.json"
    try:
        yield directory
    finally:
        pool.probes_path, pool.state_path, pool.hidden_path, pool.root = original


def age(account_id: str, seconds: int) -> None:
    """Rewind a recorded failure by `seconds`."""
    document = pool.probes()
    if account_id in document:
        document[account_id]["at"] = int(time.time()) - seconds
        pool._store(pool.probes_path(), {"version": 1, "accounts": document})  # noqa: SLF001


def test_the_default_window_is_stated() -> None:
    check("900 seconds", pool.DEFAULT_FAILURE_COOLDOWN_SECONDS == 900,
          str(pool.DEFAULT_FAILURE_COOLDOWN_SECONDS))


def test_a_fresh_failure_benches() -> None:
    with sandbox():
        pool.record_probe("a", {"ok": False, "status": 429, "reason": "rate limited"})
        check("benched", pool._is_limited({"id": "a"}) is True)  # noqa: SLF001


def test_an_expired_failure_does_not_bench() -> None:
    """The defect: this stayed benched for ever."""
    with sandbox():
        pool.record_probe("b", {"ok": False, "status": 429, "reason": "rate limited"})
        age("b", pool.DEFAULT_FAILURE_COOLDOWN_SECONDS + 60)
        check("no longer benched", pool._is_limited({"id": "b"}) is False)  # noqa: SLF001


def test_a_stated_retry_time_still_benches() -> None:
    """An account with a stated future reset must stay out, whatever the default window says."""
    with sandbox():
        pool.record_probe("c", {"ok": False, "status": 429, "reason": "x",
                                "retry_at": int(time.time()) + 600})
        check("benched", pool._is_limited({"id": "c"}) is True)  # noqa: SLF001


def test_a_past_stated_retry_time_does_not_bench() -> None:
    with sandbox():
        pool.record_probe("d", {"ok": False, "status": 429, "reason": "x",
                                "retry_at": int(time.time()) - 60})
        check("not benched", pool._is_limited({"id": "d"}) is False)  # noqa: SLF001


def test_a_transport_failure_never_benches() -> None:
    """Round 40's distinction, still holding here."""
    with sandbox():
        pool.record_probe("e", {"ok": False, "status": 0, "reason": "timeout"})
        check("not benched", pool._is_limited({"id": "e"}) is False)  # noqa: SLF001


def test_a_success_does_not_bench() -> None:
    with sandbox():
        pool.record_probe("f", {"ok": True, "status": 200})
        check("not benched", pool._is_limited({"id": "f"}) is False)  # noqa: SLF001


def test_the_row_fields_still_win() -> None:
    """An explicit row field is not subject to the recorded-failure window."""
    with sandbox():
        check("rate_limited", pool._is_limited({"id": "g", "rate_limited": True}) is True)  # noqa: SLF001
        check("token invalid", pool._is_limited({"id": "g", "token_valid": False}) is True)  # noqa: SLF001


def test_the_helper_reads_both_spellings() -> None:
    check("retry_at", pool._failure_until({"retry_at": 100}) == 100.0,  # noqa: SLF001
          str(pool._failure_until({"retry_at": 100})))  # noqa: SLF001
    check("retryAt", pool._failure_until({"retryAt": 100}) == 100.0,  # noqa: SLF001
          str(pool._failure_until({"retryAt": 100})))  # noqa: SLF001
    check("no time at all", pool._failure_until({}) is None,  # noqa: SLF001
          str(pool._failure_until({})))  # noqa: SLF001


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
