"""Batch progress: an entry must open, report steps, finish, and expire.

The batch endpoints are one blocking call, so progress has to be observed from
outside. These pin the contract the card relies on:

* the reply carries a `batch_id`;
* steps land on the entry while the batch runs (tested through `on_step` directly,
  because a real batch needs the network);
* a finished batch keeps its rows and says `done`;
* an unknown id is an error, not an empty success;
* old entries are reaped, so a crashed batch cannot leak forever.
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))
import plugin_api  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def test_a_batch_opens_reports_and_finishes() -> None:
    batch_id = plugin_api._batch_start("checkin", ["a", "b", "c"])
    check("id returned", isinstance(batch_id, str) and len(batch_id) == 16, batch_id)

    view = plugin_api._batch_view(batch_id)
    check("entry is running", view.get("state") == "running", view.get("state"))
    check("total counted", view.get("total") == 3, view.get("total"))
    check("nothing done yet", view.get("done") == 0, view.get("done"))

    plugin_api._batch_step(batch_id, {"account_id": "a", "status": "checked"})
    plugin_api._batch_step(batch_id, {"account_id": "b", "status": "failed"})
    view = plugin_api._batch_view(batch_id)
    check("steps counted", view.get("done") == 2, view.get("done"))
    check("rows kept in order", [r["account_id"] for r in view.get("rows") or []] == ["a", "b"],
          str(view.get("rows")))

    plugin_api._batch_finish(batch_id, {"ok": True})
    view = plugin_api._batch_view(batch_id)
    check("finished", view.get("state") == "done", view.get("state"))
    check("finished_at stamped", isinstance(view.get("finished_at"), float), view.get("finished_at"))


def test_a_failed_batch_is_marked_failed() -> None:
    batch_id = plugin_api._batch_start("probe", ["a"])
    plugin_api._batch_finish(batch_id, {"ok": False, "error": "boom"})
    view = plugin_api._batch_view(batch_id)
    check("marked failed", view.get("state") == "failed", view.get("state"))
    check("error carried", view.get("error") == "boom", view.get("error"))


def test_unknown_id_is_an_error() -> None:
    view = plugin_api._batch_view("does-not-exist")
    check("unknown is not ok", view.get("ok") is False, str(view))


def test_old_entries_are_reaped() -> None:
    batch_id = plugin_api._batch_start("checkin", ["x"])
    # Age it past the TTL, then let the next start reap it.
    with plugin_api._batch_lock:
        plugin_api._batches[batch_id]["started_at"] = time.time() - plugin_api._BATCH_TTL - 5
    plugin_api._batch_start("checkin", ["y"])
    check("expired entry gone", plugin_api._batch_view(batch_id).get("ok") is False)


def test_the_route_returns_a_batch_id() -> None:
    """The card needs the id from the POST reply, not from a second call."""
    result = asyncio.run(plugin_api.pool_checkin({"ids": []}))
    check("reply ok", result.get("ok") is True, str(result.get("error")))
    batch_id = result.get("batch_id")
    check("batch_id in reply", isinstance(batch_id, str) and batch_id, str(batch_id))
    view = asyncio.run(plugin_api.pool_batch(batch_id))
    check("poll finds it", view.get("ok") is True, str(view))
    check("empty batch finished", view.get("state") == "done", view.get("state"))


def test_pool_batch_functions_accept_an_observer() -> None:
    """`on_step` is optional; passing it must not change the returned result."""
    import pool

    seen: list[dict] = []
    result = pool.batch_checkin([], on_step=seen.append)
    check("no accounts, no rows", result.get("rows") == [], str(result))
    check("observer optional (none fired)", seen == [], str(seen))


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
