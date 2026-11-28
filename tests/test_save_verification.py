"""A settings save must report failure, and verify what it wrote.

The defect was worse than the audit named. The code was:

```python
try:
    state_files.write_json(settings_path(), current, indent=2)
except OSError:
    pass                      # ← failure swallowed
return current                # ← returns the intended state as if written
```

A full disk, a permission problem, a locked file — the caller got `current` back and believed the
setting was saved. **The function lied when it failed**, and the next read would disagree with
nothing to explain why.

Now a failure is reported, and a success is read back. Read-back catches the case where the write
returned without raising but the file holds something else — which is exactly the class of failure
a swallowed exception was hiding.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import shim  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def sandbox():
    fixed = Path(tempfile.mkdtemp(prefix="wb-save-"))
    original = shim.settings_path
    shim.settings_path = lambda: fixed / "settings.json"
    return fixed, original


def test_a_successful_save_says_so() -> None:
    fixed, original = sandbox()
    try:
        result = shim.save_settings({"poll_interval_ms": 120000})
    finally:
        shim.settings_path = original
    check("saved is true", result.get("saved") is True, str(result.get("saved")))
    check("the value is echoed", result.get("poll_interval_ms") == 120000,
          str(result.get("poll_interval_ms")))
    check("the file exists", (fixed / "settings.json").is_file(), "nothing was written")


def test_a_failed_write_is_reported() -> None:
    """The defect: this returned a normal-looking result."""
    fixed, original = sandbox()
    # A path whose parent is a FILE cannot be created, so the write raises.
    blocker = fixed / "settings.json"
    blocker.write_text("{}", encoding="utf-8")
    shim.settings_path = lambda: blocker / "deeper" / "s.json"
    try:
        result = shim.save_settings({"poll_interval_ms": 60000})
    finally:
        shim.settings_path = original
    check("saved is false", result.get("saved") is False, str(result.get("saved")))
    check("an error is given", bool(result.get("error")), str(result.get("error")))
    check("the error is readable", "设置" in str(result.get("error")), str(result.get("error")))


def test_an_unknown_key_is_still_ignored() -> None:
    """The allow-list behaviour must not change."""
    fixed, original = sandbox()
    try:
        result = shim.save_settings({"not_a_real_setting": 1})
        stored = shim.settings()
    finally:
        shim.settings_path = original
    check("the save reports success", result.get("saved") is True, str(result.get("saved")))
    check("the unknown key is not stored", "not_a_real_setting" not in stored,
          str("not_a_real_setting" in stored))


def test_only_the_named_keys_are_compared() -> None:
    """`settings()` fills defaults; a default the caller never mentioned is not a discrepancy."""
    check("equal dicts", shim._settings_differ({"a": 1}, {"a": 1, "b": 2}) is False,  # noqa: SLF001
          "a default was treated as a difference")
    check("a real difference", shim._settings_differ({"a": 1}, {"a": 2}) is True,
          "a changed value was not noticed")
    check("a missing key", shim._settings_differ({"a": 1}, {}) is True,
          "a missing key was not noticed")
    check("not a dict", shim._settings_differ({"a": 1}, None) is True,
          "a non-dict was accepted")


def test_the_swallow_is_gone() -> None:
    """Guards the source: the silent `except OSError: pass` must not come back."""
    source = (ROOT / "shim.py").read_text(encoding="utf-8")
    start = source.index("def save_settings(")
    body = source[start:start + 2000]
    check("no silent pass", "except OSError:\n        pass" not in body,
          "the failure is swallowed again")
    check("it reports saved", '"saved": False' in body, "no failure return")
    check("it reads back", "_settings_differ" in body, "no read-back verification")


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
