"""Markup debris must not reach the reader as prose.

Verified defect before the fix: `remove_tool_call_markup('text </|DSML| calls>')` returned the
string unchanged, so a model emitting a stray closer showed it to the user verbatim. `</calls>`
and `</invoke>` were already handled — the gap only appeared for the qualified spelling, which is
why it survived.

Two passes, matching upstream's `stripLoneClosers` and `dropUnfinishedMarkerTail`:

* a **lone closer** closed nothing, so it is debris in every spelling;
* an **unterminated opener at the very end** is a truncated marker, not text.

The second pass is where over-cleaning is the risk: the same characters mid-sentence may be a
deliberate mention. It only fires at the end, and only for a prefix long enough not to match
ordinary words.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402
import dsml  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def test_a_lone_qualified_closer_is_removed() -> None:
    """The exact case that leaked."""
    for text in ("text </|DSML| calls>", "text </|DSML| invoke>", "answer </|DSML| tool_calls>"):
        result = dsml.remove_tool_call_markup(text)
        check(f"{text[:22]!r} is cleaned", "</" not in result and "DSML" not in result, result)


def test_a_plain_lone_closer_is_removed() -> None:
    for text in ("text </calls>", "text </invoke>", "text </tool_calls>"):
        result = dsml.remove_tool_call_markup(text)
        check(f"{text[:18]!r} is cleaned", "</" not in result, result)


def test_an_unterminated_tail_is_removed() -> None:
    result = dsml.remove_tool_call_markup("text <|DSML| invo")
    check("the tail is gone", "invo" not in result, result)
    check("the prose survives", "text" in result, result)


def test_a_short_fragment_is_not_eaten() -> None:
    """Two letters are not enough to be sure it was a marker, so it is left alone."""
    result = dsml.remove_tool_call_markup("text <|DSML| in")
    check("the fragment survives", "in" in result and "DSML" in result, result)


def test_ordinary_prose_is_untouched() -> None:
    """The words are English; deleting them would be worse than the debris."""
    for text in ("the invoke call failed", "a tool for calls", "the parameter is wrong",
                 "plain answer", "line one\nline two"):
        check(f"{text[:20]!r} unchanged", dsml.remove_tool_call_markup(text) == text,
              dsml.remove_tool_call_markup(text))


def test_empty_input_is_safe() -> None:
    check("empty", dsml.remove_tool_call_markup("") == "", "not empty")
    check("whitespace", dsml.remove_tool_call_markup("   ").strip() == "", "not stripped")


def test_a_real_block_is_still_removed_whole() -> None:
    """The cleanup must not break the block walker it now runs after.

    The parsed form is `<tool_calls><invoke ...>` — no `|DSML|` prefix. The qualified spellings
    elsewhere in this file are the MALFORMED output the debris passes exist for.
    """
    block = ('<tool_calls><invoke name="workbuddy_status">'
             '</invoke></tool_calls>\nThe answer.')
    result = dsml.remove_tool_call_markup(block)
    check("the block is gone", "invoke" not in result, result)
    check("the answer remains", "The answer" in result, result)


def test_a_qualified_opener_is_treated_as_debris() -> None:
    """`<|DSML| invoke ...>` is not the parsed form, so it must not survive as visible text."""
    result = dsml.remove_tool_call_markup('<|DSML| invoke name="x">\nThe answer.')
    check("the qualified opener is gone", "DSML" not in result, result)
    check("the answer remains", "The answer" in result, result)


def test_the_helpers_are_exposed_and_ordered() -> None:
    check("strip_lone_closers exists", hasattr(dsml, "strip_lone_closers"), "missing")
    check("drop_unfinished_marker_tail exists", hasattr(dsml, "drop_unfinished_marker_tail"),
          "missing")
    check("clean_markup_debris exists", hasattr(dsml, "clean_markup_debris"), "missing")
    # Order matters: dropping the tail first can expose a lone closer at the new end.
    check("the combined helper runs both",
          dsml.clean_markup_debris("x </calls>") == "x",
          dsml.clean_markup_debris("x </calls>"))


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
