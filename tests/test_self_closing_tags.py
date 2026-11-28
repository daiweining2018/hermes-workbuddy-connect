"""A self-closing tag opens no scope, so it must not count as a nesting level.

Verified defect before the fix: `<tool_calls><invoke name="a"/><invoke name="b"></invoke></tool_calls>`
left `find_matching_tool_markup_close` returning `(None, False)` — the closer was never found, because
the self-closing child had already added a level the closing tag could not take back.

Why that matters even when the text happened to be cleaned anyway: the block walker falls back to
`sent += len(tag)` for an unmatched open tag, which keeps the OPENING markup in the reply and drops
only the rest. A model that emits one self-closing call leaked `<tool_calls><invoke name="a"/>` as
text.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import dsml  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def matches(text: str) -> bool:
    tag, found = dsml.find_tool_markup_tag_outside_ignored(text, 0)
    if not found:
        return False
    _close, closed = dsml.find_matching_tool_markup_close(text, tag)
    return closed


def test_a_self_closing_child_still_closes() -> None:
    """The defect: the depth went one too high and the closer was never found."""
    text = '<tool_calls><invoke name="a"/><invoke name="b"></invoke></tool_calls>'
    check("the block matches", matches(text), "no closer found")


def test_a_normal_child_closes() -> None:
    """The case that already worked must keep working."""
    text = '<tool_calls><invoke name="a"></invoke></tool_calls>'
    check("the block matches", matches(text), "no closer found")


def test_only_a_self_closing_child() -> None:
    text = '<tool_calls><invoke name="a"/></tool_calls>'
    check("the block matches", matches(text), "no closer found")


def test_a_mixed_order_closes() -> None:
    text = '<tool_calls><invoke name="x"></invoke><invoke name="y"/></tool_calls>'
    check("the block matches", matches(text), "no closer found")


def test_several_self_closing_children_close() -> None:
    text = ('<tool_calls><invoke name="a"/><invoke name="b"/><invoke name="c"/>'
            '</tool_calls>')
    check("three self-closing children", matches(text), "no closer found")


def test_a_nested_block_still_closes() -> None:
    """A block inside a block must still be read as nested, not as a sibling."""
    text = ('<tool_calls><invoke name="a"><parameter name="p">v</parameter></invoke>'
            '</tool_calls>')
    check("the outer block matches", matches(text), "no closer found")


def test_nothing_leaks_as_text() -> None:
    for text in ('<tool_calls><invoke name="a"/></tool_calls> tail',
                 '<tool_calls><invoke name="a"/><invoke name="b"></invoke></tool_calls> tail'):
        cleaned = dsml.remove_tool_call_markup(text)
        check(f"{text[:34]!r} is clean", "invoke" not in cleaned, cleaned)
        check(f"{text[:34]!r} keeps the prose", "tail" in cleaned, cleaned)


def test_an_unclosed_block_is_still_unmatched() -> None:
    """The fix must not make an actually-unclosed block look closed."""
    text = '<tool_calls><invoke name="a"/>'
    check("no closer is found", matches(text) is False, "an unclosed block matched")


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
