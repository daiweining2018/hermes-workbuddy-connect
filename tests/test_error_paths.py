"""Error-path completeness: a bad upstream answer must produce words, not a traceback.

Every call to the vendor can come back as something other than the JSON we expect — an
HTML error page from a proxy, a truncated body, a 200 with an empty string, a 5xx with
text, a redirect. The plugin's whole job is to make those legible: the user sees a
sentence they can act on, and the log records enough to diagnose it.

This drives the real error-handling helpers with the shapes that actually appear,
rather than trusting that every `except` is placed correctly. It asserts the property
that matters — no exception escapes, and the answer names the problem — not the
specific wording.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402
import shim  # noqa: E402


#: The three helpers live in `shim` (they translate what the shim forwards), not in
#: `upstream`. Aliased here so the test reads as one concern: error legibility.
describe_failure = shim.describe_failure
is_oversized_request = shim.is_oversized_request
queue_message = shim.queue_message

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


#: Bodies that real gateways return when something is wrong upstream.
BAD_BODIES = [
    ("html_error_page", "<html><body><h1>502 Bad Gateway</h1></body></html>"),
    ("empty", ""),
    ("whitespace", "   \n\t "),
    ("truncated_json", '{"code": 429, "msg": "rate lim'),
    ("json_array", "[1, 2, 3]"),
    ("json_string", '"just a string"'),
    ("json_null", "null"),
    ("nested_unknown", '{"error": {"nested": {"deep": true}}}'),
    ("plain_text", "Service Unavailable"),
    ("huge_line", "x" * 20000),
]


def test_describe_failure_always_answers() -> None:
    """The one function every failed forward goes through must never raise."""
    for label, body in BAD_BODIES:
        for status in (400, 401, 403, 429, 500, 502, 503):
            try:
                detail = describe_failure(status, body.encode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                raise AssertionError(f"{label}/{status} raised {type(exc).__name__}: {exc}") from exc
            if not isinstance(detail, dict):
                raise AssertionError(f"{label}/{status}: not a dict")
            if "status" not in detail:
                raise AssertionError(f"{label}/{status}: no status key")
            # There must be something a user can read: either the upstream's words
            # or our own sentence. Silence is the failure this test exists for.
            readable = (detail.get("upstream") or "") + (detail.get("friendly") or "")
            if not readable.strip():
                raise AssertionError(f"{label}/{status}: no readable text: {detail}")


def test_describe_failure_truncates_without_losing_the_code() -> None:
    """A 20 KB body must not be echoed whole, and its code must survive."""
    detail = describe_failure(429, ('{"code": 14003, "msg": "' + "x" * 19000 + '"}').encode())
    check("code parsed", detail.get("code") == 14003, str(detail.get("code")))
    echoed = detail.get("upstream") or ""
    check("body is truncated", len(echoed) <= 400, str(len(echoed)))
    check("readable text present", bool(echoed.strip()), str(echoed[:40]))


def test_a_queue_code_becomes_a_sentence() -> None:
    """The three queue codes have their own wording; losing it loses the advice."""
    for code in list(__import__("shim").QUEUE_CODES)[:3]:
        detail = describe_failure(429, ('{"code": %d, "position": 3, "size": 12}' % code).encode())
        check(f"code {code} has a sentence", bool(detail.get("friendly")),
              str(detail.get("friendly")))


def test_busy_and_credit_and_oversize_are_recognised() -> None:
    """The categories the card renders differently must stay distinguishable."""
    oversized = describe_failure(422, b'{"msg": "request body too long"}')
    check("oversize flagged", oversized.get("long_session") is True, str(oversized))

    ordinary = describe_failure(400, b'{"msg": "bad parameter"}')
    check("ordinary 400 is not oversize", ordinary.get("long_session") is False, str(ordinary))

    # A 429 must keep its own explanation rather than being labelled a long session.
    rate = describe_failure(429, b'{"code": 14003, "msg": "rate limited"}')
    check("429 is not a long session", rate.get("long_session") is False, str(rate))


def test_body_shape_helpers_survive_junk() -> None:
    """Nested helpers are called on unvalidated input; none may raise."""
    for label, body in BAD_BODIES:
        try:
            queue_message(-1, body)
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"queue_message raised on {label}: {exc}") from exc
        try:
            is_oversized_request(429, body)
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"is_oversized_request raised on {label}: {exc}") from exc


def test_queue_message_tolerates_missing_placeholders() -> None:
    """A queue body without position/size must still produce a sentence."""
    import shim

    code = next(iter(shim.QUEUE_CODES))
    text = queue_message(code, {})
    check("sentence produced", bool(text and text.strip()), str(text))
    check("no raw braces leaked", "{" not in text, text)


def test_is_oversized_does_not_fire_on_unrelated_text() -> None:
    """Over-eager matching would relabel every 429 as a long session."""
    for text in ("rate limit exceeded", "invalid api key", "model busy", ""):
        check(f"not oversized: {text[:20]!r}",
              is_oversized_request(429, text) is False, text)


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
