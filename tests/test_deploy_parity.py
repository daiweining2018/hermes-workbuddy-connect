"""What the source tree has, the deployed plugin must have.

This is the third time a hand-maintained deploy list has left something behind:

* `state_files.py` — a new module nobody listed, so every chat request 500'd with ModuleNotFoundError
  while the source tree was green and every test passed;
* `provider_global/` — the international provider's own package, which
  `provider_install.global_source_dir()` points straight at, so the global provider could not be
  installed from a deployed copy.

Both were found by accident, one of them by a user. So this test compares the two trees directly:
every file that belongs in the plugin must exist in the deploy directory with identical bytes.

Files that legitimately do NOT deploy are listed explicitly, with a reason — not filtered by a glob
pattern that could silently widen.
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
import sync_plugin  # noqa: E402


PASSED: list[str] = []

#: Directories whose contents stay in the repo. Each with the reason it is not shipped.
NOT_DEPLOYED = {
    "tests": "the shipped plugin does not run its own test suite",
    "scripts": "development tooling, run from the repo",
    "docs": "documentation for the repo, not loaded by the host",
    ".git": "version control",
    ".test-state": "audit scratch space",
    "__pycache__": "byte-code cache",
    "node_modules": "build-time dependency",
    ".pytest_cache": "test-runner cache, recreated on every run",
    ".ruff_cache": "linter cache, recreated by the next `ruff check`",
    ".venv": "local virtualenv",
    # The repo now lives inside a folder that also holds hand-made WorkBuddy artifacts:
    # the installers, the portable build, account exports and offline render snapshots.
    # They sit beside the plugin rather than belong to it, so `rglob` must not treat them
    # as plugin content — otherwise installers/ (9 MB) reports as "not shipped".
    "dsh-connect-workbuddy-main": "upstream TypeScript source, kept for reference",
    "artifacts": "offline render snapshots and payload dumps, local reference",
    "installers": "packaged builds of the WorkBuddy app, not plugin files",
}


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def deploy_dir() -> Path | None:
    """Where the plugin installs to, derived the same way `sync_plugin` does.

    ``None`` means "not deployed on this machine", which is the normal state for a
    fresh clone. Every caller must treat that as *skip*, not *fail*: a stranger who
    runs ``pytest`` right after ``git clone`` has no deploy directory yet, and the
    first thing they see must not be a red suite. The parity guarantees that only
    make sense against a real deploy are asserted by `sync_plugin.py` itself and by
    `tests/test_deploy_complete.py`, which is explicit about the distinction.
    """
    target = getattr(sync_plugin, "DEPLOY", None)
    if target is None:
        return None
    target = Path(target)
    return target if target.is_dir() else None


def shipped_files() -> list[Path]:
    """Every repo file that is supposed to reach the deployed plugin."""
    out: list[Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        top = rel.parts[0]
        if top in NOT_DEPLOYED:
            continue
        # Repository configuration, not plugin content.
        if rel.name in (".gitignore", ".gitattributes", ".editorconfig", "pytest.ini"):
            continue
        if path.suffix in (".pyc", ".pyo", ".log", ".tmp"):
            continue
        if path.name.startswith(".tmp") or path.name.endswith(".tmp"):
            continue
        out.append(rel)
    return sorted(out)


def test_every_shipped_file_reaches_the_deploy() -> None:
    target = deploy_dir()
    if target is None:
        return  # not deployed on this machine (fresh clone): nothing to compare
    missing = [str(rel) for rel in shipped_files() if not (target / rel).is_file()]
    check("nothing is left behind", not missing, "; ".join(missing[:12]))


def test_the_deployed_copies_are_identical() -> None:
    target = deploy_dir()
    if target is None:
        return  # not deployed on this machine (fresh clone): nothing to compare
    differing = []
    for rel in shipped_files():
        remote = target / rel
        if not remote.is_file():
            continue
        if hashlib.sha256(rel.read_bytes()).digest() != hashlib.sha256(remote.read_bytes()).digest():
            differing.append(str(rel))
    check("deployed bytes match the source", not differing, "; ".join(differing[:12]))


def test_the_global_provider_package_is_deployed() -> None:
    """The specific miss: provider_install points at this directory by name."""
    check("provider_global is in TREES", "provider_global" in sync_plugin.TREES,
          str(sync_plugin.TREES))
    target = deploy_dir()
    if target is None or not target.is_dir():
        return
    package = target / "provider_global"
    check("the directory is deployed", package.is_dir(), str(package))
    if package.is_dir():
        for name in ("__init__.py", "plugin.yaml", "catalog-global.json"):
            check(f"{name} is deployed", (package / name).is_file(), name)


def test_every_tree_in_the_sync_list_exists() -> None:
    """A name in TREES that is not a real directory is a silent no-op."""
    for tree in sync_plugin.TREES:
        check(f"{tree} exists in the repo", (ROOT / tree).is_dir(), tree)


def test_every_python_module_is_deployed() -> None:
    """The `state_files` regression: modules are discovered, not listed."""
    target = deploy_dir()
    if target is None or not target.is_dir():
        return
    missing = [p.name for p in ROOT.glob("*.py")
               if sync_plugin.is_plugin_module(p) and not (target / p.name).is_file()]
    check("every top-level module ships", not missing, "; ".join(missing[:10]))


def test_the_desktop_marker_never_goes_stale() -> None:
    """The marker must describe the bundle that was just written, not its input.

    `sync_plugin.py` reads `plugins/<id>/desktop/plugin.js` and writes the bundled
    result to `desktop-plugins/<id>/plugin.js`. The marker used to stamp the *input*
    file's mtime, so it landed a build behind the output. The app compares the marker
    against the bundle to decide whether to reload, concluded "already current", and
    kept rendering the previous build — a UI fix would ship, every test would pass,
    and the screen would not change until the plugin was reloaded by hand.

    Only assertable on a real deploy: it compares two files on disk.
    """
    desktop = Path.home() / "AppData/Local/hermes/desktop-plugins" / sync_plugin.PLUGIN_ID
    marker_path = desktop / ".hermes-package.json"
    bundle = desktop / "plugin.js"
    if not (marker_path.is_file() and bundle.is_file()):
        return

    import json
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    check("the marker names the package", marker.get("package") == sync_plugin.PLUGIN_ID)
    stamped = marker.get("sourceMtimeMs")
    check("the marker carries a timestamp", isinstance(stamped, (int, float)), repr(stamped))

    bundle_ms = bundle.stat().st_mtime * 1000.0
    # A marker older than the bundle is the bug. Equal is the healthy case (stamped
    # from the same write); newer would mean the marker ran ahead of a rebuild, which
    # would suppress the next reload instead — so pin it to the bundle, within fs
    # timestamp granularity.
    check("the marker is not older than the bundle it describes",
          float(stamped) >= bundle_ms - 1000.0,
          f"marker={stamped} bundle={bundle_ms}")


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
