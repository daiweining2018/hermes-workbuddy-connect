"""凭据被拒之后：是"换账号"还是"重新登录"（对应上游 `credential-recovery.ts`）。

## 为什么需要它

本机上的 401 有**两种完全不同的修法**，分不清就会给错建议：

- 当前选中的凭据被吊销/过期，而**别的本地账号是好的** → 换账号就好，
  重新登录什么用都没有（凭据本来不是问题，过期的是"选中的那个"）。
- 本机**没有别的账号可用** → 只能重新登录。

上游实测过一个真实场景：一份 7 月的备份凭据一直处于选中状态，而应用当前的登录
完全可用；卡片那句无条件的"请重新登录"把用户送去重新授权，什么也没修好。

## 两条纪律

1. **只读探测**：判定"另一个账号能不能用"用最便宜的一个读接口，绝不写、绝不切。
2. **不自己切**：用哪个账号付费是用户的决定。这里只回答"换了有没有用"，
   由调用方把建议摆出来。
"""

from __future__ import annotations

import time
from typing import Any

#: 探测结论的复用时长。卡片会反复轮询，不能每次都打上游。
PROBE_TTL_SECONDS = 60.0
#: key = `region\0account_id\0凭据指纹`。**指纹必须在键里**：上游
#: `credential-recovery.ts` 的注释说明了原因——重新登录会改写凭据的签发时间，缓存键
#: 跟着变，于是"登录之前记下的拒绝"自动失效。只用 account_id 做键时，用户重新登录
#: 之后 60 秒内卡片仍然说这个账号不可用，而那正是他刚修好的账号。
#: 指纹是 token 的 sha256 前 12 位，不是 token 本身：它只做键，不进任何输出。
_probe_cache: dict[str, tuple[float, bool]] = {}


def _fingerprint(credential: dict[str, Any]) -> str:
    """凭据的身份指纹（短哈希），只用于缓存键，绝不外泄。"""
    import hashlib

    material = f"{credential.get('token') or ''}\0{credential.get('expiresAt') or ''}"
    if not material.strip("\0"):
        return ""
    return hashlib.sha256(material.encode("utf-8", "replace")).hexdigest()[:12]


def probe(credential: dict[str, Any], *, ttl: float = PROBE_TTL_SECONDS,
          region: str = "") -> bool:
    """这个凭据现在能不能用（一次最便宜的读请求）。"""
    account_id = str(credential.get("id") or "")
    key = f"{region}\0{account_id}\0{_fingerprint(credential)}"
    now = time.time()
    cached = _probe_cache.get(key)
    if cached and now - cached[0] < ttl:
        return cached[1]
    try:
        import upstream

        verdict = bool(upstream.checkin_status(credential).get("ok"))
    except Exception:  # noqa: BLE001 - 探测失败按"不可用"处理，但会带 TTL 过期
        verdict = False
    _probe_cache[key] = (now, verdict)
    return verdict


def recover(region: str, failed_id: str) -> dict[str, Any]:
    """给一个被拒的账号算出建议。

    - `usable_account`：本机另一个账号**实测**可用，换过去就能解决（不是猜的）
    - `relogin_required`：没有别的账号存在，重新登录是唯一出路
    - 两者都为假：有别的账号但都探测失败 —— 如实说"都不通"，不编一个建议
    """
    try:
        import credentials
    except Exception:  # noqa: BLE001
        return {"usable_account": None, "relogin_required": True}

    others = [entry for entry in credentials.accounts_for(region)
              if str(entry.get("id")) != str(failed_id)]
    for entry in others:
        import upstream

        candidate = upstream.credential_from_entry(entry)
        if candidate and probe(candidate, region=region):
            return {
                "usable_account": {
                    "account_id": str(entry.get("id") or ""),
                    "account_name": str(entry.get("nickname") or entry.get("id") or ""),
                },
                "relogin_required": False,
            }
    return {"usable_account": None, "relogin_required": not others}


def describe(recovery: dict[str, Any]) -> str:
    """一句话建议，直接放进错误信息。"""
    usable = recovery.get("usable_account") or {}
    if usable:
        return f"当前账号凭据被拒，但「{usable.get('account_name')}」可用：切换到它即可（hermes workbuddy accounts）。"
    if recovery.get("relogin_required"):
        return "当前账号凭据被拒，本机没有别的可用账号：请重新登录（hermes workbuddy login）。"
    return "当前账号凭据被拒，本机其他账号探测也不通：检查网络或稍后再试。"


def reset_cache() -> None:
    _probe_cache.clear()
