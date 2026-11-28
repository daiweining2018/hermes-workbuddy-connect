"""One rescue per conversation, and the claim must not leak.

Two overflowed requests for the SAME conversation each fold history and each resend a full
request, so the upstream reads the conversation twice and one answer is discarded. The guard
makes the second request skip the rescue and fail with the upstream's own message: one request
lost instead of three.

Three properties, each with the failure it prevents:

* a second claim for the same conversation is refused while the first is held;
* a DIFFERENT conversation is not blocked — a global lock would serialise unrelated work;
* the claim expires, so a request that dies mid-rescue cannot block its conversation forever.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402
import shim  # noqa: E402
import context_rescue  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def reset() -> None:
    with context_rescue._in_flight_lock:  # noqa: SLF001 - the guard owns its own state
        context_rescue._claims.clear()  # noqa: SLF001
        context_rescue._in_flight.clear()  # noqa: SLF001


def test_a_second_claim_is_refused_while_held() -> None:
    reset()
    check("the first claim is taken", context_rescue.claim("conv-a") is True)
    check("the second is refused", context_rescue.claim("conv-a") is False)
    check("it shows as in flight", context_rescue.in_flight() == {"conv-a"},
          str(context_rescue.in_flight()))


def test_a_different_conversation_is_not_blocked() -> None:
    """A global lock would serialise unrelated rescues; the key must scope it."""
    reset()
    check("conv-a taken", context_rescue.claim("conv-a") is True)
    check("conv-b is independent", context_rescue.claim("conv-b") is True,
          "a different conversation must not be blocked")
    check("both in flight", context_rescue.in_flight() == {"conv-a", "conv-b"},
          str(context_rescue.in_flight()))


def test_release_frees_the_conversation() -> None:
    reset()
    context_rescue.claim("conv-a")
    context_rescue.release("conv-a")
    check("nothing in flight", context_rescue.in_flight() == set(), str(context_rescue.in_flight()))
    check("it can be claimed again", context_rescue.claim("conv-a") is True)


def test_release_is_safe_when_never_claimed() -> None:
    """`finally: release()` runs even when the claim was refused; it must not raise."""
    reset()
    for key in ("never-claimed", "", None):
        try:
            context_rescue.release(key)
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"release({key!r}) raised: {exc}") from exc
    check("a no-op release is harmless", context_rescue.in_flight() == set())


def test_an_empty_key_is_always_allowed() -> None:
    """No conversation identity means no deduplication — refusing would mean no rescue."""
    reset()
    check("empty key claims", context_rescue.claim("") is True)
    check("and again", context_rescue.claim("") is True)
    check("None claims", context_rescue.claim(None) is True)
    check("nothing recorded", context_rescue.in_flight() == set(), str(context_rescue.in_flight()))


def test_a_wedged_claim_expires() -> None:
    """Without expiry, one crashed request blocks its conversation for ever."""
    reset()
    check("taken", context_rescue.claim("conv-stuck") is True)
    with context_rescue._in_flight_lock:  # noqa: SLF001
        context_rescue._claims["conv-stuck"] = (  # noqa: SLF001
            time.monotonic() - context_rescue._CLAIM_TTL_SECONDS - 1)  # noqa: SLF001
    check("an expired claim is reclaimable", context_rescue.claim("conv-stuck") is True,
          "the TTL did not free a stale claim")
    check("still tracked once", context_rescue.in_flight() == {"conv-stuck"},
          str(context_rescue.in_flight()))


def test_the_shim_uses_the_guard_on_its_rescue_path() -> None:
    """Guards the wiring: a guard nobody calls is not a guard."""
    source = (ROOT / "shim.py").read_text(encoding="utf-8")
    check("the shim claims", "context_rescue.claim(" in source, "no claim call")
    check("the shim releases", "context_rescue.release(" in source, "no release call")
    check("a skipped rescue is reported", "rescue_skipped" in source, "no report field")
    # The release must be in a `finally`, or an exception leaks the claim.
    claim_at = source.index("context_rescue.claim(")
    release_at = source.index("context_rescue.release(")
    between = source[claim_at:release_at]
    check("release is in a finally", "finally:" in between, "release is not in a finally block")


def main() -> int:
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    reset()
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
