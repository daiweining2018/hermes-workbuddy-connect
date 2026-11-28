"""`/tps` measures real output speed, and says whether the count is measured.

Two things must hold and are easy to get wrong:

* the numbers must come from a REAL request (a fabricated or cached value would
  answer the wrong question — `/usage` already reports history);
* the token count must be labelled. The upstream sometimes omits `usage`, in which
  case the count is estimated from the streamed text; a caller that cannot tell
  the two apart will compare an estimate to a measurement.

The live measurement costs one small request, so the test is opt-in through an
env flag and the rest runs against a stubbed transport.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))
import upstream  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


class FakeResponse:
    """A streaming reply: two content chunks carrying a usage block."""

    status = 200

    def __init__(self, chunks: list[str], usage: dict | None):
        self._lines = []
        for text in chunks:
            body = {"choices": [{"delta": {"content": text}}]}
            if usage is not None:
                body["usage"] = usage
            self._lines.append(("data: " + json.dumps(body) + "\n").encode())
        self._lines.append(b"data: [DONE]\n")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        return iter(self._lines)


class FakeUrllib:
    """Stands in for `urllib.request`: needs both the Request builder and urlopen.

    `measure_tps` calls `urllib.request.Request(...)` then `urlopen(...)`, so a
    stand-in with only `urlopen` fails halfway through — which is exactly what the
    first version of this stub did, and the failure surfaced as an AttributeError
    inside the function rather than as a test error.
    """

    def __init__(self, response):
        self._response = response

    @staticmethod
    def Request(url, data=None, headers=None, method=None):  # noqa: N802 - mirrors stdlib
        return {"url": url, "data": data, "headers": headers or {}, "method": method}

    def urlopen(self, request, timeout=None):
        return self._response


def test_tokens_come_from_the_usage_block_when_present() -> None:
    original = upstream.urllib.request
    original_cred = upstream.active_credential
    try:
        upstream.active_credential = lambda: {"token": "t", "uid": "u", "domain": "domestic"}
        upstream.urllib.request = FakeUrllib(
            FakeResponse(["hello ", "world"], {"completion_tokens": 42}))
        result = upstream.measure_tps("m")
    finally:
        upstream.urllib.request = original
        upstream.active_credential = original_cred

    check("ok", result.get("ok") is True, str(result))
    check("uses the reported count", result.get("tokens") == 42, str(result.get("tokens")))
    check("marked as measured", result.get("tokens_estimated") is False, str(result))
    # A fake stream drains instantly, so the rate window is zero. The contract is
    # "either a number, or an explicitly unmeasurable rate" — never a made-up 0.0
    # that a reader would take as a measured standstill.
    if result.get("tokens_per_second") is None:
        check("unmeasurable is labelled", result.get("rate_unmeasurable") is True, str(result))
    else:
        check("a tps number is a float", isinstance(result.get("tokens_per_second"), float), str(result))


def test_a_missing_usage_block_is_estimated_and_labelled() -> None:
    original = upstream.urllib.request
    original_cred = upstream.active_credential
    try:
        upstream.active_credential = lambda: {"token": "t", "uid": "u", "domain": "domestic"}
        upstream.urllib.request = FakeUrllib(FakeResponse(["x" * 400], None))
        result = upstream.measure_tps("m")
    finally:
        upstream.urllib.request = original
        upstream.active_credential = original_cred

    check("ok", result.get("ok") is True, str(result))
    check("marked as estimated", result.get("tokens_estimated") is True, str(result))
    check("still reports a count", (result.get("tokens") or 0) > 0, str(result.get("tokens")))


def test_no_credential_is_a_soft_failure() -> None:
    original = upstream.active_credential
    try:
        upstream.active_credential = lambda: None
        result = upstream.measure_tps("m")
    finally:
        upstream.active_credential = original
    check("soft failure", result.get("ok") is False and "凭证" in str(result.get("error")), str(result))


def test_route_validates_the_model_list() -> None:
    import asyncio

    import plugin_api

    for bad in ({}, {"modelIds": []}, {"modelIds": ["a", "b"]}):
        try:
            asyncio.run(plugin_api.tps(bad))
        except plugin_api.HTTPException as exc:
            check(f"rejects {bad}", exc.status_code == 400, str(exc.detail))
        else:
            raise AssertionError(f"accepted {bad}")


def test_live_measurement_when_asked() -> None:
    """Opt-in: spends one small request, so it runs only with WORKBUDDY_LIVE_TPS=1."""
    if os.environ.get("WORKBUDDY_LIVE_TPS") != "1":
        print("       (skipped: set WORKBUDDY_LIVE_TPS=1 to measure for real)")
        return
    result = upstream.measure_tps("deepseek-v4-flash")
    check("live ok", result.get("ok") is True, str(result.get("error")))
    check("live tokens > 0", (result.get("tokens") or 0) > 0, str(result.get("tokens")))
    check("live tps plausible", 1 < (result.get("tokens_per_second") or 0) < 10000,
          str(result.get("tokens_per_second")))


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
