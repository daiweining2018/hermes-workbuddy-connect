"""Secrets must not reach a client, a log, or a screenshot.

Nothing in this plugin masked a token. Error text is the usual leak path: an upstream 400 that
echoes the request URL, or a login step that includes the query string, carries
`refresh_token=...` straight into the browser and into the panel.

Redaction is by KEY NAME for the query part rather than by value shape: a token can be short or
unusual, and guessing from the value would either miss it or mangle a harmless word. A JWT is
recognisable by shape, so that one is matched on shape.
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


def test_a_jwt_is_removed() -> None:
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghij"
    out = shim.safe_message(f"token {jwt} rejected")
    check("the jwt is gone", jwt not in out, out)
    check("a marker remains", "<jwt>" in out, out)
    check("the prose survives", "rejected" in out, out)


def test_secret_query_values_are_masked() -> None:
    cases = {
        "https://h/p?code=SECRET": "code",
        "https://h/p?refresh_token=SECRET": "refresh_token",
        "https://h/p?access_token=SECRET": "access_token",
        "https://h/p?id_token=SECRET": "id_token",
        "https://h/p?token=SECRET": "token",
        "https://h/p&client_secret=SECRET": "client_secret",
    }
    for text, key in cases.items():
        out = shim.safe_message(text)
        check(f"{key} is masked", "SECRET" not in out, out)
        check(f"{key} keeps its name", key in out, out)


def test_a_harmless_query_value_is_kept() -> None:
    """Masking everything would make the message useless for diagnosis."""
    out = shim.safe_message("https://h/p?state=xyz&region=cn")
    check("state survives", "xyz" in out, out)
    check("region survives", "cn" in out, out)


def test_plain_text_is_untouched() -> None:
    for text in ("the model is busy, try again", "HTTP 429 被限流", "no query here"):
        check(f"{text[:18]!r} unchanged", shim.safe_message(text) == text,
              shim.safe_message(text))


def test_truncation_happens_after_redaction() -> None:
    """A cut must not hide a secret that started before it and ended after it.

    The redaction runs FIRST, so a 500-character token becomes `<redacted>` and the result is
    short enough that no truncation is needed. That is the correct outcome — the assertion is
    that no part of the secret survives, whichever pass ends up applying.
    """
    secret = "refresh_token=" + "A" * 500
    out = shim.safe_message(f"see {secret} now", limit=60)
    check("no secret survives", "A" * 20 not in out, out[:80])
    check("the key name is kept for diagnosis", "refresh_token" in out, out[:80])


def test_a_long_message_is_still_truncated() -> None:
    """Truncation must still work when the text is long AND has no secret in it."""
    out = shim.safe_message("word " * 200, limit=60)
    check("it is truncated", out.endswith("…"), out[-8:])
    check("it respects the limit", len(out) <= 61, str(len(out)))


def test_empty_input_is_safe() -> None:
    check("empty string", shim.safe_message("") == "", "not empty")
    check("None", shim.safe_message(None) == "", "not empty")
    check("zero", shim.safe_message(0) == "", str(shim.safe_message(0)))


def test_the_error_paths_use_it() -> None:
    """Guards the wiring: a redactor nobody calls protects nothing."""
    source = (ROOT / "shim.py").read_text(encoding="utf-8")
    # Both error bodies that carry a message must go through it.
    check("the 401 body is redacted",
          'self._json(401, {"error": {"message": safe_message(message)}})' in source,
          "the 401 message is raw")
    check("the upstream-error body is redacted",
          '{"error": {"message": safe_message(message), "code"' in source,
          "the upstream error message is raw")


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
