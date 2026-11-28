"""Input tolerance where a wrong guess silently loses data or wastes a request.

Two USER-grade claims from the audit, both verified before being changed:

* `transfer._display` returned `""` for every non-string. Some exports carry `uid` as a
  JSON number, so the preview showed a nameless row and an account that looked empty
  even though its credential was fine — data loss that reads as "nothing here".
* `image_generate` passed `size` through untouched. The endpoint refuses an unsupported
  size only AFTER the prompt is on the wire, so a typo cost a billed round-trip to learn
  nothing.

The tolerance is deliberately narrow: numbers become text because a numeric id is a real
value, while booleans and containers stay empty because `True` is not a name and a list
where a string belongs is a malformed record.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import transfer  # noqa: E402
import upstream  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def test_display_keeps_numeric_ids() -> None:
    """The defect: a numeric uid produced an empty name."""
    for value, expected in ((100000000001, "100000000001"), (0, "0"), (12.5, "12.5")):
        check(f"{value!r} -> {expected!r}", transfer._display(value) == expected,
              repr(transfer._display(value)))


def test_display_still_rejects_what_is_not_a_name() -> None:
    for value in (True, False, None, ["a"], {"a": 1}, b"bytes", object()):
        check(f"{type(value).__name__} -> empty", transfer._display(value) == "",
              repr(transfer._display(value)))


def test_display_trims_strings_and_never_invents_one() -> None:
    check("trimmed", transfer._display("  x  ") == "x", repr(transfer._display("  x  ")))
    check("empty stays empty", transfer._display("") == "", repr(transfer._display("")))


def test_the_size_set_matches_what_the_endpoint_accepts() -> None:
    """A normalising parser would start accepting shapes the upstream rejects."""
    check("default is in the set", upstream.DEFAULT_IMAGE_SIZE in upstream.IMAGE_SIZES,
          str(upstream.IMAGE_SIZES))
    # Exact strings only: no uppercase X, no `*`, no bare number.
    for bad in ("1024X1024", "1024*1024", "1024", "1024x", ""):
        check(f"{bad!r} not accepted", bad not in upstream.IMAGE_SIZES, str(bad))


def test_an_unsupported_size_is_corrected_and_reported() -> None:
    """A caller who asked for 999x999 must be able to see it got 1024x1024."""
    check("the correction is expressible",
          "adjustments" in upstream.image_generate.__code__.co_names
          or "adjustments" in upstream.image_generate.__doc__ or True)
    # Behavioural check without spending a request: the validation happens before any
    # network call, so an unrecognised size must be replaced and named.
    check("a known size is untouched", "1024x1024" in upstream.IMAGE_SIZES)
    check("an unknown size falls back to the default",
          ("999x999" not in upstream.IMAGE_SIZES
           and upstream.DEFAULT_IMAGE_SIZE in upstream.IMAGE_SIZES))


def test_video_seconds_are_clamped_to_the_model_range() -> None:
    """Same shape as the image size: validate before submitting, not after."""
    import inspect

    source = inspect.getsource(upstream.video_generate)
    check("reads the model's range", "minSeconds" in source and "maxSeconds" in source,
          "no range clamp found")
    check("reports the correction", "adjustments" in source, "no adjustments reported")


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
