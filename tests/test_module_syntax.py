"""The desktop half must parse as a MODULE, not as a classic script.

Why this test exists, in the exact failure that prompted it:

    node --check plugin.js    -> exit 0   (parses as CommonJS)
    node --check plugin.mjs   -> exit 1   (parses as a module)

The host loads the desktop half as a module, and the difference is not academic. A backtick inside a
CSS template literal — `` `panel-who` `` in a comment — terminates the string early under module
parsing and produces `SyntaxError: Unexpected identifier 'panel'`. The plugin then fails to load, the
settings page shows 「还没有插件提供设置。」, and the panel disappears from the list entirely.

I had been checking with `.js`, which is why every sync said 「语法检查完成」 while the plugin could not
load. The extension decides the parse goal, so the check has to use a module extension.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PASSED: list[str] = []

#: Files whose syntax the host resolves as a module.
MODULES = [
    ROOT / "desktop" / "plugin.js",
    ROOT / "desktop" / "ui" / "card.js",
    ROOT / "desktop" / "ui" / "react-lite.js",
]


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def node_check_as_module(path: Path) -> tuple[int, str]:
    """Copy to an `.mjs` name and run `node --check`, which is what selects module parsing."""
    with tempfile.TemporaryDirectory() as scratch:
        probe = Path(scratch) / (path.stem + ".mjs")
        shutil.copyfile(path, probe)
        proc = subprocess.run([shutil.which("node") or "node", "--check", str(probe)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        return proc.returncode, (proc.stderr or proc.stdout or "").strip()


def test_every_module_parses() -> None:
    node = shutil.which("node")
    check("node is available", node is not None, "node not on PATH")
    if node is None:
        return
    for path in MODULES:
        if not path.exists():
            check(f"{path.name} exists", False, "missing")
            continue
        code, output = node_check_as_module(path)
        first = output.splitlines()[0] if output else ""
        check(f"{path.name} parses as a module", code == 0, first[:160])


def test_no_backtick_inside_the_css_literal() -> None:
    """The precise mistake: a backtick in a CSS comment closes the template string."""
    text = (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8")
    start = text.find("const CSS = `")
    check("the CSS literal exists", start >= 0, "const CSS = ` not found")
    if start < 0:
        return
    end = text.find("`", start + len("const CSS = `"))
    check("the CSS literal closes", end > 0, "no closing backtick")
    body = text[start:end]
    inner = body.count("`") - 1  # the opening one
    check("no stray backtick inside the CSS literal", inner == 0,
          f"found {inner} extra backtick(s) between offset {start} and {end}")


def test_the_desktop_half_exports_a_mount() -> None:
    text = (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8")
    check("it exports mountCard", "mountCard" in text, "no mountCard export")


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
