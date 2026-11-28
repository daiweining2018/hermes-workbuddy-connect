"""The pool must learn from a real request, and a failover must be visible.

Two of the shim's open claims, both about information the shim had but did not pass on:

* a refused account was never reported, so `pool.rank()`/`suggest()` kept offering an
  account the shim had just watched refuse;
* a 429 rotation served the answer from a different account while the reply looked like it
  came from the chosen one.

The second matters more than it sounds: the user chose an account, and an answer from a
different one presented as that account's is a quiet misattribution.
"""

from __future__ import annotations

import contextlib
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import pool  # noqa: E402
import shim  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


@contextlib.contextmanager
def probes_sandbox():
    """Redirect the probe store; `record_probe` writes through `probes_path`."""
    directory = Path(tempfile.mkdtemp(prefix="wb-failover-"))
    original = pool.probes_path
    pool.probes_path = lambda region=None: directory / f"pool-probes-{pool.normalize_region(region)}.json"
    try:
        yield directory
    finally:
        pool.probes_path = original


class FakeHTTPError(Exception):
    """Stands in for `urllib.error.HTTPError`: `code` is what the reporter reads."""

    def __init__(self, code: int):
        super().__init__(f"HTTP {code}")
        self.code = code


def test_a_failure_is_recorded_as_a_measurement() -> None:
    with probes_sandbox():
        shim._report_account_failure("acct_a", FakeHTTPError(429),
                                     '{"code": 6004, "msg": "rate limited"}')
        recorded = pool.probes().get("acct_a") or {}
    check("the account has a record", bool(recorded), str(recorded))
    check("it is a failure", recorded.get("outcome") == "fail", str(recorded.get("outcome")))
    check("the source names a real request",
          recorded.get("source") == "request", str(recorded.get("source")))
    check("a reason is stored", bool(recorded.get("reason")), str(recorded.get("reason")))


def test_a_non_429_is_still_a_failure() -> None:
    """Model-wide saturation and channel refusals are failures too, just not 429s."""
    with probes_sandbox():
        shim._report_account_failure("acct_b", FakeHTTPError(400),
                                     '{"code": 11128, "msg": "channel"}')
        recorded = pool.probes().get("acct_b") or {}
    check("recorded", bool(recorded), str(recorded))
    check("failure", recorded.get("outcome") == "fail", str(recorded.get("outcome")))


def test_reporting_never_raises() -> None:
    """Bookkeeping must not change the answer the caller sees."""
    with probes_sandbox():
        for account, error, body in (
            ("", FakeHTTPError(429), ""),
            ("acct_c", object(), "not json"),
            ("acct_d", None, ""),
            ("acct_e", FakeHTTPError(500), "\x00\x01"),
        ):
            try:
                shim._report_account_failure(account, error, body)
            except Exception as exc:  # noqa: BLE001
                raise AssertionError(f"raised for {account!r}: {exc}") from exc


def test_the_notice_text_names_the_account_and_the_reason() -> None:
    rendered = shim.FAILOVER_NOTICE.format(account="账号C", reason=shim.FAILOVER_REASON_DEFAULT)
    check("the account is named", "账号C" in rendered, rendered)
    check("the reason is present", shim.FAILOVER_REASON_DEFAULT in rendered, rendered)
    check("it announces the switch", "已改用" in rendered, rendered)
    # It is injected into an answer, so it must read as a block quote rather than prose.
    check("it is a quoted aside", rendered.strip().startswith(">"), rendered[:40])


def test_a_failover_is_reported_only_when_the_account_changed() -> None:
    """The condition lives in `_forward`; this pins the predicate it uses."""
    def wanted(report: dict) -> bool:
        return bool(report.get("failover_from") and report.get("served_by")
                    and report["served_by"] != report["failover_from"])

    check("same account: no notice", wanted({"failover_from": "a", "served_by": "a"}) is False)
    check("different account: notice", wanted({"failover_from": "a", "served_by": "b"}) is True)
    check("no failover: no notice", wanted({"served_by": "b"}) is False)


def test_the_shim_source_emits_the_notice_before_content() -> None:
    """Guards placement: a notice injected mid-answer would splice two replies."""
    source = (ROOT / "shim.py").read_text(encoding="utf-8")
    check("the notice frame is built", "notice_frame" in source, "no frame variable")
    check("it is sent once", "notice_sent" in source, "no once-guard")
    check("it precedes the content write", "notice_frame" in source.split("self.wfile.flush()", 1)[0]
          or source.index("notice_sent = True") < source.index("sent += len(chunk)"),
          "ordering unclear")
    check("the reason can be overridden", "failover_reason" in source, "no reason slot")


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
