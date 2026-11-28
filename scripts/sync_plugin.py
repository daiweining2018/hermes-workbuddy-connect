"""Copy this repo into the live Hermes plugin dirs and refresh the desktop marker.

Run it after ANY change to a Python module, `plugin.js`, or a shipped file. A
module that is edited but not synced is the exact failure this script exists to
prevent: the running shim keeps importing the old copy and every fix in it looks
like it did nothing.

    python scripts/sync_plugin.py

The desktop half is loaded from `desktop-plugins/<id>/plugin.js`, with a
`.hermes-package.json` marker pointing back at the deployed source dir; the app
compares the marker's mtime against the file, so the marker has to be rewritten
in the same pass or the UI keeps serving the previous bundle.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOME = Path.home()
#: Hermes' own home. `HERMES_HOME` wins when set (Hermes sets it for plugins and a
#: custom install location is the documented way to relocate it); otherwise the
#: per-platform default. Hardcoding the Windows path meant a clone on Linux or macOS
#: deployed into `~/AppData/Local/hermes`, which nothing reads.
HERMES = Path(os.environ.get("HERMES_HOME") or (HOME / "AppData/Local/hermes"))
PLUGIN_ID = "hermes-workbuddy-connect"
DEPLOY = HERMES / "plugins" / PLUGIN_ID
DESKTOP = HERMES / "desktop-plugins" / PLUGIN_ID

#: Non-Python resources, which a glob cannot enumerate by extension.
RESOURCES = [
    "plugin.yaml",
    "catalog.json",
    "README.md",
    "README.en.md",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
]


# Both the sync copy step and the two deploy tests ask this module what ships, so the
# answer lives here once: a scratch `_probe.py` in the repo root used to be copied in
# and then imported by `test_fresh_install.py`, failing the suite from inside the
# deployed plugin. Underscore-prefixed and `test_*` files are not plugin modules.
def is_plugin_module(path: Path) -> bool:
    """Whether a root-level `.py` is part of the plugin rather than a scratch file.

    `__init__.py` is a package entry point, not a scratch file: it happens to
    start with an underscore, and the old rule dropped it on that basis, so a
    change to the plugin's own `__init__.py` never reached the deploy directory
    and the deploy-parity test caught the two copies disagreeing.
    """
    name = path.name
    if name == "__init__.py":
        return True
    return not name.startswith("_") and not name.startswith("test_")


def _python_modules() -> list[str]:
    """Every top-level `.py` in the repo, discovered rather than listed.

    This was a hand-maintained list, and a new module that nobody remembered to add
    stayed behind: `state_files.py` shipped in the source, was imported by fourteen
    files, and did not exist in the deployed plugin — so every chat request answered
    500 with `ModuleNotFoundError` while the source tree was green and every test
    passed. Discovery removes the class of mistake; the deploy step now also fails
    if a module imports something the plugin directory does not contain.

    Discovery is only safe while it finds *modules*; `is_plugin_module` is what draws
    that line, and the deploy tests import it instead of re-deriving the rule.
    """
    here = Path(__file__).resolve().parent.parent
    found = sorted(path.name for path in here.glob("*.py") if is_plugin_module(path))
    return found


FILES = _python_modules() + RESOURCES
#: Whole directories copied as-is. `provider_global` is the international provider's own package —
#: provider_install.global_source_dir() points straight at it, so leaving it out meant the global
#: provider could not be installed from a deployed copy while the source tree worked. Same class of
#: mistake as the hand-maintained FILES list: enumerate the trees, then verify what landed.
TREES = ["dashboard", "desktop", "provider", "provider_global", "native"]

#: `native/` is the Turing Shield worker (`native/turing-sdk/worker.cjs`). It is a
#: tree rather than a single file because the SDK worker may gain siblings, and a
#: hand-listed copy step is exactly how `state_files.py` once shipped everywhere
#: except the deploy directory. Without it the deployed plugin resolves the SDK
#: directory correctly and then reports `no-worker` — a symptom that points at the
#: install rather than at packaging, so nobody looks here.

#: Desktop-half modules bundled into plugin.js. The app loads the desktop half as a
#: single file, so a relative `import` would not resolve — these are inlined instead,
#: wrapped in one IIFE that exposes only `mountCard`.
UI_BUNDLE = ["desktop/ui/upstream-locales.js", "desktop/ui/react-lite.js",
             "desktop/ui/qr.js", "desktop/ui/card.js"]


def bundle_ui(plugin_text: str) -> str:
    """Inline the UI modules into plugin.js, exposing `WORKBUDDY_CARD_UI`."""
    parts: list[str] = []
    for relative in UI_BUNDLE:
        source = REPO / relative
        if not source.is_file():
            return plugin_text  # nothing to bundle; the card page stays unregistered
        code = source.read_text(encoding="utf-8")
        lines = []
        for line in code.splitlines():
            stripped = line.strip()
            if stripped.startswith("import ") or stripped.startswith("} from '"):
                continue
            if stripped.startswith("export default "):
                lines.append(line.replace("export default ", "", 1))
                continue
            if stripped.startswith("export function "):
                lines.append(line.replace("export function ", "function ", 1))
                continue
            if stripped.startswith("export const "):
                lines.append(line.replace("export const ", "const ", 1))
                continue
            if stripped.startswith("export {"):
                continue
            lines.append(line)
        parts.append("// ── inlined from " + relative + " ──\n" + "\n".join(lines))

    # The card's look lives in a 144KB stylesheet; inline it as a string so the
    # renderer needs no fetch and no extra file.
    css_file = REPO / "desktop/ui/upstream-card.css"
    extra_file = REPO / "desktop/ui/card-extra.css"
    css = css_file.read_text(encoding="utf-8") if css_file.is_file() else ""
    # Our overrides are appended AFTER the verbatim upstream stylesheet: the upstream
    # file stays byte-identical (re-copyable), and our layout decisions win.
    if extra_file.is_file():
        css += "\n" + extra_file.read_text(encoding="utf-8")
    css_literal = json.dumps(css)

    bundle_lines = ["const WORKBUDDY_CARD_UI = (() => {",
                    "const WORKBUDDY_CARD_CSS = " + css_literal + ";",
                    "\n\n".join(parts),
                    "return { mountCard, css: WORKBUDDY_CARD_CSS }",
                    "})();"]
    bundle = "\n".join(bundle_lines) + "\n"

    marker = "const ID = 'hermes-workbuddy-connect'"
    if marker not in plugin_text:
        return plugin_text
    return plugin_text.replace(marker, bundle + "\n" + marker, 1)


def main() -> int:
    if not DEPLOY.is_dir():
        print(f"! plugin dir missing: {DEPLOY}", file=sys.stderr)
        return 1

    copied = 0
    for name in FILES:
        src = REPO / name
        if not src.exists():
            print(f"  skip missing {name}")
            continue
        shutil.copy2(src, DEPLOY / name)
        copied += 1

    for tree in TREES:
        src = REPO / tree
        if not src.is_dir():
            continue
        dst = DEPLOY / tree
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        copied += 1

    plugin_js = DEPLOY / "desktop" / "plugin.js"
    if not plugin_js.exists():
        print(f"! plugin.js missing at {plugin_js}", file=sys.stderr)
        return 1
    DESKTOP.mkdir(parents=True, exist_ok=True)
    # The app loads the desktop half as ONE file, so the UI modules are inlined here
    # rather than imported (a relative import would not resolve in the renderer).
    bundled = bundle_ui(plugin_js.read_text(encoding="utf-8"))
    target = DESKTOP / "plugin.js"
    target.write_text(bundled, encoding="utf-8")
    print(f"plugin.js bytes: {len(bundled.encode('utf-8'))} (card bundled: "
          f"{'yes' if 'WORKBUDDY_CARD_UI' in bundled else 'no'})")

    # Older versions of this script copied `ui/` verbatim next to plugin.js. Nothing reads it
    # any more — every module it held is inlined into plugin.js — and the stale copies are worse
    # than dead weight: the dates on them say "November 25th", so a bug hunt that greps this
    # directory reads a week-old react-lite and concludes the fix never shipped. Remove it.
    stale_ui = DESKTOP / "ui"
    if stale_ui.is_dir():
        shutil.rmtree(stale_ui)
        print("removed stale ui/ beside plugin.js (everything is inlined)")
    marker = {
        "package": PLUGIN_ID,
        "source": str(DEPLOY / "desktop"),
        # The marker's whole job is to tell the app "this bundle is current, do not reload".
        # It must therefore describe the file just written — `target` — not `plugin_js`,
        # which is the DEPLOY copy read as input a few lines above and still carries the
        # pre-copy mtime. Stamping the input's mtime made the marker older than the bundle,
        # so the app kept serving the previous render and every UI fix looked like a no-op
        # until the plugin was reloaded by hand.
        "sourceMtimeMs": target.stat().st_mtime * 1000.0,
    }
    (DESKTOP / ".hermes-package.json").write_text(json.dumps(marker, indent=2), encoding="utf-8")

    print(f"synced {copied} entries -> {DEPLOY}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
