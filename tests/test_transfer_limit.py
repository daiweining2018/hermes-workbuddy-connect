"""The transfer route must refuse an oversized export before parsing it.

`/transfer/import` took any `"text"` and parsed it. Upstream names TRANSFER_BODY_LIMIT
(64 MiB) for the same route; without a bound the body is read, parsed and only then found
unusable, so a single oversized request allocates whatever it wants.

64 MiB is four orders of magnitude above a real export (kilobytes), so the limit cannot get in
the way of legitimate use — it only stops the unbounded case.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))
import plugin_api  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def test_the_limit_is_the_documented_size() -> None:
    check("64 MiB", plugin_api.TRANSFER_BODY_LIMIT == 64 * 1024 * 1024,
          str(plugin_api.TRANSFER_BODY_LIMIT))
    # Far above a real export, so it cannot reject legitimate use.
    check("clears a real export by orders of magnitude",
          plugin_api.TRANSFER_BODY_LIMIT > 1024 * 1024, str(plugin_api.TRANSFER_BODY_LIMIT))


def test_an_oversized_body_is_refused_with_413() -> None:
    oversized = "x" * (plugin_api.TRANSFER_BODY_LIMIT + 1)
    try:
        asyncio.run(plugin_api.transfer_import({"text": oversized}))
    except plugin_api.HTTPException as exc:
        check("status is 413", exc.status_code == 413, str(exc.status_code))
        # The figure must be in the message: "too large" without a number leaves the user
        # guessing whether a retry of the same file could work.
        check("the message names the limit", str(plugin_api.TRANSFER_BODY_LIMIT) in str(exc.detail),
              str(exc.detail)[:80])
    else:
        raise AssertionError("an oversized body was accepted")


def test_a_small_body_still_reaches_the_parser() -> None:
    """The guard must not shadow the real validation."""
    result = asyncio.run(plugin_api.transfer_import({"text": "not a valid export"}))
    check("it is a normal failure, not a 413",
          result.get("ok") is False, str(result)[:80])
    check("the parser produced the reason", bool(result.get("error")), str(result.get("error"))[:60])


def test_an_empty_body_is_not_a_limit_error() -> None:
    result = asyncio.run(plugin_api.transfer_import({}))
    check("empty is handled by the parser", isinstance(result, dict), str(type(result)))


def test_the_guard_runs_before_the_parse() -> None:
    """Guards placement: checking after parsing would defeat the point."""
    source = (ROOT / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
    guard_at = source.index("if len(text) > TRANSFER_BODY_LIMIT")
    parse_at = source.index("transfer.import_text", guard_at)
    check("the guard precedes the import", guard_at < parse_at,
          f"guard {guard_at}, parse {parse_at}")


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
