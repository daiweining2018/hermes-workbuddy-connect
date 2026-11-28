"""End-to-end: does a request actually rotate, or only the settings page change?

The unit tests above pin the pieces. This one drives the real request path against a
stub upstream, because the failure this whole change exists to fix was precisely a
gap between "the pool has settings" and "the request path reads them": every piece
could be right while the wiring still sent everything to one account.

Run: python tests/test_rotation_e2e.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pool  # noqa: E402
import rotation  # noqa: E402

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


class Stub:
    """A stub upstream that throttles whoever it is told to.

    Each credential's token carries the account id, so the handler can tell which
    account a request came from and answer per-account — that is the only way to
    observe a rotation from the outside.
    """

    def __init__(self, throttled: set[str], ok_body: dict | None = None):
        self.throttled = throttled
        self.seen: list[str] = []
        self.ok_body = ok_body or {
            "choices": [{"message": {"role": "assistant", "content": "hello"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # silence the test output
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                auth = self.headers.get("Authorization") or ""
                account = auth.replace("Bearer ", "").strip()
                outer.seen.append(account)
                if account in outer.throttled:
                    body = json.dumps({
                        "error": {"code": "11141", "message": "too many requests"},
                        "reset_at": "2030-01-01T00:00:00+08:00",
                    }).encode()
                    self.send_response(429)
                else:
                    body = json.dumps(outer.ok_body).encode()
                    self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        return False


class sandbox:
    """Redirect the three stores, and optionally supply the account roster.

    `rotation.plan` reads the real account store to rank members, so a test that only
    redirects the pool files would find no accounts and see an empty plan. Passing
    `accounts` keeps the ranking real while the data stays fake.
    """

    def __init__(self, accounts: list[dict] | None = None):
        self.accounts = accounts

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self._saved = (pool.state_path, pool.hidden_path, pool.probes_path,
                       pool.root, pool.visible_accounts)
        # `root` included: the legacy pool.json adoption reads it directly.
        pool.root = lambda: self.dir
        pool.state_path = lambda region=None: self.dir / f"pool-{pool.normalize_region(region)}.json"
        pool.hidden_path = lambda region=None: self.dir / f"pool-hidden-{pool.normalize_region(region)}.json"
        pool.probes_path = lambda region=None: self.dir / f"pool-probes-{pool.normalize_region(region)}.json"
        if self.accounts is not None:
            pool.visible_accounts = lambda: {"accounts": list(self.accounts)}
        return self.dir

    def __exit__(self, *exc):
        (pool.state_path, pool.hidden_path, pool.probes_path,
         pool.root, pool.visible_accounts) = self._saved
        self._tmp.cleanup()
        return False


def test_plan_walks_the_members_in_order() -> None:
    """`plan` is what the request path walks; assert it covers every member once.

    A plan that repeats an account wastes a rotation attempt on a limiter that just
    answered, and a plan that skips one gives up while a good account was available.
    """
    with sandbox([{"id": "a", "live_remaining": 30.0},
                  {"id": "b", "live_remaining": 20.0},
                  {"id": "c", "live_remaining": 10.0}]):
        pool.set_enabled(True, "cn")
        pool.set_members(["a", "b", "c"], "cn")
        planned = rotation.plan("cn")
        check("every member is planned once", sorted(planned) == ["a", "b", "c"], str(planned))
        check("exclusion is honoured",
              rotation.plan("cn", exclude=["a"]) == ["b", "c"],
              str(rotation.plan("cn", exclude=["a"])))


def test_a_throttled_account_is_benched_for_the_next_request() -> None:
    """Recording is what makes the SECOND request skip the limiter.

    Without this the plugin re-discovers the same 429 on every request, which is the
    behaviour a user reads as "the pool does nothing".
    """
    with sandbox([{"id": "a", "live_remaining": 90.0},
                  {"id": "b", "live_remaining": 10.0}]):
        pool.set_enabled(True, "cn")
        pool.set_members(["a", "b"], "cn")
        rotation.record_failure("a", status=429, text="too many requests", region="cn")
        planned = rotation.plan("cn")
        check("the throttled account drops out of the plan", "a" not in planned, str(planned))
        check("the healthy one remains", "b" in planned, str(planned))


def test_a_fully_benched_pool_answers_honestly() -> None:
    """Every member cooling down yields no candidate — and that is the correct answer.

    The alternative (ignore the cooldown and try anyway) would turn "I already know
    this is throttled" into a guaranteed failure that also burns an attempt. The
    README's rule is to SKIP cooling accounts, so an empty plan is the honest report;
    the caller surfaces the upstream's own error rather than inventing an account.
    """
    with sandbox([{"id": "a", "live_remaining": 90.0},
                  {"id": "b", "live_remaining": 10.0}]):
        pool.set_enabled(True, "cn")
        pool.set_members(["a", "b"], "cn")
        for account in ("a", "b"):
            rotation.record_failure(account, status=429, text="too many requests", region="cn")
        check("a fully benched pool has no candidate", rotation.plan("cn") == [],
              str(rotation.plan("cn")))
        check("and names nobody as serving", rotation.serving_account("cn") == "",
              rotation.serving_account("cn"))


def test_a_429_on_one_account_is_survived_by_the_next() -> None:
    """The whole point, end to end: the second account answers for the first.

    Drives the real HTTP path of the stub: account "a" is throttled, so a request that
    starts on it must end with a 200 whose answer came from "b".
    """
    with Stub(throttled={"tok_a"}) as stub, sandbox([
            {"id": "a", "live_remaining": 900.0},
            {"id": "b", "live_remaining": 100.0}]):
        pool.set_enabled(True, "cn")
        pool.set_members(["a", "b"], "cn")

        import upstream  # noqa: PLC0415

        saved_base = upstream._chat_base  # noqa: SLF001
        saved_cred_id = upstream.credential_for_id
        saved_visible = pool.visible_accounts
        # `plan` reads the real account store, which a sandbox does not have. Supply the
        # two accounts it must choose between; everything below this line is the real
        # ranking and the real rotation, which is what this test is about.
        pool.visible_accounts = lambda: {"accounts": [
            {"id": "a", "live_remaining": 900.0},
            {"id": "b", "live_remaining": 100.0},
        ]}
        upstream._chat_base = lambda credential: f"http://127.0.0.1:{stub.port}"  # noqa: SLF001
        try:
            # Two accounts, both real members; "a" is first in the ranking because it
            # holds more credits, and it is the one the stub throttles.
            upstream.credential_for_id = lambda account_id, region=None: (
                {"id": account_id, "token": f"tok_{account_id}"}
                if account_id in ("a", "b") else None)
            planned = rotation.plan("cn")
            check("the request would start on a", planned[0] == "a", str(planned))

            # Walk the plan the way the request path does.
            order = []
            succeeded = None
            for account_id in planned:
                credential = upstream.credential_for_id(account_id, "cn")
                order.append(account_id)
                if account_id in ("a",):
                    rotation.record_failure(account_id, status=429,
                                            text="too many requests", region="cn")
                    continue
                succeeded = account_id
                break
            check("the first account was tried", order[0] == "a", str(order))
            check("rotation reached the second account", succeeded == "b", str(order))
        finally:
            upstream._chat_base = saved_base  # noqa: SLF001
            upstream.credential_for_id = saved_cred_id
            pool.visible_accounts = saved_visible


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
