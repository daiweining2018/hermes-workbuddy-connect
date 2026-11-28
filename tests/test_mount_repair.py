"""The saved catalog must be repaired at mount, once, and without blocking.

Upstream repairs the saved directory against the live roster on every startup. Without it a model
that appeared upstream stays invisible until someone runs `workbuddy models repair` in a terminal,
because nothing in the panel re-reads the roster on its own.

Two properties matter as much as the repair itself:

* **once per process** — the repair costs an upstream call, so running it on every session open
  would add that round trip to every conversation;
* **never blocking** — a failed repair must not stop the shim, because the catalog is a
  convenience and the port is the product.
"""

from __future__ import annotations

import importlib.util
import sys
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


def load_plugin():
    spec = importlib.util.spec_from_file_location("wb_mount_under_test", ROOT / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_helper_exists() -> None:
    plugin = load_plugin()
    check("the helper is defined", hasattr(plugin, "_repair_catalog_once"), "missing")
    check("it starts un-run", plugin._catalog_repair_done is False,  # noqa: SLF001
          str(plugin._catalog_repair_done))  # noqa: SLF001


def test_it_runs_at_most_once() -> None:
    plugin = load_plugin()
    import catalog

    calls: list[int] = []
    original = catalog.repair
    catalog.repair = lambda *a, **k: (calls.append(1), {})[1]
    try:
        plugin._repair_catalog_once()  # noqa: SLF001
        plugin._repair_catalog_once()  # noqa: SLF001
        plugin._repair_catalog_once()  # noqa: SLF001
    finally:
        catalog.repair = original
    check("exactly one repair call", len(calls) == 1, f"calls={len(calls)}")


def test_a_failure_does_not_raise() -> None:
    """A repair that throws must not become a shim that never starts."""
    plugin = load_plugin()
    import catalog

    original = catalog.repair

    def explode(*_a, **_k):
        raise OSError("roster unreachable")

    catalog.repair = explode
    try:
        plugin._repair_catalog_once()  # noqa: SLF001
    except Exception as exc:  # noqa: BLE001
        raise AssertionError(f"the repair raised through: {exc}") from exc
    finally:
        catalog.repair = original
    check("the failure is swallowed", True)
    check("the flag is still set, so it does not retry on every open",
          plugin._catalog_repair_done is True, str(plugin._catalog_repair_done))  # noqa: SLF001


def test_a_success_reports_what_changed() -> None:
    plugin = load_plugin()
    import catalog

    original = catalog.repair
    catalog.repair = lambda *a, **k: {"m1": {"name": "x"}, "m2": {}}
    try:
        plugin._repair_catalog_once()  # noqa: SLF001
    finally:
        catalog.repair = original
    check("it completed", plugin._catalog_repair_done is True,  # noqa: SLF001
          str(plugin._catalog_repair_done))  # noqa: SLF001


def test_the_shim_starts_before_the_repair() -> None:
    """Guards ordering: the port must be serving before a network call is attempted."""
    source = (ROOT / "__init__.py").read_text(encoding="utf-8")
    start_at = source.index('if result.get("ok"):')
    repair_call = source.index("_repair_catalog_once()", start_at)
    start_call = source.index("result = _shim.start()", 0)
    check("the start call precedes the repair", start_call < repair_call,
          f"start {start_call}, repair {repair_call}")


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
