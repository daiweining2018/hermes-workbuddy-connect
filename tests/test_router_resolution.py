"""Every `module.attr` the router calls must exist.

Deleting `bridge` rewrote three call sites to names that were never defined — `upstream.balances`,
`login.start_login`, `login.job_state`. Python does not check that at import time, so the suite stayed
green while `/credits` raised AttributeError at request time and the pane rendered 「—」 for every
balance.

This test resolves each `module.attr` reference in the router against the real module. It is cheap and
catches the whole class: any future rename that misses a call site fails here rather than in the panel.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))

PASSED: list[str] = []

#: Modules the router reaches into by attribute. Add one only when the router really imports it.
MODULES = [
    "upstream", "login", "credentials", "pool", "shim", "catalog", "device",
    "local_store", "model_settings", "transfer", "growth", "daily_done", "auto_checkin",
]


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def referenced_attrs(source: str, module: str) -> set[str]:
    """The attributes the source asks `module` for, excluding call results and indexing."""
    # Two false positives to exclude:
    #   catalog.py / device.py — the module name appears in prose or a filename string;
    #   pool.get(...) — pool there is a local dict, not this module.
    pattern = rf"(?<![\w.]){module}\.([A-Za-z_]\w*)(?!\w)"
    found = set(re.findall(pattern, source))
    found -= {"py", "json", "md"}
    if module == "pool":
        # pool is also a local variable holding the pool payload; pool.get is dict access.
        found -= {"get", "items", "keys"}
    return found


def test_every_router_reference_resolves() -> None:
    source = (ROOT / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
    missing: list[str] = []
    for name in MODULES:
        try:
            module = __import__(name)
        except Exception as exc:  # noqa: BLE001 - an unimportable module is its own failure
            missing.append(f"{name} (import failed: {type(exc).__name__})")
            continue
        for attr in sorted(referenced_attrs(source, name)):
            if not hasattr(module, attr):
                missing.append(f"{name}.{attr}")
    check("every module attribute resolves", not missing, "; ".join(missing))


def test_the_credits_route_calls_a_real_balance_reader() -> None:
    """The specific regression: `/credits` must call something that exists."""
    import upstream

    source = (ROOT / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
    start = source.index('@router.get("/credits")')
    # The route ends at the next decorator.
    rest = source.find("\n@router", start + 10)
    block = source[start: rest if rest > 0 else start + 400]
    called = re.findall(r"upstream\.(\w+)", block)
    check("the credits route names a reader", bool(called), "no upstream call found")
    for attr in called:
        check(f"upstream.{attr} exists", hasattr(upstream, attr), "does not exist")

    # And it must actually answer.
    payload = upstream.credit_balances()
    check("it answers with a balance shape", isinstance(payload, dict), type(payload).__name__)
    check("it reports ok", payload.get("ok") is True, str(payload.get("error"))[:80])


def test_the_login_routes_use_the_direct_entry() -> None:
    import login

    source = (ROOT / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")
    for attr in sorted(referenced_attrs(source, "login")):
        check(f"login.{attr} exists", hasattr(login, attr), "does not exist")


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
