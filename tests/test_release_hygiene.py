"""Release hygiene: what a stranger cloning this repo must and must not get.

Every assertion here guards a failure that actually happened while preparing the repo for
publication, not a hypothetical:

* a 9 MB Windows installer sat untracked in `installers/` and would have been committed;
* four Markdown files had stray control bytes (``\\x00`` / ``\\x07``), so git classified them
  as binary and GitHub showed "Binary file not shown" instead of a diff;
* `provider_global/plugin.yaml` said ``0.7.0`` while the plugin and the CN provider said
  ``0.33.0``, and the version test only checked two of the three manifests;
* `README.en.md` still described the retired external bridge (port 8790, `uv run --with`,
  a `workbuddy_bridge` tool) long after the architecture had changed.

Run directly (``python tests/test_release_hygiene.py``) or under pytest.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def _tracked_files() -> list[str]:
    """Paths git would actually commit, or [] when this is not a git checkout."""
    try:
        out = subprocess.run(
            ["git", "ls-files", "-z"],
            cwd=ROOT, capture_output=True, check=True,
        ).stdout.decode("utf-8")
    except (OSError, subprocess.CalledProcessError):
        return []
    return [part for part in out.split("\0") if part]


def _ignored(path: str) -> bool:
    """Whether git ignores a path (checked with `check-ignore`, the real rule)."""
    try:
        result = subprocess.run(
            ["git", "check-ignore", "-q", path],
            cwd=ROOT, capture_output=True,
        )
    except OSError:
        return False
    return result.returncode == 0


def test_installers_are_ignored() -> None:
    """The Windows installer is a 9 MB binary, not source.

    It was untracked-but-not-ignored, which means one `git add -A` publishes it.
    """
    for name in ("installers/workbuddy-switch_0.1.61_x64-setup.exe",):
        check(f"{name} is ignored", _ignored(name), "not covered by .gitignore")


def test_secret_bearing_state_is_ignored() -> None:
    """Files that hold live tokens or per-install secrets must never be committed."""
    for name in (".test-state/shim-token",
                 ".test-state/direct-accounts.json",
                 ".test-state/.workbuddy-device.json",
                 ".test-state/plugin-settings.json",
                 "workbuddy-accounts-cn.json"):
        check(f"{name} is ignored", _ignored(name), "not covered by .gitignore")


def test_no_installer_binaries_are_tracked() -> None:
    """A tracked binary would be published regardless of .gitignore."""
    tracked = _tracked_files()
    if not tracked:
        return  # not a git checkout; nothing to assert
    binaries = [p for p in tracked
                if Path(p).suffix.lower() in {".exe", ".msi", ".dmg", ".pkg"}]
    check("no installer binaries are tracked", not binaries, str(binaries))


def test_no_scratch_scripts_in_the_tree() -> None:
    """A throwaway probe script (`desktop/ui/_p.mjs`) was left behind once already."""
    found = [str(p.relative_to(ROOT)) for p in ROOT.rglob("_p.mjs")]
    check("no _p.mjs scratch script", not found, str(found))


def test_docs_are_text_not_binary() -> None:
    """Control bytes make git call a Markdown file binary, so GitHub hides its diff.

    `docs/DSH-PARITY.md` had three bare NULs where a ``\\0`` escape belonged, and four
    other documents had BEL bytes where ``\\a`` had been mangled. Both read as "Binary
    file ... matches" in grep and as an opaque blob on GitHub.
    """
    offenders: list[str] = []
    for path in sorted(ROOT.glob("docs/*.md")) + [ROOT / "README.md", ROOT / "README.en.md",
                                                   ROOT / "THIRD_PARTY_NOTICES.md"]:
        if not path.is_file():
            continue
        raw = path.read_bytes()
        bad = [byte for byte in raw if byte < 0x20 and byte not in (0x09, 0x0A, 0x0D)]
        if bad:
            offenders.append(f"{path.name}:{sorted(set(bad))}")
    check("no control bytes in published Markdown", not offenders, str(offenders))


def test_every_manifest_agrees_on_the_version() -> None:
    """Three manifests ship together and one had drifted two minor lines behind."""
    import plugin_version

    wanted = f"version: {plugin_version.VERSION}"
    for name in ("plugin.yaml", "provider/plugin.yaml", "provider_global/plugin.yaml"):
        text = (ROOT / name).read_text(encoding="utf-8")
        check(f"{name} carries {plugin_version.VERSION}", wanted in text,
              str(text.splitlines()[:4]))


def test_the_desktop_self_report_carries_the_real_version() -> None:
    """`plugin.js` hard-coded `0.5.2` and every support report from the desktop half was wrong.

    The desktop half cannot read `plugin_version.py` (it runs in the renderer), so the literal is
    unavoidable — but it must be pinned to the single source of truth here instead of drifting.
    """
    import plugin_version

    text = (ROOT / "desktop" / "plugin.js").read_text(encoding="utf-8")
    stale = sorted(set(re.findall(r"version: '(0\.\d+\.\d+)'", text)) - {plugin_version.VERSION})
    check("the desktop self-report states the shipped version", not stale, str(stale))


def test_readme_names_only_tools_that_exist() -> None:
    """`README` once documented `workbuddy_bridge`, which had been renamed away."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    source = (ROOT / "__init__.py").read_text(encoding="utf-8")
    documented = set(re.findall(r"`(workbuddy_[a-z_]+)`", readme))
    missing = sorted(name for name in documented if f'"{name}"' not in source)
    check("every documented tool is registered", not missing, str(missing))


def test_readmes_do_not_describe_the_retired_bridge() -> None:
    """Port 8790 and `uv run --with workbuddy2api` are the architecture that was deleted."""
    for name in ("README.md", "README.en.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        for stale in ("8790", "uv run --with", "workbuddy_bridge", "WORKBUDDY_PORT",
                      "WORKBUDDY_AUTOSTART"):
            check(f"{name} has no {stale}", stale not in text, "stale architecture")


def test_readme_commands_exist_in_the_cli() -> None:
    """A README command that is not a subcommand is a lie the user discovers by typing it."""
    import workbuddy_cli

    known = {name for name, _ in workbuddy_cli._SUBCOMMANDS}
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    used = set(re.findall(r"hermes workbuddy ([a-z]+)", readme))
    unknown = sorted(used - known)
    check("every documented subcommand exists", not unknown, str(unknown))


def test_catalog_is_valid_json_with_models() -> None:
    """An empty or unparseable seed would leave the model table with no multipliers."""
    data = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
    check("catalog.json is a non-empty object", isinstance(data, dict) and bool(data),
          type(data).__name__)


def test_pytest_config_keeps_timeout_optional() -> None:
    """`pytest-timeout` must stay optional: the suite also runs as plain scripts."""
    text = (ROOT / "pytest.ini").read_text(encoding="utf-8")
    check("testpaths points at tests", "testpaths = tests" in text, text[:80])
    check("the optional-dependency rule is written down",
          "绝不能变成硬依赖" in text or "optional" in text.lower(), "no note")


def main() -> int:
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        try:
            test()
        except AssertionError as exc:
            print(f"FAIL {test.__name__}: {exc}")
            return 1
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
