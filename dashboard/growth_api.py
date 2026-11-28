"""成长中心的三条路由（连签状态、兑换、点亮今日活跃）。

单独一个模块，是因为它的写操作性质和别的面板路由不一样：

* 兑换与点亮都是**真写**，一次点错就花掉积分或改掉账号状态；
* 两者都幂等（已兑的不再兑、已活跃的不发会话），所以重试是安全的；
* 但「重试安全」不等于「可以自动跑」——自动开关默认关，路由只响应显式点击。

handler 一律返回 JSON，不抛异常：卡片拿 ``{"ok": false, "error": ...}`` 渲染一行
可读错误，而不是白屏。阻塞调用全部推到 worker 线程。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

import growth  # noqa: E402


def _ids(payload: Any) -> list[str] | None:
    """Selected account ids, or None for "every member".

    An empty list is treated as "every member" on purpose: the card sends the
    user's ticked rows, and an untick-all click should not silently become a
    no-op that looks like success.
    """
    if not isinstance(payload, dict):
        return None
    raw = payload.get("ids")
    if not isinstance(raw, list):
        return None
    cleaned = [str(item).strip() for item in raw if str(item).strip()]
    return cleaned or None


def install(router: Any) -> None:
    """Attach the growth routes to the gateway router."""

    @router.get("/growth/status")
    async def growth_status(upstream: int = 0) -> dict[str, Any]:
        try:
            payload = await asyncio.to_thread(growth.summary, None, with_upstream=bool(upstream))
            return payload
        except Exception as error:  # noqa: BLE001 - the card needs a readable line, not a 500
            return {"ok": False, "error": f"读取成长状态失败：{error}"}

    @router.post("/growth/redeem")
    async def growth_redeem(body: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            rows = await asyncio.to_thread(growth.redeem_all, _ids(body))
        except Exception as error:  # noqa: BLE001
            return {"ok": False, "error": f"兑换失败：{error}"}
        return {"ok": True, "rows": rows}

    @router.post("/growth/activity")
    async def growth_activity(body: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            rows = await asyncio.to_thread(growth.activate_all, _ids(body))
        except Exception as error:  # noqa: BLE001
            return {"ok": False, "error": f"点亮失败：{error}"}
        return {"ok": True, "rows": rows}
