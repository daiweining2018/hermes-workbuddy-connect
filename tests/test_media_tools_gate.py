"""The two spending tools must be opt-in, and the gate must fail closed.

`workbuddy_image` and `workbuddy_video` were registered unconditionally. Both bill credits
per call; nothing let a user withdraw them. Upstream defaults them off
(`imageToolEnabled?.(region) ?? false`) because an absent preference is not consent for a
tool that spends money.

Three properties, each preventing a concrete failure:

* `absent` is off — a missing key must not register a spending tool;
* an unreadable settings file is off — a broken file must never enable one;
* the switch and the registration read the same keys, so turning one off withdraws the
  tool rather than hiding a button.

Isolation note: `shim.settings_path()` resolves `~/.workbuddy2api` and IGNORES
`WORKBUDDY_STATE_DIR`. The first version of this test relied on that variable and therefore
wrote to the real settings file — which is exactly how a test leaves a spending tool enabled
on a developer's machine. Every test here replaces `shim.settings_path` instead.
"""

from __future__ import annotations

import contextlib
import importlib.util
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


@contextlib.contextmanager
def sandbox():
    """Point `shim` at a throwaway settings file and restore it afterwards.

    `settings_path` is the function every read and write goes through, so replacing it is
    the only isolation that actually holds.
    """
    import shim

    directory = Path(tempfile.mkdtemp(prefix="wb-gate-"))
    original = shim.settings_path
    shim.settings_path = lambda: directory / "shim-settings.json"
    try:
        yield directory
    finally:
        shim.settings_path = original


def load_plugin():
    """Import the plugin package by path; its directory name is not importable."""
    spec = importlib.util.spec_from_file_location("wb_plugin_under_test", ROOT / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_absent_means_off() -> None:
    with sandbox():
        plugin = load_plugin()
        gates = plugin._media_tools_enabled()
    check("a fresh install registers neither tool",
          gates == {"image": False, "video": False}, str(gates))


def test_the_switch_is_read_from_the_same_store() -> None:
    with sandbox():
        import shim

        shim.save_settings({"image_tool": True})
        plugin = load_plugin()
        after_image = plugin._media_tools_enabled()
        check("enabling image is seen", after_image["image"] is True, str(after_image))
        check("video stays off", after_image["video"] is False, str(after_image))

        shim.save_settings({"video_tool": True, "image_tool": False})
        after_video = plugin._media_tools_enabled()
        check("enabling video is seen", after_video["video"] is True, str(after_video))
        check("disabling image is seen", after_video["image"] is False, str(after_video))


def test_an_unreadable_config_fails_closed() -> None:
    """A broken settings read must never enable a spending tool."""
    plugin = load_plugin()
    real = sys.modules.get("shim")
    try:
        class Broken:
            @staticmethod
            def settings():
                raise OSError("settings unreadable")

        sys.modules["shim"] = Broken
        gates = plugin._media_tools_enabled()
    finally:
        if real is not None:
            sys.modules["shim"] = real
        else:
            sys.modules.pop("shim", None)
    check("both stay off when the read fails",
          gates == {"image": False, "video": False}, str(gates))


def test_the_registration_path_is_gated() -> None:
    """Guards the source: the media tools must not return to the unconditional loop."""
    source = (ROOT / "__init__.py").read_text(encoding="utf-8")
    check("the gate helper exists", "_media_tools_enabled" in source, "no helper")
    check("image is registered conditionally", 'if media["image"]:' in source, "image not gated")
    check("video is registered conditionally", 'if media["video"]:' in source, "video not gated")
    loop_start = source.index("for name, schema, handler, emoji in (")
    loop_end = source.index("):", loop_start)
    loop_body = source[loop_start:loop_end]
    check("image is not in the unconditional loop",
          "workbuddy_image" not in loop_body, "image still unconditional")
    check("video is not in the unconditional loop",
          "workbuddy_video" not in loop_body, "video still unconditional")


def test_the_defaults_are_documented_as_off() -> None:
    import shim

    check("image_tool defaults off", shim.DEFAULT_SETTINGS.get("image_tool") is False,
          str(shim.DEFAULT_SETTINGS.get("image_tool")))
    check("video_tool defaults off", shim.DEFAULT_SETTINGS.get("video_tool") is False,
          str(shim.DEFAULT_SETTINGS.get("video_tool")))


def test_the_sandbox_does_not_touch_the_real_file() -> None:
    """The regression that bit me: a test writing to the user's real settings."""
    import shim

    real_path = shim.settings_path()
    real_before = real_path.read_text(encoding="utf-8") if real_path.exists() else ""
    with sandbox():
        shim.save_settings({"image_tool": True, "video_tool": True})
    real_after = real_path.read_text(encoding="utf-8") if real_path.exists() else ""
    check("the real settings file is untouched", real_before == real_after,
          f"{len(real_before)} -> {len(real_after)} bytes")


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
