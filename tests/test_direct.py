"""直连路径：签到、余额、账号列表都不再经过桥接。

锚点是上游真实应答（2026-11-22 实测）：
- 状态端点 `data` 字段与桥接归一化后的形状一致
- 已签到时签到端点回 **400 + code 10001「今天已签到，请明天再来」**，这是幂等成功
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import credentials  # noqa: E402
import upstream  # noqa: E402

import local_store

PASSED: list[str] = []
TOKEN = "tok-do-not-print"

STATUS_BODY = {
    "code": 0,
    "msg": "ok",
    "data": {
        "active": True,
        "today_checked_in": True,
        "streak_days": 33,
        "daily_credit": 100,
        "today_credit": 100,
        "total_credits": 3300,
        "checkin_dates": ["2026-11-22"],
        "week_progress": [True, False],
    },
}


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


class Patch:
    """把 upstream._request 换成剧本：按路径返回预设的 (status, raw)。"""

    def __init__(self, script: dict[str, tuple[int, str]]):
        self.script = script
        self.calls: list[str] = []

    def __call__(self, url, headers=None, method="GET", payload=None, timeout=None):
        self.calls.append(f"{method} {url}")
        for needle, answer in self.script.items():
            if needle in url:
                return answer
        return 404, "{}"

    def __enter__(self):
        self._original = upstream._request
        upstream._request = self  # type: ignore[assignment]
        return self

    def __exit__(self, *_exc):
        upstream._request = self._original  # type: ignore[assignment]
        return False


CRED = {"id": "acct_test", "nickname": "甲", "uid": "u1", "domain": "domestic",
        "token": TOKEN, "endpoint": "https://copilot.tencent.com"}


def test_status_returns_the_upstream_shape() -> None:
    with Patch({"/checkin-activity-status": (200, json.dumps(STATUS_BODY))}) as patched:
        result = upstream.checkin_status(CRED)
    check("status ok", result.get("ok") is True, str(result))
    check("carries today_checked_in", result.get("today_checked_in") is True)
    check("carries streak", result.get("streak_days") == 33)
    check("carries total", result.get("total_credits") == 3300)
    check("posted, not got", bool(patched.calls) and patched.calls[0].startswith("POST"), str(patched.calls))


def test_checkin_confirms_with_the_status_endpoint() -> None:
    script = {
        "/daily-checkin": (200, json.dumps({"code": 0, "data": {"ok": True}})),
        "/checkin-activity-status": (200, json.dumps(STATUS_BODY)),
    }
    with Patch(script) as patched:
        result = upstream.checkin(CRED)
    check("checkin ok", result.get("ok") is True, str(result))
    check("checked confirmed", result.get("checked") is True, str(result))
    check("both endpoints called", len(patched.calls) == 2, str(patched.calls))


def test_already_checked_is_success_not_failure() -> None:
    already = json.dumps({"code": 10001, "msg": "今天已签到，请明天再来"})
    script = {
        "/daily-checkin": (400, already),
        "/checkin-activity-status": (200, json.dumps(STATUS_BODY)),
    }
    with Patch(script):
        result = upstream.checkin(CRED)
    check("reported as ok", result.get("ok") is True, str(result))
    check("marked already", result.get("already") is True, str(result))
    check("checked stays true", result.get("checked") is True)


def test_other_checkin_failure_is_a_failure() -> None:
    script = {
        "/daily-checkin": (400, json.dumps({"code": 500, "msg": "系统繁忙"})),
        "/checkin-activity-status": (200, json.dumps({"data": {"today_checked_in": False}})),
    }
    with Patch(script):
        result = upstream.checkin(CRED)
    check("reported as failure", result.get("ok") is False, str(result))
    check("error names the status", "400" in str(result.get("error")), str(result.get("error")))


def test_status_without_credential_says_so() -> None:
    original = upstream.active_credential
    upstream.active_credential = lambda *a, **k: None  # type: ignore[assignment]
    try:
        result = upstream.checkin_status()
    finally:
        upstream.active_credential = original  # type: ignore[assignment]
    check("no credential is reported", result.get("ok") is False and "凭证" in str(result.get("error")), str(result))


def _seed_store(tmp: Path) -> None:
    accounts = tmp / "accounts"
    accounts.mkdir(parents=True, exist_ok=True)
    doc = {
        "auth": {"accessToken": TOKEN, "refreshToken": "r", "expiresIn": 86400, "domain": "www.codebuddy.cn"},
        "account": {"uid": "u1", "uin": "10001", "nickname": "甲"},
        "backend": "domestic",
        "endpoint": "https://copilot.tencent.com",
    }
    (accounts / "account-acct_a.json").write_text(json.dumps(doc), encoding="utf-8")
    credentials.seed()


def test_accounts_come_from_our_store() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            _seed_store(Path(tmp))
            pool = upstream.accounts_view()
            check("pool ok", pool.get("ok") is True, str(pool))
            check("source is direct", pool.get("source") == "direct", str(pool.get("source")))
            check("one account", len(pool.get("accounts") or []) == 1)
            check("first is active", (pool.get("accounts") or [{}])[0].get("active") is True)
            docs = local_store.account_records()
            check("docs project the token", bool((docs[0][2].get("auth") or {}).get("accessToken")))
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_active_marker_switches_accounts_without_the_bridge() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            _seed_store(Path(tmp))
            entries = credentials.load()
            first = str(entries[0]["id"])
            check("set_active works", credentials.set_active(first) is True)
            check("active_id reads back", credentials.active_id() == first)
            pool = upstream.accounts_view()
            check("pool marks it active", (pool.get("accounts") or [{}])[0].get("id") == first)
            check("unknown id refused", credentials.set_active("acct_nope") is False)
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_no_token_in_accounts_payload() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            _seed_store(Path(tmp))
            dumped = json.dumps(upstream.accounts_view(), ensure_ascii=False)
            check("pool never carries a token", TOKEN not in dumped, dumped[:200])
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
