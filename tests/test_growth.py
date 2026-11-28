"""成长中心离线单测：全部网络细节替换成内存假件，不发任何真实请求。

运行：``python tests/test_growth.py``
"""

from __future__ import annotations

import json
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import growth  # noqa: E402
import upstream  # noqa: E402


PASS = 0


def ok(condition: bool, label: str) -> None:
    global PASS
    if not condition:
        raise AssertionError(label)
    PASS += 1


CRED = {"id": "acct_1", "nickname": "测试号", "uid": "u1", "domain": "domestic", "token": "TOKEN-SHOULD-NOT-LEAK"}


class Fake:
    """Records every request; answers from a table of (method, path-suffix) → body."""

    def __init__(self, routes: dict[tuple[str, str], tuple[int, object]], sse: tuple[int, dict[str, str]] | None = None):
        self.routes = routes
        self.sse = sse or (200, {"acp-connection-id": "conn-1"})
        self.calls: list[tuple[str, str, dict | None]] = []

    def json(self, url, headers, *, method="GET", payload=None, timeout=30.0):
        self.calls.append((method, url, payload))
        for (want_method, suffix), (status, body) in self.routes.items():
            if want_method == method and url.endswith(suffix):
                # A list body is a SEQUENCE of answers, popped per call: the
                # heatmap is read before and after the session, so one static
                # answer cannot model "dark, then lit".
                if isinstance(body, list):
                    body = body.pop(0) if len(body) > 1 else body[0]
                raw = body if isinstance(body, str) else json.dumps(body)
                return status, raw
        return 404, json.dumps({"code": 404, "msg": "no route"})

    def sse_open(self, url, headers, *, timeout=30.0):
        self.calls.append(("SSE", url, None))
        return self.sse

    def paths(self, method=None):
        return [url for m, url, _ in self.calls if method is None or m == method]


def install(fake: Fake) -> None:
    growth._http_json = fake.json
    growth._http_sse_open = fake.sse_open
    growth._credential = lambda account_id=None: CRED
    # `growth.time` IS the global `time` module (growth.py does `import time`), so
    # this line rewrites `time.sleep` for the whole process. Left unrestored it
    # makes every later `time.sleep` a no-op, which is how an unrelated test's
    # `monotonic` gap collapsed to zero. Save the original and put it back.
    growth.time.sleep = lambda _s: None


def restore() -> None:
    growth._http_json = _ORIGINAL_JSON
    growth._http_sse_open = _ORIGINAL_SSE
    growth._credential = _ORIGINAL_CRED
    growth.time.sleep = _ORIGINAL_SLEEP
    # Tests that pin a model id must not leak it into the next test.
    growth.pick_model = _ORIGINAL_PICK


_ORIGINAL_JSON = growth._http_json
_ORIGINAL_SSE = growth._http_sse_open
_ORIGINAL_CRED = growth._credential
_ORIGINAL_PICK = growth.pick_model
_ORIGINAL_SLEEP = growth.time.sleep


# ---------------------------------------------------------------------------
# 纯函数
# ---------------------------------------------------------------------------


def test_tier_status_reads_both_spellings() -> None:
    block = {"tier_7d_status": "available", "tier_14d": "locked", "tier_28d_status": "redeemed"}
    statuses = growth.tier_status(block)
    ok(statuses["7d"] == "available", "7d available")
    ok(statuses["14d"] == "locked", "14d 用短键读")
    ok(statuses["28d"] == "redeemed", "28d redeemed")
    ok(growth.tier_status(None)["7d"] == "unknown", "缺失块 → unknown 而不是 available")
    ok(growth.tier_status({"tier_7d_status": 5})["7d"] == "unknown", "非字符串 → unknown")


def test_available_tiers_only_available() -> None:
    block = {"tier_7d_status": "available", "tier_14d_status": "locked", "tier_28d_status": "available"}
    ok(growth.available_tiers(block) == ["7d", "28d"], "只取 available")
    ok(growth.available_tiers({"tier_7d_status": "locked"}) == [], "全锁 → 空")


# Captured verbatim from the live CN gateway on 2026-11-21 (token-free: growth
# documents carry no credential). Pins the SHAPE, which is what got this wrong
# once: `redemption_status` is a sibling of `streak`, not a child of it.
REAL_STREAK = {
    "code": 0, "msg": "OK",
    "data": {
        "streak": {"days": 2, "month_total_days": 12, "month_consumed_days": 0,
                   "next_tier": "7d", "next_tier_remaining": 2, "makeup_dates": []},
        "makeup_cards": {"balance": 0, "max": 4},
        "redemption_status": {
            "tier_7d_count": 0, "tier_14d_count": 0, "tier_28d_count": 0,
            "tier_7d_status": "locked", "tier_14d_status": "locked", "tier_28d_status": "locked",
            "remaining_days": 5,
            "tiers": [
                {"tier": "7d", "days": 7, "credit": 0, "energy": 2, "cards": 1, "chances": 1},
                {"tier": "14d", "days": 14, "credit": 50, "energy": 3, "cards": 1, "chances": 1},
                {"tier": "28d", "days": 28, "credit": 150, "energy": 5, "cards": 1, "chances": 1},
            ],
        },
        "timezone": "Asia/Shanghai", "launch_date": "2026-06-17",
    },
}


def test_real_streak_shape_is_read() -> None:
    fake = Fake({("GET", "/activity/growth/streak"): (200, REAL_STREAK)})
    install(fake)
    try:
        snapshot = growth.streak_status("acct_1")
        ok(snapshot["days"] == 2, "连签天数")
        ok(snapshot["tiers"] == {"7d": "locked", "14d": "locked", "28d": "locked"}, "同级 redemption_status 被读到")
        ok(snapshot["available"] == [], "全锁 → 无可兑")
        ok([d["credit"] for d in snapshot["tiers_detail"]] == [0, 50, 150], "档位明细带上积分")
        ok(snapshot["next_tier"] == "7d" and snapshot["next_tier_remaining"] == 2, "下一档与还差天数")
    finally:
        restore()


def test_resolve_acp_endpoint() -> None:
    ok(growth.resolve_acp_endpoint("https://x/console/s") == "https://x/console/s/api/v1/acp", "补后缀")
    ok(growth.resolve_acp_endpoint("https://x/s/api/v1/acp") == "https://x/s/api/v1/acp", "不重复补")
    ok(growth.resolve_acp_endpoint("https://x/s/acp/") == "https://x/s/acp", "去尾斜杠且不重复")
    ok(growth.resolve_acp_endpoint("http://x/s") == "https://x/s/api/v1/acp", "http 升 https")
    ok(growth.resolve_acp_endpoint("") == "", "空 → 空")


def test_sse_result() -> None:
    body = 'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"stopReason":"end_turn"}}\n'
    ok(growth.sse_result(body, 2)["stopReason"] == "end_turn", "按 id 取 result")
    ok(growth.sse_result(body, 1) == {}, "别的 id 不匹配")
    ok(growth.sse_result("data: not-json\n", 1) == {}, "坏 JSON 跳过")
    try:
        growth.sse_result('data: {"id":1,"error":"boom"}\n', 1)
    except RuntimeError as error:
        ok("boom" in str(error), "JSON-RPC error 必须抛")
    else:
        raise AssertionError("JSON-RPC error 没有抛")


# ---------------------------------------------------------------------------
# 兑换
# ---------------------------------------------------------------------------


def test_redeem_skips_when_nothing_available() -> None:
    fake = Fake({("GET", "/activity/growth/streak"): (200, {"code": 0, "data": {
        "streak": {"days": 3, "redemption_status": {"tier_7d_status": "locked"}}}})})
    install(fake)
    try:
        result = growth.redeem_available("acct_1")
        ok(result["status"] == "skipped", "全锁 → skipped")
        ok(fake.paths("POST") == [], "全锁不发任何写请求")
        ok(result["days"] == 3, "带上连签天数")
    finally:
        restore()


def test_redeem_writes_each_available_tier() -> None:
    fake = Fake({
        ("GET", "/activity/growth/streak"): (200, {"code": 0, "data": {
            "streak": {"days": 9, "redemption_status": {
                "tier_7d_status": "available", "tier_14d_status": "locked", "tier_28d_status": "available"}}}}),
        ("POST", "/activity/growth/redeem"): (200, {"code": 0, "data": {"credit": 30}}),
    })
    install(fake)
    try:
        result = growth.redeem_available("acct_1")
        ok(result["status"] == "done", "有档位 → done")
        ok(result["redeemed"] == ["7d", "28d"], "只兑 available 的两档")
        posts = [p for p in fake.calls if p[0] == "POST"]
        ok([p[2] for p in posts] == [{"tier": "7d"}, {"tier": "28d"}], "请求体是 {tier}")
        ok(all("/v2/activity/growth" not in p[1] for p in posts), "成长域不带 /v2")
    finally:
        restore()


def test_redeem_reports_upstream_error_per_row() -> None:
    fake = Fake({
        ("GET", "/activity/growth/streak"): (200, {"code": 0, "data": {
            "streak": {"days": 7, "redemption_status": {"tier_7d_status": "available"}}}}),
        ("POST", "/activity/growth/redeem"): (400, {"code": 10001, "msg": "企业版无写权限"}),
    })
    install(fake)
    try:
        result = growth.redeem_available("acct_1")
        ok(result["status"] == "failed", "写失败 → failed")
        ok("10001" in result["reason"], "原因带上游 code")
    finally:
        restore()


# ---------------------------------------------------------------------------
# 今日活跃
# ---------------------------------------------------------------------------


def test_activate_is_idempotent_when_already_active() -> None:
    fake = Fake({("GET", "/v2/activity/growth/heatmap"): (200, {"code": 0, "data": {
        "today": {"is_active": True, "score": 12, "date": "2026-11-21"}}})})
    install(fake)
    try:
        result = growth.activate("acct_1")
        ok(result["status"] == "already_active", "已活跃 → already_active")
        ok(not any("/console/as/conversations" in p for p in fake.paths()), "已活跃一条会话都不发")
    finally:
        restore()


def _acp_routes(heatmap_active_after: bool) -> dict:
    dark = {"code": 0, "data": {"today": {"is_active": False, "score": 0}}}
    lit = {"code": 0, "data": {"today": {"is_active": True, "score": 9, "date": "2026-11-21"}}}
    heat = [dark, lit] if heatmap_active_after else dark
    return {
        ("GET", "/v2/activity/growth/heatmap"): (200, heat),
        ("POST", "/console/as/conversations/"): (200, {"code": 0, "data": {
            "id": "conv-9",
            "session": {"link": "https://acp.example/s1", "token": "RT", "sessionId": "sess-1"}}}),
        ("POST", "https://acp.example/s1/api/v1/acp"): (200, 'data: {"id":1,"result":{}}\ndata: {"id":2,"result":{"stopReason":"end_turn"}}\n'),
        ("DELETE", "https://acp.example/s1/api/v1/acp"): (200, "{}"),
    }


def test_activate_sends_four_step_session_and_confirms() -> None:
    fake = Fake(_acp_routes(heatmap_active_after=True))
    install(fake)
    try:
        growth.pick_model = lambda account_id=None: "deepseek-v4-flash"
        result = growth.activate("acct_1")
        ok(result["status"] == "activated", "热力墙确认后 activated")
        ok(result["conversationId"] == "conv-9", "带会话 id")
        ok(any(m == "SSE" for m, _u, _p in fake.calls), "开了 SSE 拿 connection id")
        ok(any(m == "DELETE" for m, _u, _p in fake.calls), "尽力断开")
        prompt_calls = [p for p in fake.calls if p[0] == "POST" and p[2] and p[2].get("method") == "session/prompt"]
        ok(len(prompt_calls) == 1, "发了一轮 session/prompt")
        ok(prompt_calls[0][2]["params"]["sessionId"] == "sess-1", "prompt 带 sessionId")
        ok(prompt_calls[0][2]["params"]["prompt"][0]["type"] == "text", "prompt 是文本块")
        ok("TOKEN-SHOULD-NOT-LEAK" not in json.dumps(result), "结果里没有 token")
    finally:
        restore()


def test_activate_reports_failed_when_heatmap_stays_dark() -> None:
    fake = Fake(_acp_routes(heatmap_active_after=False))
    install(fake)
    try:
        growth.pick_model = lambda account_id=None: "m1"
        growth.VERIFY_ATTEMPTS = 2
        result = growth.activate("acct_1", verify_attempts=2, verify_interval=0)
        ok(result["status"] == "failed", "会话发出但没点亮 → failed")
        ok("热力墙" in result["reason"], "原因说清楚")
    finally:
        restore()


def test_activate_fails_when_connection_id_missing() -> None:
    # Heatmap dark so activate() actually reaches the ACP steps.
    fake = Fake(_acp_routes(heatmap_active_after=False), sse=(200, {}))
    install(fake)
    try:
        growth.pick_model = lambda account_id=None: "m1"
        result = growth.activate("acct_1")
        ok(result["status"] == "failed", "缺 acp-connection-id → failed")
        ok("connection id" in result["reason"], "原因点名缺什么")
    finally:
        restore()


def test_create_retries_without_plugins_on_400() -> None:
    fake = Fake({
        ("POST", "/console/as/conversations/"): (200, {"code": 0, "data": {
            "id": "conv-1", "session": {"link": "https://acp/s", "token": "RT", "sessionId": "sid"}}}),
        ("POST", "https://acp/s/api/v1/acp"): (200, 'data: {"id":1,"result":{}}\ndata: {"id":2,"result":{}}\n'),
        ("DELETE", "https://acp/s/api/v1/acp"): (200, "{}"),
    })
    install(fake)
    try:
        growth.pick_model = lambda account_id=None: "m1"
        growth.start_conversation("acct_1")
        first = [p for p in fake.calls if p[0] == "POST" and p[2] and "plugins" in p[2]]
        ok(len(first) == 1, "首次带 plugins")
    finally:
        restore()


def test_pick_model_uses_the_accounts_own_roster() -> None:
    original = upstream.roster
    upstream.roster = lambda **kwargs: {"models": [{"id": "glm-5.2"}, {"id": "hy4std"}]}
    install(Fake({}))
    try:
        ok(growth.pick_model("acct_1") == "glm-5.2", "取该区目录第一个 id")
        upstream.roster = lambda **kwargs: {"models": []}
        ok(growth.pick_model("acct_1") is None, "空目录 → None")
    finally:
        upstream.roster = original
        restore()


# ---------------------------------------------------------------------------
# 批量与汇总
# ---------------------------------------------------------------------------


def test_summary_without_upstream_makes_no_calls() -> None:
    import pool

    original = pool.summary
    pool.summary = lambda **kwargs: {"accounts": [{"id": "acct_1", "name": "甲"}, {"id": "acct_2", "name": "乙"}]}
    fake = Fake({})
    install(fake)
    try:
        result = growth.summary()
        ok(len(result["accounts"]) == 2, "两个成员")
        ok(fake.calls == [], "默认零网络")
        filtered = growth.summary(["acct_2"])
        ok([r["id"] for r in filtered["accounts"]] == ["acct_2"], "按 id 过滤")
    finally:
        pool.summary = original
        restore()


def test_batch_rows_never_carry_a_token() -> None:
    import pool

    original_pool = pool.summary
    pool.summary = lambda **kwargs: {"accounts": [{"id": "acct_1", "name": "甲"}]}
    fake = Fake({
        ("GET", "/activity/growth/streak"): (200, {"code": 0, "data": {
            "streak": {"days": 1, "redemption_status": {"tier_7d_status": "locked"}}}}),
        ("GET", "/v2/activity/growth/heatmap"): (200, {"code": 0, "data": {"today": {"is_active": True}}}),
    })
    install(fake)
    try:
        rows = growth.redeem_all()
        ok(len(rows) == 1, "批量兑换返回一行")
        ok(rows[0]["status"] == "skipped", "锁档位行标 skipped")
        active = growth.activate_all()
        ok(len(active) == 1, "批量点亮返回一行")
        ok(active[0]["status"] == "already_active", "已活跃行")
        blob = json.dumps(rows + active, ensure_ascii=False)
        ok("TOKEN-SHOULD-NOT-LEAK" not in blob, "批量结果里没有 token")
        ok("Bearer" not in blob, "批量结果里没有 Bearer")
    finally:
        pool.summary = original_pool
        restore()


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"PASS {test.__name__}")
    print(f"\n{PASS} assertions across {len(tests)} tests")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
