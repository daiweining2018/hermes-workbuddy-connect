"""`workbuddy_status` 的每一行都必须来自真正拥有该字段的生产者。

真实故障：状态行原文读的是 `shim.status()` 的 `backend` / `authenticated` /
`token_valid` / `uptime_seconds`，而这四个键 `shim.status()` 从来没返回过。
`state.get(k)` 于是永远得到 None，`'已登录' if None else '未登录'` 就固定输出
「未登录｜令牌失效｜运行 ?」——在凭据正常、8 个账号都能用的机器上。

这类缺陷的共性是「缺失被读成了否定」，所以这里守的不是某个字符串，而是
「handle_status 里出现的每个 shim.status() 键，都必须真的在返回值里」。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import shim  # noqa: E402

PASSED: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{label}: {detail}" if detail else label)
    PASSED.append(label)


def _status_block() -> str:
    text = (ROOT / "__init__.py").read_text(encoding="utf-8")
    start = text.index("def handle_status(")
    end = text.index("\ndef ", start + 1)
    return text[start:end]


def test_every_key_read_off_shim_status_really_exists() -> None:
    """`state.get('x')` 在 x 不存在时返回 None——这不能当成「否」。"""
    live = shim.status()
    block = _status_block()
    # `state['base_url']` 这种直接取键写法同样要被覆盖。
    keys = set(re.findall(r"state\.get\(['\"](\w+)['\"]", block))
    keys |= set(re.findall(r"state\[['\"](\w+)['\"]\]", block))
    missing = sorted(key for key in keys if key not in live)
    check("no key is invented on shim.status()", not missing,
          f"missing {missing}; live keys are {sorted(live)}")


def test_the_line_derives_credential_state_from_its_owner() -> None:
    """鉴权只能由 `pool.credential_health()` 说，不能由缺键的 dict 说。"""
    block = _status_block()
    check("credential state comes from the health probe", "credential_health" in block)
    check("the accounts view is what names the backend", "accounts_view" in block)


def test_a_missing_answer_is_not_reported_as_a_negative() -> None:
    """缺数据要报「未知」，不能报「未登录/失效」。"""
    block = _status_block()
    check("unknown is spelled out", "未知" in block,
          "a status line with no 未知 branch will silently print a negative")
    for banned in ("'已登录' if state.get", "'有效' if state.get"):
        check(f"{banned} is gone", banned not in block,
              "a missing key would be printed as a definite answer again")


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    print("---", "ok" if not failures else f"{failures} failure(s)")
    sys.exit(1 if failures else 0)
