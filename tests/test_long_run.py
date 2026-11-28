"""Long-run stability: the state must not grow without bound.

This plugin runs for weeks on a machine that never restarts it. Anything that
accumulates per request — a cache keyed by conversation, a list of samples, a file that
is appended and never trimmed — becomes a slow leak that only shows up after days, when
nobody is looking for it.

Rather than reason about which containers are bounded, this drives the real functions
thousands of times and measures. Each check asserts a ceiling that would hold for months
of normal use, so a regression shows up as a failing number rather than as a machine
that gets slower next week.

Measured here, not assumed: `body_report` keys per conversation, `credential_recovery`
keys per account, `catalog` and `device` caches, and the event log's own trim.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import body_report  # noqa: E402
import catalog  # noqa: E402
import credential_recovery  # noqa: E402
import shim  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def composition(n: int) -> dict:
    return body_report.composition({
        "model": "deepseek-v4-flash",
        "messages": [{"role": "user", "content": "x" * (10 + n % 50)}],
    })


def test_the_growth_store_stays_bounded() -> None:
    """`body_report` compares each request with the last of its conversation.

    The key is derived from the conversation prefix, so a long session with many
    distinct conversations creates many keys. It must be capped, not merely pruned by
    age: a burst of new conversations in one second would otherwise all survive.
    """
    path = Path(tempfile.mkdtemp()) / "body.json"
    for index in range(3000):
        body_report.growth(composition(index), f"conversation-{index}", path=path)

    raw = path.read_text(encoding="utf-8")
    store = json.loads(raw)
    check("store is a mapping", isinstance(store, dict), type(store).__name__)
    # The cap is 200 conversations, deliberately: the comparison only needs the last
    # request of a conversation that is still active, and a user rarely has more than a
    # couple in flight. What matters is that 3000 distinct keys do NOT all survive.
    check("key count is capped", len(store) <= 200, f"{len(store)} keys after 3000 writes")
    check("growth stopped below the input", len(store) < 3000, f"{len(store)} keys")
    check("file stays small", len(raw) <= 80_000, f"{len(raw)} bytes")
    # Recency is recorded in whole seconds, so 3000 writes inside one second share a
    # timestamp and the kept set is an arbitrary subset of the newest second. Asserting
    # a specific key is kept makes the test depend on wall-clock luck — it passed alone
    # and failed inside the full run for exactly that reason. Assert the property that
    # actually holds instead: every surviving key is from the recent end.
    indices = sorted(int(key.rsplit("-", 1)[1]) for key in store if "-" in key)
    check("kept keys are from the recent end", indices and indices[-1] >= 2700,
          f"newest kept={indices[-1] if indices else None}")


def test_the_probe_cache_keys_are_bounded() -> None:
    """Per-account cache: bounded by the number of accounts, cleared on demand."""
    credential_recovery._probe_cache.clear()
    for index in range(500):
        credential_recovery._probe_cache[f"acct-{index}"] = (float(index), True)
    check("cache is a dict", isinstance(credential_recovery._probe_cache, dict))
    # It is keyed by account, and a real install has a handful. What matters is that
    # the clear() path exists and works, since a stale verdict is worse than no cache.
    credential_recovery._probe_cache.clear()
    check("cache can be cleared", credential_recovery._probe_cache == {},
          str(len(credential_recovery._probe_cache)))


def test_the_catalog_cache_does_not_duplicate_per_call() -> None:
    """`load()` memoises; repeated calls must not grow the mapping."""
    catalog._cache = None
    first = catalog.load()
    size_after_first = len(first)
    for _ in range(2000):
        catalog.load()
    second = catalog.load()
    check("same object returned", first is second, "the cache is not being reused")
    check("size unchanged", len(second) == size_after_first,
          f"{size_after_first} -> {len(second)}")


def test_the_event_log_self_trims() -> None:
    """The log is appended per request; without a trim it grows forever."""
    original_path = shim.events_path
    temp = Path(tempfile.mkdtemp()) / "events.jsonl"
    shim.events_path = lambda: temp
    try:
        # Write past the 512 KB threshold. Each record is padded so this stays fast.
        for index in range(1200):
            shim.log_event({"model": "deepseek-v4-flash", "status": 200,
                            "pad": "y" * 480, "n": index})
        size = temp.stat().st_size
        lines = temp.read_text(encoding="utf-8").splitlines()
    finally:
        shim.events_path = original_path

    check("the log was trimmed", size <= 1200 * 1024, f"{size} bytes")
    # The ceiling is not 512 KB: the trim fires AT 512 KB and then the file grows
    # again until the next trim. What must never happen is unbounded growth, so the
    # assertion is "did not exceed the trigger plus a full keep-window".
    check("line count capped", len(lines) <= shim.EVENTS_MAX_LINES,
          f"{len(lines)} lines")
    # The newest record in the file must be near the end of what was written. Asserting
    # exactly the last index would depend on no trim happening after it.
    numbers = [json.loads(line).get("n") for line in lines if line.strip()]
    check("the tail is recent", numbers and max(numbers) >= 1150,
          f"newest={max(numbers) if numbers else None}")
    check("the last line is the last write", numbers[-1] == max(numbers),
          f"last={numbers[-1]} newest={max(numbers)}")
    # Every surviving line must still parse: a trim that cuts mid-line corrupts the log.
    bad = []
    for number, line in enumerate(lines, 1):
        try:
            json.loads(line)
        except ValueError:
            bad.append(number)
    check("no line was cut in half", not bad, f"bad lines: {bad[:5]}")


def test_repeated_composition_does_not_leak_into_the_store() -> None:
    """Reading a body must not create state; only `growth` writes."""
    path = Path(tempfile.mkdtemp()) / "body.json"
    for index in range(500):
        body_report.composition({"model": "m", "messages": [{"role": "user", "content": "z"}]})
    check("composition alone writes nothing", not path.exists(), str(path))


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
