"""The login poll must read both spellings and honour the envelope code.

Two defects verified in the code before the fix:

**The envelope code was ignored.** The poll accepted any 200 carrying an `accessToken` and never
looked at `code`. An answer like `{code: 12151, data: null}` is a REFUSAL with a 200 status —
accepting it hands the caller a login that was never signed in, and the account silently does not
work.

**Only one spelling was read.** The CN and global backends disagree on camelCase vs snake_case for
`authUrl`/`access_token`. Reading one makes the other backend's SUCCESS look like a failure, which
is the kind of bug that only shows up on the region nobody tested.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import login  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def test_the_accepted_codes_are_the_two_backends() -> None:
    check("0 is accepted (CN)", login.envelope_ok({"code": 0}) is True)
    check("200 is accepted (global)", login.envelope_ok({"code": 200}) is True)


def test_a_refusal_with_a_200_status_is_refused() -> None:
    """The case the old code accepted as a successful login."""
    for code in (12151, 1215, 1, 500, -1):
        check(f"code {code} is a refusal",
              login.envelope_ok({"code": code, "data": None}) is False, str(code))


def test_a_missing_code_is_accepted() -> None:
    """Some answers are bare data; inventing a failure would refuse a working backend."""
    check("no code key", login.envelope_ok({"data": {"accessToken": "t"}}) is True)
    check("empty object", login.envelope_ok({}) is True)


def test_a_non_numeric_code_is_a_refusal() -> None:
    check("a string code", login.envelope_ok({"code": "abc"}) is False,
          str(login.envelope_ok({"code": "abc"})))
    check("a numeric string is fine", login.envelope_ok({"code": "200"}) is True)


def test_malformed_payloads_do_not_raise() -> None:
    for payload in (None, [], "text", 0):
        try:
            login.envelope_ok(payload)
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"envelope_ok raised for {payload!r}: {exc}") from exc
    check("junk is tolerated", True)


def test_both_spellings_resolve() -> None:
    check("camel authUrl", login._either({"authUrl": "a"}, "authUrl", "auth_url") == "a")  # noqa: SLF001
    check("snake auth_url", login._either({"auth_url": "b"}, "authUrl", "auth_url") == "b")  # noqa: SLF001
    check("camel accessToken",
          login._either({"accessToken": "t"}, "accessToken", "access_token") == "t")  # noqa: SLF001
    check("snake access_token",
          login._either({"access_token": "u"}, "accessToken", "access_token") == "u")  # noqa: SLF001


def test_an_empty_value_falls_through_to_the_other_spelling() -> None:
    """A present-but-empty key must not shadow a real value under the other name."""
    check("empty camel, real snake",
          login._either({"authUrl": "", "auth_url": "real"}, "authUrl", "auth_url") == "real",
          str(login._either({"authUrl": "", "auth_url": "real"}, "authUrl", "auth_url")))


def test_both_spellings_are_absent() -> None:
    check("nothing", login._either({"other": 1}, "authUrl", "auth_url") is None)
    check("not a dict", login._either(None, "authUrl") is None)


def test_the_refusal_sentence_is_extracted() -> None:
    check("message", login.error_text({"message": "not yet"}) == "not yet")
    check("msg", login.error_text({"msg": "nope"}) == "nope")
    check("a code fallback",
          "12151" in login.error_text({"code": 12151}), login.error_text({"code": 12151}))
    check("empty when nothing",
          login.error_text({}) == "", repr(login.error_text({})))


def test_the_poll_consults_the_envelope() -> None:
    """Guards the wiring: helpers nobody calls change nothing."""
    source = (ROOT / "login.py").read_text(encoding="utf-8")
    check("the poll gates on the envelope", "envelope_ok(payload)" in source,
          "the poll reads no envelope")
    check("the poll accepts both spellings", "_either(data, \"accessToken\", \"access_token\")" in source,
          "only one spelling is read at the poll")
    check("the auth URL accepts both", '_either(data, "authUrl", "auth_url")' in source,
          "only one spelling is read for the URL")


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
