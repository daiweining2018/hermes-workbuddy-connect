"""The image tool must accept its own arguments, and edits must reach the edit endpoint.

Two defects found by reading the module:

1. **`handle_image` validated against the VIDEO argument set.** `_clean_video_args`/`VIDEO_ARGS`
   were added for the video tool in round 47 and the image handler picked them up. With the video
   set now strict, a valid image call (`size`, `n`, `image`) would be refused as unknown — and the
   error would list the VIDEO parameters, which is worse than the refusal.

2. **`IMAGE_EDITS_PATH` was dead code.** An edit request silently became a text-to-image
   generation: the user asked to change an existing image and got a new one, with no error
   explaining it.

The two argument sets are deliberately separate. Sharing one is what caused the first defect.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def load_plugin():
    spec = importlib.util.spec_from_file_location("wb_image_under_test", ROOT / "__init__.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_image_tool_accepts_its_own_arguments() -> None:
    plugin = load_plugin()
    for args in ({"prompt": "x"}, {"prompt": "x", "size": "1024x1024"},
                 {"prompt": "x", "n": 2}, {"prompt": "x", "model": "m"},
                 {"prompt": "x", "image": "http://host/a.png"}):
        check(f"{sorted(args)} is clean",
              plugin._unknown_arg(args, plugin.IMAGE_ARGS) is None,  # noqa: SLF001
              str(plugin._unknown_arg(args, plugin.IMAGE_ARGS)))  # noqa: SLF001


def test_the_image_tool_still_rejects_junk() -> None:
    plugin = load_plugin()
    check("a bogus key is named",
          plugin._unknown_arg({"prompt": "x", "bogus": 1}, plugin.IMAGE_ARGS) == "bogus",  # noqa: SLF001
          str(plugin._unknown_arg({"prompt": "x", "bogus": 1}, plugin.IMAGE_ARGS)))  # noqa: SLF001


def test_the_two_argument_sets_are_distinct() -> None:
    """Sharing one set is what made the image handler reject its own options."""
    plugin = load_plugin()
    check("they differ", plugin.IMAGE_ARGS != plugin.VIDEO_ARGS,  # noqa: SLF001
          f"image={sorted(plugin.IMAGE_ARGS)} video={sorted(plugin.VIDEO_ARGS)}")  # noqa: SLF001
    check("image has size, video does not", "size" in plugin.IMAGE_ARGS  # noqa: SLF001
          and "size" not in plugin.VIDEO_ARGS,  # noqa: SLF001
          f"image={sorted(plugin.IMAGE_ARGS)}")  # noqa: SLF001
    check("video has seconds, image does not", "seconds" in plugin.VIDEO_ARGS  # noqa: SLF001
          and "seconds" not in plugin.IMAGE_ARGS,  # noqa: SLF001
          f"video={sorted(plugin.VIDEO_ARGS)}")  # noqa: SLF001


def test_the_schema_declares_the_edit_parameter() -> None:
    plugin = load_plugin()
    properties = plugin._IMAGE_SCHEMA["parameters"]["properties"]  # noqa: SLF001
    check("image is declared", "image" in properties, str(sorted(properties)))
    check("it is a string", properties["image"].get("type") == "string",
          str(properties["image"]))


def test_the_edit_path_is_used_when_an_image_is_given() -> None:
    """Guards the branch: the endpoint, not just the parameter, has to change."""
    source = (ROOT / "upstream.py").read_text(encoding="utf-8")
    check("editing is decided from the parameter", 'editing = bool(str(image or "").strip())' in source,
          "no edit branch")
    check("the edit endpoint is selected",
          "endpoint = IMAGE_EDITS_PATH if editing else IMAGE_GENERATIONS_PATH" in source,
          "the endpoint does not depend on the mode")
    check("the source image is carried", 'payload["image"] = str(image).strip()' in source,
          "the image is not put on the wire")
    check("the mode is reported", '"mode": "edit" if editing else "generate"' in source,
          "the caller cannot tell which ran")


def test_the_edit_path_is_no_longer_dead_code() -> None:
    """`IMAGE_EDITS_PATH` existed and was referenced by nothing."""
    source = (ROOT / "upstream.py").read_text(encoding="utf-8")
    mentions = source.count("IMAGE_EDITS_PATH")
    check("the constant is referenced more than once", mentions >= 2,
          f"mentions={mentions} (definition only)")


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
