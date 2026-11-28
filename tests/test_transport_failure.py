"""A network blip must not bench a healthy account.

`record_probe` learns from real requests, so its failures feed `_is_limited` and the pool stops
offering an account that just refused. That is right for a refusal and wrong for a transport
failure: `status == 0` or a timeout says OUR connection failed, not that the account is bad.
Treating them alike drops a healthy account from the pool for the whole cooldown on the strength
of one blip, which is upstream's `isTransportFailure` distinction.

The two cases must stay distinguishable in both directions — a real refusal still benches.
"""

from __future__ import annotations

import contextlib
import sys
import tempfile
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
    directory = Path(tempfile.mkdtemp(prefix="wb-transport-"))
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


def test_a_transport_failure_is_recognised() -> None:
    for label, result, expected in (
        ("status 0", {"status": 0}, True),
        ("no status", {"ok": False}, True),
        ("timeout", {"status": 429, "reason": "connection timed out"}, True),
        ("unreachable", {"status": 0, "error": "host unreachable"}, True),
        ("real 429", {"status": 429, "reason": "rate limited"}, False),
        ("real 400", {"status": 400, "reason": "bad request"}, False),
        ("a success", {"ok": True, "status": 200}, False),
        ("not a dict", None, False),
    ):
        check(f"{label} -> {expected}", pool.is_transport_failure(result) is expected,
              str(result))


def test_a_transport_failure_does_not_bench_the_account() -> None:
    with sandbox():
        pool.record_probe("acct_net", {"ok": False, "status": 0, "reason": "connection refused"})
        recorded = pool.probes().get("acct_net") or {}
        check("the record is flagged", recorded.get("transport") is True, str(recorded))
        check("the account stays usable", pool._is_limited({"id": "acct_net"}) is False,
              str(recorded))


def test_a_real_refusal_still_benches_the_account() -> None:
    """The distinction must not weaken the feature it exists beside."""
    with sandbox():
        pool.record_probe("acct_real", {"ok": False, "status": 429, "reason": "rate limited"})
        recorded = pool.probes().get("acct_real") or {}
        check("not flagged as transport", recorded.get("transport") is False, str(recorded))
        check("the account is benched", pool._is_limited({"id": "acct_real"}) is True,
              str(recorded))


def test_a_success_benches_nothing() -> None:
    with sandbox():
        pool.record_probe("acct_ok", {"ok": True, "status": 200})
        check("a success is not limited", pool._is_limited({"id": "acct_ok"}) is False)


def test_row_fields_still_take_precedence() -> None:
    """The recorded probe must not override what the row itself states."""
    with sandbox():
        pool.record_probe("acct_row", {"ok": False, "status": 0})  # transport, not a bench
        check("an explicit rate_limited still benches",
              pool._is_limited({"id": "acct_row", "rate_limited": True}) is True)
        check("an invalid state still benches",
              pool._is_limited({"id": "acct_row", "status": "expired"}) is True)


def test_the_source_keeps_the_distinction() -> None:
    """Guards the wiring: the flag must be written AND read."""
    source = (ROOT / "pool.py").read_text(encoding="utf-8")
    check("the helper exists", "def is_transport_failure(" in source, "no helper")
    check("the flag is stored", '"transport": transport' in source, "flag not stored")
    check("it is read when benching", 'recorded.get("transport")' in source,
          "the flag is never consulted")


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
