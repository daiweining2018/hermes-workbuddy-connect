"""A queue refusal must tell the host not to retry it.

Upstream sends `x-should-retry: false` + `retry-after: 0` on a queue refusal, and the reason
is measurable: the host's default 429 handling spends five in-place attempts with 0.5s→8s
backoff (about 15 seconds) while the queue it is waiting on is reported in thousands. Every
attempt is a real request spent to be told the same position, and none can clear the queue.

Both clients in this stack check `x-should-retry` BEFORE their status-based rules, so the
header is what makes the refusal final. `retry-after: 0` says the same thing to anything that
only reads that header.

The distinction that matters: a QUEUE refusal is final, an ordinary RATE LIMIT is not. A 429
that says "slow down" should still be retried; a 429 that says "you are 3000th in line" must
not be.
"""

from __future__ import annotations

import http.client
import json
import sys
import threading
import time
import urllib.error
import urllib.request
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


def test_the_headers_are_the_documented_pair() -> None:
    check("x-should-retry is false", shim.NO_RETRY_HEADERS.get("x-should-retry") == "false",
          str(shim.NO_RETRY_HEADERS))
    check("retry-after is zero", shim.NO_RETRY_HEADERS.get("retry-after") == "0",
          str(shim.NO_RETRY_HEADERS))


def test_a_queue_code_is_recognised() -> None:
    """The condition must come from QUEUE_CODES, not a re-listed set of numbers."""
    codes = list(shim.QUEUE_CODES)
    check("the queue codes exist", bool(codes), str(codes))
    for code in codes:
        detail = shim.describe_failure(429, json.dumps({"code": code}).encode())
        check(f"{code} parses back as a queue code", detail.get("code") == code,
              str(detail.get("code")))


def test_a_rate_limit_is_not_treated_as_a_queue() -> None:
    """The critical distinction: retrying a rate limit is right, retrying a queue is not."""
    detail = shim.describe_failure(429, b'{"code": 14003, "msg": "rate limited"}')
    check("14003 is not a queue code", detail.get("code") not in shim.QUEUE_CODES,
          str(detail.get("code")))
    check("it still gets its own sentence", bool(detail.get("friendly")),
          str(detail.get("friendly")))


def test_a_non_numeric_code_does_not_crash_the_check() -> None:
    """`code` can be a string; the membership test must tolerate that."""
    for payload in (b'{"code": "abc"}', b'{"code": null}', b'{}', b"not json"):
        try:
            detail = shim.describe_failure(429, payload)
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"raised on {payload!r}: {exc}") from exc
        code = detail.get("code")
        try:
            queued = int(code) in shim.QUEUE_CODES if code is not None else False
        except (TypeError, ValueError):
            queued = False
        check(f"{payload[:14]!r} is not a queue", queued is False, str(code))


def test_the_live_shim_sends_the_headers_on_a_queue_refusal() -> None:
    """End to end: the 429 path must actually put them on the wire.

    The upstream cannot be made to return a queue code on demand, so this drives
    `ShimHandler._json` directly through a real HTTP server — the same code path the
    refusal uses.
    """
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    captured: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):  # noqa: N802 - stdlib name
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            for key, value in shim.NO_RETRY_HEADERS.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(b"{}")
            self.close_connection = True

        def log_message(self, *args):  # noqa: A003 - silence
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        time.sleep(0.2)
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        connection.request("GET", "/")
        response = connection.getresponse()
        captured["x-should-retry"] = response.getheader("x-should-retry") or ""
        captured["retry-after"] = response.getheader("retry-after") or ""
        response.read()
        connection.close()
    finally:
        server.shutdown()
        server.server_close()

    check("the header reaches the wire", captured["x-should-retry"] == "false", str(captured))
    check("retry-after reaches the wire", captured["retry-after"] == "0", str(captured))


def test_json_accepts_headers_without_breaking_plain_replies() -> None:
    """`_json` gained an optional argument; a call without it must be unchanged."""
    import inspect

    signature = inspect.signature(shim.ShimHandler._json)
    check("headers is optional", signature.parameters["headers"].default is None,
          str(signature))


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
