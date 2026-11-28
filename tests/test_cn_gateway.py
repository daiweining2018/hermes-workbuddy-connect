"""CN 网关允许名单：对应上游 `cn-gateway.ts` 的行为约定。

锚点是上游那四条规则：缺省回落默认、只认 https、按可注册域放行、拒绝必须说出来。
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import cn_gateway as g  # noqa: E402

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def test_absent_and_blank_fall_back_to_default() -> None:
    for value in (None, "", "   "):
        result = g.resolve(value)
        check(
            f"blank({value!r}) is the default",
            result["ok"] and result["base"] == g.CN_GATEWAY_DEFAULT and result["overridden"] is False,
            str(result),
        )


def test_bare_host_gets_https() -> None:
    result = g.resolve("wb.tencentbuddy.com")
    check("bare host accepted", result["ok"] and result["base"] == "https://wb.tencentbuddy.com", str(result))
    check("bare host marked overridden", result.get("overridden") is True)


def test_http_is_rejected_as_insecure() -> None:
    result = g.resolve("http://wb.tencentbuddy.com")
    check("http rejected", result["ok"] is False and result["reason"] == "insecure", str(result))


def test_lookalike_domain_is_rejected() -> None:
    for value in ("https://wb.tencentbuddy.com.evil.example", "https://tencentbuddy.com.evil.example"):
        result = g.resolve(value)
        check(f"lookalike rejected {value}", result["ok"] is False and result["reason"] == "unknown-host", str(result))


def test_subdomain_of_a_brand_is_allowed() -> None:
    for value in ("copilot.internal.tencentbuddy.com", "https://copilot.internal.tencentbuddy.com"):
        result = g.resolve(value)
        check(f"subdomain allowed {value}", result["ok"] is True, str(result))


def test_rejection_echoes_the_value() -> None:
    result = g.resolve("https://evil.example")
    check("rejection echoes value", result.get("value") == "https://evil.example", str(result))


def test_override_round_trip_and_clear() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            saved = g.save_override("wb.tencentbuddy.com")
            check("save accepted", saved["ok"] is True, str(saved))
            check("file exists", (Path(tmp) / "cn-gateway.json").is_file())
            check("configured reads it back", g.base() == "https://wb.tencentbuddy.com", g.describe())

            cleared = g.save_override("")
            check("clear accepted", cleared.get("cleared") is True, str(cleared))
            check("back to default", g.base() == g.CN_GATEWAY_DEFAULT, g.describe())
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_invalid_override_is_not_written() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            saved = g.save_override("https://evil.example")
            check("invalid save refused", saved["ok"] is False and saved["reason"] == "unknown-host", str(saved))
            check("nothing written", not (Path(tmp) / "cn-gateway.json").exists())
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_env_override_wins_and_candidates_start_there() -> None:
    os.environ["WORKBUDDY_CN_BASE"] = "www.workbuddy.cn"
    try:
        check("env wins", g.base() == "https://www.workbuddy.cn", g.describe())
        order = g.candidates()
        check("user host first", order[0] == "https://www.workbuddy.cn", str(order))
        check("default still reachable as a fallback", g.CN_GATEWAY_DEFAULT in order, str(order))
        check("no duplicates", len(order) == len(set(order)), str(order))
    finally:
        os.environ.pop("WORKBUDDY_CN_BASE", None)


def test_bad_env_is_reported_not_silently_used() -> None:
    os.environ["WORKBUDDY_CN_BASE"] = "https://evil.example"
    try:
        result = g.configured()
        check("bad env reported", result["ok"] is False and result["reason"] == "unknown-host", str(result))
        check("base still safe", g.base() == g.CN_GATEWAY_DEFAULT, g.base())
        check("describe mentions the rejection", "被拒绝" in g.describe(), g.describe())
    finally:
        os.environ.pop("WORKBUDDY_CN_BASE", None)


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
