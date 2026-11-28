"""An excluded account must say why, in terms that point at a remedy.

`pool.summary()` listed accounts and their rank but not the reason an account was unusable, so the
card could only say "benched". Three problems hide behind that word — a rate limit, a dead
credential, a lapsed token — and each has a different next step. A user who cannot tell them apart
retries into the wrong wall.

The label is the REMEDY, not the state, and the ORDER matters: a dead credential outranks a rate
limit, because waiting out a limit does not fix a credential.
"""

from __future__ import annotations

import contextlib
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import pool  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


@contextlib.contextmanager
def sandbox():
    directory = Path(tempfile.mkdtemp(prefix="wb-excl-"))
    # `pool.root` too: the legacy pool.json adoption reads it directly, so a test
    # that redirects only the region files still adopts the user's real settings.
    original = (pool.probes_path, pool.state_path, pool.hidden_path, pool.root)
    pool.root = lambda: directory
    pool.probes_path = lambda region=None: directory / f"pool-probes-{pool.normalize_region(region)}.json"
    pool.state_path = lambda region=None: directory / f"pool-{pool.normalize_region(region)}.json"
    pool.hidden_path = lambda region=None: directory / f"pool-hidden-{pool.normalize_region(region)}.json"
    try:
        yield directory
    finally:
        pool.probes_path, pool.state_path, pool.hidden_path, pool.root = original


def test_a_healthy_account_has_no_reason() -> None:
    with sandbox():
        check("nothing excluded", pool._excluded_reason({"id": "a"}, "a") is None,
              str(pool._excluded_reason({"id": "a"}, "a")))


def test_each_condition_gets_its_own_label() -> None:
    with sandbox():
        cases = [
            ({"rate_limited": True}, "rate-limited"),
            ({"token_valid": False}, "credential-invalid"),
            ({"model_cooldowns": {"m": 1}}, "model-cooldown"),
            ({"retry_at": 123}, "awaiting-retry"),
        ]
        for row, expected in cases:
            row = {"id": "x", **row}
            got = pool._excluded_reason(row, "x")
            check(f"{sorted(row)} -> {expected}", got == expected, str(got))


def test_a_dead_credential_outranks_a_rate_limit() -> None:
    """Waiting out a limit does not fix a credential, so the credential must win."""
    with sandbox():
        row = {"id": "x", "token_valid": False, "rate_limited": True}
        check("credential wins", pool._excluded_reason(row, "x") == "credential-invalid",
              str(pool._excluded_reason(row, "x")))


def test_a_transport_failure_is_not_a_reason() -> None:
    """A network blip says nothing about the account (round 40's distinction)."""
    with sandbox():
        pool.record_probe("t", {"ok": False, "status": 0, "reason": "connection timed out"})
        check("no reason", pool._excluded_reason({"id": "t"}, "t") is None,
              str(pool._excluded_reason({"id": "t"}, "t")))


def test_a_recorded_refusal_is_a_reason() -> None:
    with sandbox():
        pool.record_probe("r", {"ok": False, "status": 429, "reason": "rate limited"})
        got = pool._excluded_reason({"id": "r"}, "r")
    check("a code is given", got == "refused", str(got))
    check("it is the refused code", got == "refused", str(got))


def test_the_summary_carries_it() -> None:
    """Guards the wiring: a helper nobody reads reports nothing."""
    source = (ROOT / "pool.py").read_text(encoding="utf-8")
    check("the summary sets excludedBy", 'extra["excludedBy"] = _excluded_reason(' in source,
          "the row does not carry the reason")
    check("the helper exists", "def _excluded_reason(" in source, "no helper")


def test_the_reason_is_short_enough_for_a_row() -> None:
    """It renders beside the account name, so a paragraph would break the layout."""
    with sandbox():
        pool.record_probe("long", {"ok": False, "status": 500,
                                   "reason": "x" * 500})
        got = pool._excluded_reason({"id": "long"}, "long")
        check("bounded", len(str(got)) <= 40, f"len={len(str(got))}")



def test_every_code_has_a_sentence() -> None:
    """A code without copy would render as nothing for a condition the pool does detect."""
    for code in pool.EXCLUSION_CODES:
        check(f"{code} has copy", bool(pool.exclusion_text(code)), code)


def test_an_unknown_code_answers_empty() -> None:
    """Not a guess, and not the raw code: an unrecognised code renders nothing."""
    for code in ("", None, "not-a-code", "RATE-LIMITED"):
        check(f"{code!r} is empty", pool.exclusion_text(code) == "", repr(pool.exclusion_text(code)))


def test_the_codes_are_a_closed_set() -> None:
    check("the vocabulary is declared", isinstance(pool.EXCLUSION_CODES, dict),
          str(type(pool.EXCLUSION_CODES)))
    check("six codes", len(pool.EXCLUSION_CODES) == 6, str(len(pool.EXCLUSION_CODES)))
    # Every code the reason function can return must be in the table.
    for row, expected in (({"token_valid": False}, "credential-invalid"),
                          ({"rate_limited": True}, "rate-limited"),
                          ({"model_cooldowns": {"m": 1}}, "model-cooldown"),
                          ({"retry_at": 1}, "awaiting-retry"),
                          ({"status": "expired"}, "status-invalid")):
        code = pool._excluded_reason({"id": "x", **row}, "x")
        check(f"{expected} is a known code", code in pool.EXCLUSION_CODES, str(code))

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
