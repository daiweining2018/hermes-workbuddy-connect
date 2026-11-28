"""自动签到（对应上游 `auto-checkin.ts` + `auto-checkin-store.ts`）。

## 默认关闭，而且必须默认关闭

签到本身是**赚**积分，但它是一次真实写入，且企业/教育账号对这类写入一律报
`10001`（读接口却仍显示"未领取"）。一个默认开启的后台写入，用户既没同意、
失败原因又只在日志里，不是好默认值。所以：`auto_checkin` 默认 `false`，
用户显式打开才跑；企业账号即使打开也直接跳过。

## 三条规则

1. **先读状态再决定写**：已经签过就只记一笔"今天做过"，不发请求。
2. **POST 成功不算数**：必须由状态端点确认 `today_checked_in` 才算成功——
   上游对"今天已签"同样回 200，也回 400+10001，两种都不能当成功凭据。
3. **一天一次、按账号记**：落盘复用 `daily_done` 的按天存储，第二次调用是空操作。

## 为什么挂在会话启动上

上游把清理挂在写入上、把自动签到挂在宿主心跳上，理由相同：插件可能连续几天
活在没人重启的宿主里。会话启动是这里唯一稳定会发生的事件，而且它由插件自己
控制，不需要桥接。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def state_dir() -> Path:
    root = os.environ.get("WORKBUDDY_STATE_DIR")
    return Path(root) if root else Path.home() / ".workbuddy2api"


def settings_path() -> Path:
    return state_dir() / "plugin-settings.json"


def settings() -> dict[str, Any]:
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def enabled() -> bool:
    return bool(settings().get("auto_checkin"))


def set_enabled(value: bool) -> dict[str, Any]:
    data = settings()
    data["auto_checkin"] = bool(value)
    try:
        settings_path().parent.mkdir(parents=True, exist_ok=True)
        import state_files

        state_files.write_json(settings_path(), data, indent=2)
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "auto_checkin": bool(value)}


def _is_enterprise(credential: dict[str, Any]) -> bool:
    try:
        import credentials

        for entry in credentials.load():
            if str(entry.get("id")) == str(credential.get("id")):
                return bool(entry.get("enterpriseId"))
    except Exception:  # noqa: BLE001
        pass
    return False


def _region_of(credential: dict[str, Any]) -> str:
    """Which region's daily-done file this account belongs to.

    The two regions have INDEPENDENT daily limits, and `daily_done` keeps one file
    per region. Reading and marking the CN file for a global account let a CN
    check-in suppress the global one for the rest of the day.
    """
    try:
        import upstream

        return upstream._region(credential)  # noqa: SLF001 - the one region classifier
    except Exception:  # noqa: BLE001 - an unknown region means the default file
        return "cn"


def attempts_path() -> Path:
    """Where the attempt log lives — beside the daily-done store, which is the same kind of state.

    ``daily_done.state_path`` is a REAL function of that module (it was not, once:
    this call raised ``AttributeError`` in production and the read path swallowed
    it, so the panel's "tried N times today" line could never appear).
    """
    import daily_done

    return daily_done.state_path().with_name("auto-checkin-attempts.json")


def _read_attempts() -> dict:
    try:
        import state_files

        document = state_files.read_json(attempts_path(), {})
    except Exception:  # noqa: BLE001 - a broken log must not break a check-in
        return {}
    return document if isinstance(document, dict) else {}


def record_attempt(*, ok: bool, error: object = "", account_id: str = "") -> dict:
    """Append one attempt to today's log and return the updated record.

    Only the success path used to write a timestamp, which is the wrong half to keep: a success needs
    no explanation, a failure does. Without this a repeated failure was invisible — the panel could
    not say "tried 4 times today, all refused", and a user could not tell a broken switch from a
    signed-out account from an upstream refusal.

    Keyed by local date so "how many today" is a lookup, and so yesterday's tally cannot make today
    look like it already failed.
    """
    import time as _time

    today = _time.strftime("%Y-%m-%d")
    document = _read_attempts()
    entry = document.get(today) if isinstance(document.get(today), dict) else {}
    record = {
        "tries": int(entry.get("tries") or 0) + 1,
        "lastAttemptAt": int(_time.time()),
        "lastOk": bool(ok),
        "lastError": str(error or "")[:200],
        "account": str(account_id or "")[:64],
    }
    document[today] = record
    # Keep a fortnight: enough to notice a pattern, bounded so a long-lived install does not grow one
    # entry per day for ever.
    for key in sorted(document)[:-14]:
        document.pop(key, None)
    try:
        import state_files

        state_files.write_json(attempts_path(), document, indent=1)
    except Exception:  # noqa: BLE001 - logging must never fail the attempt
        pass
    return record


def last_attempt() -> dict:
    """Today's attempt record, or {} when nothing has been tried today."""
    import time as _time

    document = _read_attempts()
    entry = document.get(_time.strftime("%Y-%m-%d"))
    return entry if isinstance(entry, dict) else {}


def run_logged(*, force: bool = False, account_id: str | None = None) -> dict:
    """`run`, with the attempt recorded whichever way it went.

    A separate function rather than wrapping every return inside `run`: the recording then lives in
    one place, `run` keeps its own readable control flow, and no caller has to remember to log.
    """
    result = run(force=force, account_id=account_id)
    record = record_attempt(ok=bool(result.get("ok")),
                            error=result.get("error") or result.get("skipped") or "",
                            account_id=str(account_id or ""))
    return {**result, "attempt": record, "attemptsToday": record["tries"]}


def run(*, force: bool = False, account_id: str | None = None) -> dict[str, Any]:
    """跑一次自动签到。`force=True` 时忽略开关（手动按钮用）。"""
    if not force and not enabled():
        return {"ok": True, "skipped": "auto_checkin 未开启"}

    import daily_done
    import upstream

    credential = upstream.active_credential()
    if credential is None:
        return {"ok": False, "error": "没有可用的账号凭证"}
    if account_id and str(credential.get("id")) != str(account_id):
        # 指定账号：从自有存储里取那一个，而不是悄悄签错账号。
        try:
            import credentials

            entry = next((item for item in credentials.load()
                          if str(item.get("id")) == str(account_id)), None)
            credential = upstream.credential_from_entry(entry) if entry else None
        except Exception:  # noqa: BLE001
            credential = None
        if credential is None:
            return {"ok": False, "error": f"找不到账号 {account_id}"}

    if _is_enterprise(credential):
        return {"ok": True, "skipped": "企业/教育账号没有签到写入"}

    already_done = str(credential.get("id")) in daily_done.done_ids("checkin", region=_region_of(credential))
    if already_done and not force:
        return {"ok": True, "skipped": "今天已经做过"}

    status = upstream.checkin_status(credential)
    if status.get("ok") and status.get("today_checked_in"):
        daily_done.mark_done("checkin", str(credential.get("id")), region=_region_of(credential))
        return {"ok": True, "already": True, "streak_days": status.get("streak_days"),
                "total_credits": status.get("total_credits")}

    result = upstream.checkin(credential)
    if not result.get("ok"):
        return {"ok": False, "error": result.get("error")}
    if not result.get("checked"):
        # POST 通过但状态没变：如实报告，不落"已做"标记，下一次还能再试。
        return {"ok": False, "error": "签到请求已发送，但状态端点仍显示未签"}

    daily_done.mark_done("checkin", str(credential.get("id")), region=_region_of(credential))
    return {
        "ok": True,
        "checked": True,
        "already": bool(result.get("already")),
        "today_credit": result.get("today_credit"),
        "streak_days": result.get("streak_days"),
        "total_credits": result.get("total_credits"),
        "at": int(time.time()),
    }
