"""The video tool must check its arguments, not coerce them quietly.

Two verified defects in the old handler:

* `seconds=int(args.get("seconds") or DEFAULT)` — a caller sending `"abc"` got a ValueError about
  a literal rather than about which argument was wrong, and `"12"` was accepted while the schema
  said integer;
* `enable_audio=bool(args.get("enable_audio", True))` — **the string `"false"` is truthy**, so a
  caller asking for no audio got audio. That silent inversion is the worst of the two: the answer
  is wrong with no sign that anything failed.

An unknown key is now named rather than ignored, because a silently dropped option reads as "the
option did nothing".
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def load_plugin():
    spec = importlib.util.spec_from_file_location("wb_video_under_test", ROOT / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_seconds_accepts_the_real_types() -> None:
    plugin = load_plugin()
    check("an int", plugin._video_seconds(12) == 12)  # noqa: SLF001
    check("a numeric string", plugin._video_seconds("12") == 12)  # noqa: SLF001
    check("a whole float", plugin._video_seconds(12.0) == 12)  # noqa: SLF001


def test_seconds_rejects_junk_by_name() -> None:
    plugin = load_plugin()
    for value in ("abc", "12abc", 0, -3, 12.5, True):
        try:
            plugin._video_seconds(value)  # noqa: SLF001
        except ValueError as exc:
            check(f"{value!r} names the argument", "seconds" in str(exc), str(exc))
        else:
            raise AssertionError(f"{value!r} was accepted")


def test_audio_false_is_false() -> None:
    """The inversion bug: `bool("false")` is True."""
    plugin = load_plugin()
    check("the string false", plugin._video_bool("false", default=True) is False)  # noqa: SLF001
    check("the string False", plugin._video_bool("False", default=True) is False)  # noqa: SLF001
    check("zero", plugin._video_bool(0, default=True) is False)  # noqa: SLF001
    check("no", plugin._video_bool("no", default=True) is False)  # noqa: SLF001
    check("off", plugin._video_bool("off", default=True) is False)  # noqa: SLF001


def test_audio_true_is_true() -> None:
    plugin = load_plugin()
    for value in (True, "true", "1", "yes", "on", 1):
        check(f"{value!r} is true", plugin._video_bool(value, default=False) is True)  # noqa: SLF001


def test_audio_defaults_when_absent() -> None:
    plugin = load_plugin()
    check("None takes the default", plugin._video_bool(None, default=True) is True)  # noqa: SLF001
    check("None takes False too", plugin._video_bool(None, default=False) is False)  # noqa: SLF001


def test_audio_rejects_a_non_boolean_string() -> None:
    plugin = load_plugin()
    try:
        plugin._video_bool("maybe", default=True)  # noqa: SLF001
    except ValueError as exc:
        check("it names the argument", "enable_audio" in str(exc), str(exc))
    else:
        raise AssertionError("'maybe' was accepted as a boolean")


def test_an_unknown_key_is_named() -> None:
    plugin = load_plugin()
    check("a bogus key is reported",
          plugin._clean_video_args({"prompt": "x", "bogus": 1}) == "bogus",  # noqa: SLF001
          str(plugin._clean_video_args({"prompt": "x", "bogus": 1})))  # noqa: SLF001
    check("a clean call passes",
          plugin._clean_video_args({"prompt": "x", "seconds": 5}) is None)  # noqa: SLF001


def test_the_schema_declares_the_new_parameter() -> None:
    plugin = load_plugin()
    properties = plugin._VIDEO_SCHEMA["parameters"]["properties"]  # noqa: SLF001
    check("negative_prompt is declared", "negative_prompt" in properties, str(sorted(properties)))
    check("the object is closed",
          plugin._VIDEO_SCHEMA["parameters"].get("additionalProperties") is False,  # noqa: SLF001
          str(plugin._VIDEO_SCHEMA["parameters"].get("additionalProperties")))  # noqa: SLF001


def test_the_handler_rejects_before_calling_upstream() -> None:
    """A bad argument must not reach the network: a submission costs credits."""
    plugin = load_plugin()
    answer = plugin.handle_video({"prompt": "x", "seconds": "abc"})
    check("it answers with the problem", "参数" in answer or "seconds" in answer, answer[:80])
    # An unknown key is refused the same way.
    unknown = plugin.handle_video({"prompt": "x", "nope": 1})
    check("the unknown key is named", "nope" in unknown, unknown[:80])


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
