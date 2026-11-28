"""A refused token poll must keep polling — and must never crash the request.

**The defect, seen in the UI.** Adding an account died with `KeyError: 'accessToken'` instead
of reporting anything useful.

`_poll_token` returned `{"__failed__": True, "error": ...}` when the backend answered 200 with
a business error code. `wait()` only tested `token is None`, so that dict fell through to
`str(token["accessToken"])` and raised. The marker was written by one line and read by nobody.

**The subtlety that decides the fix.** A business-error code is NOT a failed login. While the QR
code is still unscanned the backend answers exactly like that, and upstream relies on it:
`oauth.ts` says "Pending states answer with a business error; only code 0 / 200 carry data" and
returns `{done: false}`, and `tests/oauth.spec.ts` drives `{code: 401, msg: 'pending'}` expecting
the poll to continue. So the refusal must be gated out of the success path and then polled
again. Ending the wait on the first refusal would abort every ordinary sign-in the instant the
browser tab opened — a fix that looks right in the panel and breaks the only path that works.

The refusal sentence is still kept: when the deadline finally passes it rides along in the error,
so "timed out" arrives with the backend's own reason attached.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import login  # noqa: E402


PASSED: list[str] = []
STATE = "b1e1c0de"
TOKEN = "tok-A"


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


class Script:
    """Answers the login endpoints from a fixed list. Once drained, the last answer repeats."""

    def __init__(self, answers: list[tuple[int, object]]) -> None:
        self._answers = list(answers)
        self._last: tuple[int, object] = (200, {})
        self.calls: list[tuple[str, str, dict]] = []

    def __enter__(self) -> "Script":
        self._saved = login._call  # noqa: SLF001
        login._call = self._fake  # noqa: SLF001
        return self

    def __exit__(self, *_exc: object) -> None:
        login._call = self._saved  # noqa: SLF001

    def _fake(self, method: str, url: str, headers: dict, **kwargs: object):
        self.calls.append((method, url, headers))
        if self._answers:
            self._last = self._answers.pop(0)
        return self._last


def test_a_refusal_does_not_raise() -> None:
    """The exact crash from the panel: 200 + business error code + null data."""
    with Script([(200, {"code": 12151, "message": "pending", "data": None})]):
        result = login.wait(STATE, "domestic", timeout=0.05, interval=0, sleep=lambda _s: None)

    check("the call returns instead of raising", isinstance(result, dict), str(result))
    check("no KeyError text anywhere", "KeyError" not in str(result), str(result))


def test_a_refusal_keeps_polling_instead_of_failing_fast() -> None:
    """The decision that makes the fix correct: pending != failed.

    If a refusal ended the wait, a user who had not scanned yet would see an instant failure the
    moment the tab opened. Count the polls instead: several must happen.
    """
    with Script([(200, {"code": 401, "msg": "pending"})]) as script:
        result = login.wait(STATE, "domestic", timeout=0.08, interval=0, sleep=lambda _s: None)

    token_polls = [url for _m, url, _h in script.calls if "/auth/token" in url]
    check("it kept asking", len(token_polls) >= 2, f"only {len(token_polls)} poll(s)")
    check("and eventually reported the timeout", result.get("ok") is False, str(result))


def test_a_refusal_then_a_token_succeeds() -> None:
    """The real sequence: pending while the user scans, then the credential."""
    answers = [
        (200, {"code": 401, "msg": "pending"}),
        (200, {"code": 0, "data": {"accessToken": TOKEN, "refreshToken": "r", "expiresIn": 86400}}),
        (200, {"code": 0, "data": {"uid": "u1", "uin": "10001", "nickname": "甲"}}),
    ]
    with Script(answers):
        result = login.wait(STATE, "domestic", timeout=5, interval=0, sleep=lambda _s: None)

    check("the login succeeds after being pending", result.get("ok") is True, str(result))
    check("the token is kept", result["auth"]["accessToken"] == TOKEN, str(result.get("auth")))
    check("the account is kept", result["account"]["uid"] == "u1", str(result.get("account")))


def test_the_timeout_message_carries_the_backend_reason() -> None:
    """A bare "timed out" hides whether the backend was pending or actively complaining."""
    with Script([(200, {"code": 401, "msg": "pending"})]):
        result = login.wait(STATE, "domestic", timeout=0.03, interval=0, sleep=lambda _s: None)

    error = str(result.get("error") or "")
    check("it still reads as a timeout", "超时" in error, error)
    check("the backend's sentence rides along", "pending" in error, error)


def test_a_present_but_empty_token_is_a_failure_not_a_crash() -> None:
    """A token dict that lost its key must not reach `token["accessToken"]` either."""
    with Script([(200, {"code": 0, "data": {"accessToken": ""}})]):
        result = login.wait(STATE, "domestic", timeout=0.05, interval=0, sleep=lambda _s: None)

    check("no crash on an empty token", isinstance(result, dict), str(result))
    check("reported as a failure", result.get("ok") is False, str(result))


def test_a_successful_poll_is_unchanged() -> None:
    """The happy path must still work — the fix must not turn every login into a failure."""
    answers = [
        (200, {"code": 0, "data": {"accessToken": TOKEN, "refreshToken": "r", "expiresIn": 86400}}),
        (200, {"code": 0, "data": {"uid": "u1", "uin": "10001", "nickname": "甲"}}),
    ]
    with Script(answers) as script:
        result = login.wait(STATE, "domestic", timeout=5, interval=0, sleep=lambda _s: None)

    check("the login still succeeds", result.get("ok") is True, str(result))
    first = script.calls[0][1]
    check("it polls the token endpoint first", "/auth/token" in first, first)


def test_no_sentinel_reaches_the_caller() -> None:
    """Guards the wiring: the old code shipped a sentinel dict as if it were a token."""
    source = (ROOT / "login.py").read_text(encoding="utf-8")
    check("the sentinel is gone", "__failed__" not in source,
          "a sentinel nobody reads is how this bug happened")
    check("the poll hands the refusal back alongside the token",
          "last_refusal" in source, "the refusal reason is dropped")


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
