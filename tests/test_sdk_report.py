"""`sdk_report()` 每一行报的是什么，以及它跟 DSH 同名列的对应关系。

这份用例存在的理由是踩过一次：`sdk.bundle` 曾填成 `plugin_version.VERSION`，
于是 SDK 页那一行显示 `0.33.0`——看着像 SDK 版本，实际答的是插件版本。上游的
`bundle` 拼的是 `platform-arch`（`win32-x64`），回答"这份 SDK 是给哪个宿主编译的"。
渲染测试发现不了这件事，因为它的夹具里也写着 `0.33.0`；夹具和代码犯了同一个错，
断言就只会互相点头。所以语义要在这里、对着真正的产出函数验。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import device  # noqa: E402

PASSED: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{label}: {detail}" if detail else label)
    PASSED.append(label)


def test_bundle_is_a_host_triple_not_a_plugin_version() -> None:
    """`sdk.bundle` 回答"给哪个宿主编译"，所以它必须是 `platform-arch` 的形状。"""
    sdk = device.sdk_report()["sdk"]
    check("bundle is present even with the switch off", sdk["bundle"] != "", sdk)
    check("bundle looks like platform-arch",
          re.fullmatch(r"[a-z0-9]+-[a-z0-9]+", sdk["bundle"]) is not None
          and sdk["bundle"].count("-") == 1, sdk["bundle"])
    # 版本号是 dotted numeric；出现在这里就说明又填回了插件版本。
    check("bundle is not a dotted version", not re.fullmatch(r"\d+(\.\d+)+", sdk["bundle"]),
          sdk["bundle"])


def test_bundle_agrees_with_the_platform_and_arch_fields() -> None:
    """三个字段是同一件事的三种写法，对不上就说明有一处没走映射。"""
    sdk = device.sdk_report()["sdk"]
    check("bundle is built from the platform and arch fields",
          sdk["bundle"] == f"{sdk['platform']}-{sdk['arch']}",
          f"{sdk['bundle']} vs {sdk['platform']}-{sdk['arch']}")


def test_arch_uses_the_node_spelling() -> None:
    """`AMD64` 和 `x64` 是同一台机器；三元组只用后者。"""
    sdk = device.sdk_report()["sdk"]
    check("arch is a node-style name", sdk["arch"] in ("x64", "arm64", "ia32", "unknown"),
          sdk["arch"])


def test_runtime_reports_the_real_host() -> None:
    """运行时这一行报的是这台机器上真实发出设备头的宿主，不是抄来的版本号。"""
    sdk = device.sdk_report()["sdk"]
    check("runtime names the python that is running", sdk["runtime"].startswith("python "),
          sdk["runtime"])
    check("runtime carries a real version", re.search(r"\d+\.\d+", sdk["runtime"]) is not None,
          sdk["runtime"])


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
