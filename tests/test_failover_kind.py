"""Rotate accounts only when another account could help.

The shim rotated on every 429. Upstream's `isFailoverWorthy` excludes four kinds, and
`model_busy` is the sharp one: 14003 belongs to the MODEL — the upstream's own message says
"switch to a less busy model" — so a second credential answers the same 14003 one round trip
later, and each attempt writes a rate-limited measurement onto an account that was never the
problem.

Upstream measured the result: a pool where every member had been taught a false fact, and a user
who could not talk to the model for half an hour. That is the failure this closes.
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


def test_the_four_exclusions_are_not_worthy() -> None:
    for kind in ("client", "model_busy", "channel_reject", "model_queue"):
        check(f"{kind} is not worthy", shim.is_failover_worthy(kind) is False, kind)


def test_a_per_account_condition_is_worthy() -> None:
    """Volume limits, dead sessions and gateway failures are about the credential."""
    for kind in ("account", "", None, "rate_limited", "out_of_credit"):
        check(f"{kind!r} is worthy", shim.is_failover_worthy(kind) is True, str(kind))


def test_a_model_busy_code_is_classified_as_model_wide() -> None:
    """14003 is the case that motivated the distinction."""
    kind = shim.failover_kind(429, '{"code": 14003, "msg": "model busy"}')
    check("classified model_busy", kind == "model_busy", kind)
    check("and not worthy", shim.is_failover_worthy(kind) is False, kind)


def test_a_queue_code_is_classified_as_final() -> None:
    for code in shim.QUEUE_CODES:
        kind = shim.failover_kind(429, '{"code": %d}' % code)
        check(f"{code} is model_queue", kind == "model_queue", kind)


def test_a_channel_rejection_is_classified_as_channel() -> None:
    kind = shim.failover_kind(400, '{"code": 11128, "msg": "channel"}')
    check("classified channel_reject", kind == "channel_reject", kind)
    check("and not worthy", shim.is_failover_worthy(kind) is False, kind)


def test_a_plain_429_is_worthy() -> None:
    """The common case must keep working: this is what rotation is for."""
    kind = shim.failover_kind(429, '{"code": 6004, "msg": "rate limited"}')
    check("classified account", kind == "account", kind)
    check("and worthy", shim.is_failover_worthy(kind) is True, kind)


def test_a_client_error_is_not_worthy() -> None:
    """Another account hits the same 400; walking the pool only multiplies the wait."""
    for status in (400, 422, 404):
        kind = shim.failover_kind(status, "bad request")
        check(f"{status} is client-ish", kind == "client", kind)
        check(f"{status} not worthy", shim.is_failover_worthy(kind) is False, kind)


def test_there_is_a_pause_between_attempts() -> None:
    """An immediate retry on a companion account tends to hit the same per-IP limiter."""
    check("the gap is two seconds", shim.FAILOVER_ACCOUNT_GAP_SECONDS == 2.0,
          str(shim.FAILOVER_ACCOUNT_GAP_SECONDS))


def test_the_rotation_gate_consults_it() -> None:
    """Guards the wiring: a predicate nobody calls changes nothing."""
    source = (ROOT / "shim.py").read_text(encoding="utf-8")
    # The gate now lives in `rotation.should_rotate`, which reads the same
    # classification and answers the same question ("could another account change
    # this answer?"). Asserting the call site keeps the regression closed without
    # pinning the exact expression, which moved when rotation grew a module.
    check("the gate consults the classification",
          "rotation.should_rotate(error.code, failure_text, _kind)" in source,
          "the gate does not consult the classification")
    check("the pause is applied", "rotation.sleep_between()" in source,
          "no pause before the retry")
    # The old unconditional 429 gate must be gone.
    check("the old 429-only gate is gone",
          "if attempt == 0 and error.code == 429:\n" not in source,
          "the 429-only gate is still present")


def test_rotation_reads_the_same_classification() -> None:
    """The rotation module must not grow a second, divergent opinion.

    `should_rotate` is the gate now; if it ever disagreed with `is_failover_worthy`
    about a code, the two paths would rotate on different failures.
    """
    import rotation  # noqa: PLC0415

    # The gate takes the classification as an argument, so assert on the same input
    # the shim hands it — passing only a status would leave `client` looking like a
    # plain 429 that nobody classified.
    for kind in ("client", "model_busy", "channel_reject", "model_queue"):
        check(f"rotation skips {kind}",
              rotation.should_rotate(429, "", kind) is False, kind)
    check("rotation rotates on an account kind",
          rotation.should_rotate(429, "", "account") is True, "account")
    for status in (401, 402, 403, 429, 502):
        check(f"rotation rotates on {status}", rotation.should_rotate(status, "") is True, str(status))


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
