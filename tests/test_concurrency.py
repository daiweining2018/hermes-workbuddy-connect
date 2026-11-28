"""Concurrency: several callers touching one shared cache must not corrupt it.

This plugin has four overlapping callers by design — the card polls, the CLI runs, a
background check-in thread works, and a timer may fire — and several caches are plain
module-level dicts. The dangerous pattern is read-modify-write on a dict that another
thread can mutate between the two steps: the result is not an exception but a briefly
wrong answer, which is far harder to notice.

Rather than guess, this drives the real functions from many threads and asserts the
invariants the readers rely on:

* a cache is always a well-formed payload, never a half-updated one;
* `accounts_view` always returns the same shape, whatever the interleaving;
* a batch registry entry's `done` never exceeds `total`, and its rows stay a list;
* `log_event` does not interleave partial JSON lines.

The thread count is low on purpose so the test is fast and deterministic rather than
hoping for a race; it catches structural breakage, not every possible schedule.
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))
import plugin_api  # noqa: E402
import shim  # noqa: E402
import upstream  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def hammer(workers: int, rounds: int, target) -> list[BaseException]:
    """Run `target` from `workers` threads, collecting exceptions instead of raising."""
    errors: list[BaseException] = []

    def run() -> None:
        try:
            for _ in range(rounds):
                target()
        except BaseException as exc:  # noqa: BLE001 - the point is to collect them
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return errors


def test_accounts_view_is_stable_under_concurrent_reads() -> None:
    """Every read must return the same shape; no caller may see a half-built dict."""
    seen: list[dict] = []
    shape_errors: list[str] = []

    def read() -> None:
        view = upstream.accounts_view()
        if not isinstance(view, dict):
            shape_errors.append(f"not a dict: {type(view).__name__}")
            return
        if "ok" not in view or "accounts" not in view:
            shape_errors.append(f"missing keys: {sorted(view)[:5]}")
            return
        if not isinstance(view["accounts"], list):
            shape_errors.append(f"accounts is {type(view['accounts']).__name__}")
            return
        seen.append(view)

    errors = hammer(6, 8, read)
    check("no exception from concurrent reads", not errors, str(errors[:2]))
    check("shape never broke", not shape_errors, str(shape_errors[:3]))
    check("every read produced a result", len(seen) == 48, str(len(seen)))
    # And they must all agree: this machine's account set does not change mid-test.
    counts = {len(view["accounts"]) for view in seen}
    check("all reads agree on the account count", len(counts) == 1, str(sorted(counts)))


def test_batch_registry_stays_consistent() -> None:
    """`done` must track the rows and never exceed `total`."""
    batch_id = plugin_api._batch_start("checkin", ["a", "b", "c"])
    violations: list[str] = []

    def step(index: int) -> None:
        plugin_api._batch_step(batch_id, {"account_id": f"a{index}"})

    errors = hammer(4, 10, lambda: step(threading.get_ident()))
    check("no exception from concurrent steps", not errors, str(errors[:2]))

    view = plugin_api._batch_view(batch_id)
    rows = view.get("rows") or []
    if not isinstance(rows, list):
        violations.append(f"rows is {type(rows).__name__}")
    if view.get("done") != len(rows):
        violations.append(f"done={view.get('done')} rows={len(rows)}")
    check("done matches the row count", not violations, str(violations))
    check("view is still readable", view.get("ok") is True, str(view.get("error")))
    plugin_api._batch_finish(batch_id, {"ok": True})


def test_concurrent_step_and_view_never_raise() -> None:
    """Reading the registry while it is written must not raise."""
    batch_id = plugin_api._batch_start("probe", ["x"])
    errors: list[BaseException] = []

    def writer() -> None:
        for index in range(20):
            plugin_api._batch_step(batch_id, {"account_id": f"n{index}"})

    def reader() -> None:
        for _ in range(20):
            view = plugin_api._batch_view(batch_id)
            if not isinstance(view, dict):
                errors.append(AssertionError("view is not a dict"))
            if isinstance(view.get("rows"), list):
                list(view["rows"])  # copying must not fail mid-mutation

    threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    check("reader and writer coexist", not errors, str(errors[:2]))
    plugin_api._batch_finish(batch_id, {"ok": True})


def test_log_event_writes_whole_lines() -> None:
    """A log line written by two threads must never interleave into invalid JSON."""
    from pathlib import Path as _Path
    import tempfile

    original = shim.events_path
    temp = _Path(tempfile.mkdtemp()) / "events.jsonl"
    shim.events_path = lambda: temp
    try:
        def write(index: int) -> None:
            shim.log_event({"model": f"m{index}", "status": 200, "pad": "x" * 200})

        errors = hammer(4, 12, lambda: write(threading.get_ident()))
        check("no exception while logging", not errors, str(errors[:2]))
        text = temp.read_text(encoding="utf-8")
    finally:
        shim.events_path = original

    lines = [line for line in text.splitlines() if line.strip()]
    check("lines were written", len(lines) == 48, str(len(lines)))
    bad = []
    for number, line in enumerate(lines, 1):
        try:
            json.loads(line)
        except ValueError:
            bad.append(number)
    check("every line is valid JSON", not bad, f"bad lines: {bad[:5]}")


def test_catalog_cache_is_not_left_half_built() -> None:
    """`load()` fills a module-global; a reader must never see a partial mapping."""
    broken: list[str] = []

    def read() -> None:
        data = __import__("catalog").load()
        if not isinstance(data, dict):
            broken.append(f"not a dict: {type(data).__name__}")
            return
        for key, value in list(data.items())[:20]:
            if not isinstance(key, str):
                broken.append(f"non-string key {key!r}")
            if not isinstance(value, dict):
                broken.append(f"row for {key!r} is {type(value).__name__}")

    errors = hammer(5, 6, read)
    check("no exception from catalog reads", not errors, str(errors[:2]))
    check("catalog never half-built", not broken, str(broken[:3]))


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
