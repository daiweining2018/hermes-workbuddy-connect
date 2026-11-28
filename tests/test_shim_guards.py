"""The shim's inbound guards: Host, Origin, body size, Content-Type.

These exist because the shim binds loopback, and "loopback" is not the same as
"private": a page on the open internet can point its own hostname at 127.0.0.1
(DNS rebinding) and then reach this port from a browser. The bearer token is
required either way, but it is the *last* line, not the only one — and an
unbounded `Content-Length` is a memory hole regardless of who sends it.

Tested as pure predicates plus one live request against a started shim, so the
assertions cover both "the rule is right" and "the rule is wired in".
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import shim  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


# ── Host predicate ──────────────────────────────────────────────────────────

def test_host_accepts_only_loopback_names() -> None:
    for value in ("127.0.0.1", "127.0.0.1:8791", "localhost", "localhost:8791",
                  "LOCALHOST", "[::1]:8791", "::1"):
        check(f"accepts {value}", shim.host_is_loopback(value) is True, value)

    for value in ("evil.example.com", "evil.example.com:8791", "0.0.0.0:8791",
                  "192.168.1.5:8791", "", None, "127.0.0.1.evil.com"):
        check(f"refuses {value!r}", shim.host_is_loopback(value) is False, str(value))


def test_origin_absent_is_allowed_but_foreign_is_not() -> None:
    # Non-browser clients (the Hermes host, curl) send no Origin and must work.
    for value in (None, "", "   "):
        check(f"absent {value!r} allowed", shim.origin_is_loopback(value) is True, str(value))

    for value in ("http://127.0.0.1:3000", "http://localhost", "https://localhost:8791"):
        check(f"loopback {value} allowed", shim.origin_is_loopback(value) is True, value)

    for value in ("http://evil.example.com", "https://evil.example.com:443",
                  "null", "file://", "chrome-extension://abcdef", "http://127.0.0.1.evil.com"):
        check(f"foreign {value!r} refused", shim.origin_is_loopback(value) is False, str(value))


def test_body_limit_constant_is_a_sane_cap() -> None:
    check("limit is 64 MiB", shim.REQUEST_BODY_LIMIT == 64 * 1024 * 1024,
          str(shim.REQUEST_BODY_LIMIT))
    # A measured long-but-legitimate request is ~3.5 MB, so the cap must be above it.
    check("limit clears a real request", shim.REQUEST_BODY_LIMIT > 4 * 1024 * 1024)


# ── live wiring: the guards must actually run ───────────────────────────────

def _post(payload: dict, headers: dict[str, str], timeout: float = 10.0) -> tuple[int, str]:
    body = json.dumps(payload).encode()
    request = urllib.request.Request(
        "http://127.0.0.1:8791/v1/chat/completions", data=body,
        headers={"Content-Type": "application/json", **headers}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(200).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(400).decode("utf-8", "replace")


def test_live_requests_are_gated() -> None:
    token = (Path.home() / ".workbuddy2api" / "shim-token").read_text(encoding="utf-8").strip()
    shim.start()
    time.sleep(0.5)
    good_token = {"Authorization": f"Bearer {token}"}
    tiny = {"model": "deepseek-v4-flash", "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 1}

    # A non-loopback Host is refused before anything else happens.
    status, body = _post(tiny, {**good_token, "Host": "evil.example.com"})
    check("foreign Host is refused", status == 403, f"{status} {body[:80]}")

    # A foreign Origin likewise, even with a valid token.
    status, body = _post(tiny, {**good_token, "Origin": "http://evil.example.com"})
    check("foreign Origin is refused", status == 403, f"{status} {body[:80]}")

    # A declared oversize body is refused without being read.
    status, body = _post(tiny, {**good_token, "Content-Length": str(shim.REQUEST_BODY_LIMIT + 1)})
    check("oversized body is refused", status == 413, f"{status} {body[:80]}")

    # A wrong Content-Type is refused.
    body_bytes = json.dumps(tiny).encode()
    request = urllib.request.Request(
        "http://127.0.0.1:8791/v1/chat/completions", data=body_bytes,
        headers={"Content-Type": "text/plain", **good_token}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            status = response.status
    except urllib.error.HTTPError as exc:
        status = exc.code
    check("non-JSON Content-Type is refused", status == 415, str(status))

    # A wrong token is still 401 — the guards must not mask the real reason.
    status, body = _post(tiny, {"Authorization": "Bearer wrong"}, timeout=15)
    check("bad token is still 401", status == 401, f"{status} {body[:80]}")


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
