"""`plugin.yaml` must name the tools the module actually registers.

The host reads `provides_tools` and expects each name to appear when the plugin registers. Renaming a
tool in code without updating the manifest left the plugin refusing to load — and it failed **before
writing a single log line**, so the gateway start looked clean while `8791` had no listener and the UI
reported "request timed out after 30s: plugins.manage".

That is the failure mode this test removes: a manifest/code mismatch is caught here, not by watching a
panel time out.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def manifest_tools() -> list[str]:
    """The tool names declared in plugin.yaml (a tiny reader; no YAML dependency)."""
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    out: list[str] = []
    inside = False
    for line in text.splitlines():
        if line.startswith("provides_tools:"):
            inside = True
            continue
        if inside:
            stripped = line.strip()
            if stripped.startswith("- "):
                out.append(stripped[2:].strip())
            elif stripped and not stripped.startswith("#"):
                break
    return out


def registered_tools() -> set[str]:
    """Every tool name the module registers, by either of the two call shapes it uses."""
    source = (ROOT / "__init__.py").read_text(encoding="utf-8")
    # Shape 1: register_tool(name="workbuddy_x", ...)
    names = set(re.findall(r'register_tool\(name="(workbuddy_\w+)"', source))
    # Shape 2: table entries ("workbuddy_x", _SCHEMA, handler, icon)
    names |= set(re.findall(r'^\s*\("(workbuddy_\w+)",\s*_\w+_SCHEMA,\s*handle_\w+', source, re.M))
    return names


def test_every_declared_tool_is_registered() -> None:
    declared = manifest_tools()
    registered = registered_tools()
    check("the manifest declares tools", bool(declared), "provides_tools is empty")
    check("the module registers tools", bool(registered), "no register_tool calls found")
    missing = [name for name in declared if name not in registered]
    check("every declared tool is registered", not missing,
          f"declared but never registered: {missing}; registered: {sorted(registered)}")


def test_no_registered_tool_is_undeclared() -> None:
    """The other direction: a tool the host is not told about still works, but the manifest lies."""
    declared = set(manifest_tools())
    registered = registered_tools()
    undeclared = sorted(registered - declared)
    check("every registered tool is declared", not undeclared,
          f"registered but not declared: {undeclared}")


def test_the_manifest_has_no_stale_names() -> None:
    """Names that a rename removed must not linger — `workbuddy_bridge` was exactly this."""
    declared = manifest_tools()
    source = (ROOT / "__init__.py").read_text(encoding="utf-8")
    stale = [name for name in declared if f'"{name}"' not in source]
    check("no declared name is absent from the code", not stale, str(stale))


def test_the_yaml_is_parseable() -> None:
    text = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    check("it starts with a name", text.startswith("name:"), text[:40])
    for key in ("kind:", "version:", "provides_tools:"):
        check(f"it declares {key.rstrip(':')}", key in text, "missing")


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
