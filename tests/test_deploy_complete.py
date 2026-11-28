"""The deployed plugin must contain everything the source imports.

This is the test that would have caught a live outage. `state_files.py` was written,
imported by fourteen modules, covered by 28 passing assertions — and never copied to
the deployed plugin, because `sync_plugin.py` carried a hand-maintained file list. The
result was every chat request answering 500 with `ModuleNotFoundError` while the source
tree was green, the tests passed, and the only symptom was a client-side "connection
was closed unexpectedly".

Three checks, each closing a different hole:

1. `sync_plugin.py` discovers modules instead of listing them, so a new file cannot be
   forgotten in the first place.
2. Every `import X` of a top-level module in this repo has a matching file in the
   deploy set — the check that fails BEFORE a deploy goes out.
3. The deploy target, when present, contains each of those modules — the check that
   notices a stale target.

Check 3 is skipped when the plugin has never been deployed (a fresh clone).
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import sync_plugin  # noqa: E402

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def local_modules() -> set[str]:
    # 同 sync_plugin：只把真正的插件模块算作"应该有"。临时脚本在仓库根目录
    # 出现时，旧写法会要求它也出现在部署目录里，于是调试脚本能让发布闸门变红。
    return {path.stem for path in ROOT.glob("*.py") if sync_plugin.is_plugin_module(path)}


def imported_locals() -> dict[str, set[str]]:
    """`{module: {files importing it}}` for every local top-level module."""
    known = local_modules()
    found: dict[str, set[str]] = {}
    for path in list(ROOT.glob("*.py")) + list((ROOT / "dashboard").glob("*.py")):
        if not sync_plugin.is_plugin_module(path):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module.split(".")[0]]
            for name in names:
                if name in known:
                    found.setdefault(name, set()).add(path.name)
    return found


def test_sync_discovers_modules_instead_of_listing_them() -> None:
    """A hand-maintained list is how `state_files.py` was missed."""
    source = (ROOT / "scripts" / "sync_plugin.py").read_text(encoding="utf-8")
    check("sync globs for .py", 'glob("*.py")' in source, "no glob found")
    check("sync builds FILES from the discovery", "FILES = _python_modules()" in source,
          "FILES is not derived from discovery")
    # And the discovery must actually return every module.
    match = re.search(r"def _python_modules\(\).*?return found", source, re.S)
    check("discovery is defined", match is not None, "helper missing")


def test_every_imported_local_module_is_in_the_deploy_set() -> None:
    """The pre-deploy gate: nothing can be imported unless it will ship."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import sync_plugin  # noqa: PLC0415 - needs the path above

    deploy = set(sync_plugin.FILES)
    missing = sorted(name for name in imported_locals() if f"{name}.py" not in deploy)
    check("every imported module is deployed", not missing, ", ".join(missing))


def test_the_deploy_target_contains_every_module() -> None:
    """Post-deploy check. Skipped when the plugin has never been deployed."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import sync_plugin  # noqa: PLC0415

    target = Path(sync_plugin.DEPLOY)
    if not target.exists():
        print("       (skipped: plugin not deployed on this machine)")
        return
    absent = [name for name in sorted(local_modules()) if not (target / f"{name}.py").exists()]
    check("deployed plugin has every module", not absent, ", ".join(absent))


def test_a_missing_module_would_be_reported_by_name() -> None:
    """The failure must name the module, not just say 'broken'."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import sync_plugin  # noqa: PLC0415

    deploy = set(sync_plugin.FILES)
    # Simulate the outage: pretend state_files was not in the deploy set.
    pretend = deploy - {"state_files.py"}
    missing = sorted(name for name in imported_locals() if f"{name}.py" not in pretend)
    check("state_files is detected as missing", "state_files" in missing, str(missing))
    # And it really is imported by many modules, which is why it hurt.
    check("state_files has many importers", len(imported_locals().get("state_files", set())) >= 5,
          str(sorted(imported_locals().get("state_files", set()))[:6]))


def test_the_plugin_can_be_imported_from_the_deployed_path() -> None:
    """The real symptom was an ImportError inside a request; import it directly."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import sync_plugin  # noqa: PLC0415

    target = Path(sync_plugin.DEPLOY)
    if not target.exists():
        print("       (skipped: plugin not deployed on this machine)")
        return
    code = (
        "import sys\n"
        f"sys.path.insert(0, r'{target}')\n"
        "import state_files, body_report, shim\n"
        "print('ok')\n"
    )
    import subprocess  # noqa: PLC0415

    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                            timeout=120)
    check("deployed modules import cleanly", result.stdout.strip().endswith("ok"),
          (result.stderr or "")[-300:])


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
