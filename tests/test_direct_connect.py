"""Hermes talks to WorkBuddy directly; the panel must not say otherwise.

The model path is `shim` → `copilot.tencent.com`. There is no proxy in between. But the panel said
「桥接 · 未运行」, offered a 「启动」 button that would launch the retired 8790 process, disabled
check-in while it was not running, and never enabled the credential-health poll.

Two things are asserted here:

* the user-facing surface names the SERVICE, not a bridge;
* the action endpoint acts on the shim, and the compatibility alias cannot resurrect the proxy.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))
import shim  # noqa: E402

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def desktop_js() -> str:
    return (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8")


def api_py() -> str:
    return (ROOT / "dashboard" / "plugin_api.py").read_text(encoding="utf-8")


def test_no_bridge_wording_reaches_the_user() -> None:
    """The whole point: a user must not be told about a layer that does not exist."""
    js = desktop_js()
    hits = [line.strip() for line in js.splitlines() if "桥接" in line]
    check("no 桥接 anywhere in the desktop half", not hits, "; ".join(hits)[:200])


def test_the_header_names_the_service() -> None:
    js = desktop_js()
    check("the i18n label says 服务", "bridge: '服务'" in js, "label not renamed")
    check("and the English one says Service", "bridge: 'Service'" in js, "en label not renamed")


def test_the_action_posts_to_the_service_route() -> None:
    js = desktop_js()
    check("the mutation posts /service", "ctx.rest('/service'" in js, "still posts /bridge")
    # A deployed older panel may still post /bridge, but OUR code must not.
    check("our code no longer posts /bridge", "ctx.rest('/bridge'" not in js,
          "the desktop half still calls /bridge")


def test_the_route_acts_on_the_shim() -> None:
    api = api_py()
    start = api.index('@router.post("/service")')
    body = api[start:start + 1400]
    check("it imports the shim", "import shim" in body, "the route does not use the shim")
    check("it can restart it", "shim_module.start" in body, "no start call")
    check("it can stop it", "shim_module.stop" in body, "no stop call")


def test_the_alias_cannot_start_the_old_proxy() -> None:
    """An older panel posting /bridge must reach the shim, never the 8790 supervisor."""
    api = api_py()
    start = api.index('@router.post("/bridge")')
    body = api[start:start + 500]
    check("the alias forwards to the service handler", "service_action(body)" in body,
          "the alias does something else")
    check("it does not call the supervisor", "ensure_running" not in body,
          "the alias can still start the retired proxy")


def test_the_status_prefers_the_shim() -> None:
    api = api_py()
    check("the payload carries shim state", 'payload["shim"]' in api, "no shim field")
    js = desktop_js()
    check("the panel has one runtime reader", "function runtimeOf(" in js, "no runtimeOf")
    check("it reads shim first", "status && status.shim" in js, "shim is not consulted")


def test_no_direct_bridge_reads_remain() -> None:
    """Every runtime-state read must go through runtimeOf, or the bug returns one site at a time."""
    js = desktop_js()
    offenders = []
    for line in js.splitlines():
        stripped = line.strip()
        if stripped.startswith("//") or stripped.startswith("*"):
            continue
        if re.search(r"\.bridge\?\.running|status\.bridge\b|data\?\.bridge\b", stripped):
            # The fallback inside runtimeOf itself is correct.
            if "const bridge = (status && status.bridge) || {}" in stripped:
                continue
            offenders.append(stripped[:80])
    check("no site reads bridge directly", not offenders, "; ".join(offenders)[:200])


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
