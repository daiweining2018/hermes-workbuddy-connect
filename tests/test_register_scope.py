"""`register()` runs outside React: no hook, no `t`.

The failure was `Plugin "WorkBuddy" failed to register — t is not defined`. `t` comes from
`usePluginI18n()`, which only exists inside a component, and I used it while building the settings
entry — code that runs during registration, before any component mounts.

A syntax check cannot see this (the name is legal), and a render test never reaches `register()` in a
React-free harness. So it is asserted structurally: the registration block must not mention `t(`, and
must read the module-level copy instead.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "desktop" / "plugin.js"

PASSED: list[str] = []

#: Hook-bound identifiers that must not appear in registration-time code.
HOOK_BOUND = ["t", "actions", "status", "credits", "data"]


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def register_block() -> str:
    """The body of `register(ctx)`, from its definition to the next top-level function.

    It is an object method (`register(ctx) { ... }` inside `export default {}`), not a declaration.
    """
    text = PLUGIN.read_text(encoding="utf-8")
    start = text.find("  register(ctx) {")
    if start < 0:
        start = text.find("register(ctx)")
    check("register() exists", start >= 0, "no register method")
    end = text.find("\nexport ", start + 10)
    tail = text.find("\nfunction ", start + 10)
    stops = [value for value in (end, tail) if value > 0]
    return text[start: min(stops) if stops else len(text)]


def test_register_does_not_call_a_hook_i18n() -> None:
    block = register_block()
    calls = re.findall(r"(?<![\w.])t\(", block)
    check("register() does not call the hook's t()", not calls,
          f"{len(calls)} call(s) to t() — use the module-level EN/ZH table instead")


def test_register_does_not_mislabel_itself() -> None:
    """If registration ever needs copy again it must read the module table.

    This used to assert that the four settings children asked for `label(key)`s, and that
    every key existed in both tables. Those children are gone — the rail now holds one
    page, and the card owns its own tab labels — so the only property still worth
    asserting is the one that caused the original crash: copy read at registration time
    must come from EN/ZH, never from a hook.
    """
    block = register_block()
    if "label(" not in block:
        check("no labels are resolved at registration time", True, "")
        return
    check("it picks a copy table", "ZH" in block or "EN" in block,
          "registration resolves labels without reading EN/ZH")


def test_the_rail_holds_one_page_and_no_children() -> None:
    """The sidebar must not repeat the card's own tab bar.

    Four children (设置 / 账号 / 模型 / 诊断) each mounted the SAME card at a different
    tab, so the settings rail showed a second copy of the navigation and the plugin
    looked like a four-section settings tree. The owner asked for those entries to go;
    the card navigates on its own, so one page is the whole contract.
    """
    block = register_block()
    check("a settings page is still registered", "registerSettingsPage" in block,
          "the plugin has no settings entry at all")
    check("it registers exactly one page", block.count("id: 'workbuddy'") == 1,
          str(block.count("id: 'workbuddy'")))
    check("it declares no children", "children:" not in block,
          "sub-entries are back on the settings rail")


def test_no_hant_bridge_wording() -> None:
    text = PLUGIN.read_text(encoding="utf-8")
    check("no 橋接 in the traditional table", "橋接" not in text, "traditional copy still says 橋接")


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
