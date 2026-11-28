"""上游卡片具名块（`WorkBuddyWeb*`）：字段在、语义在、取不到不编。

锚点是上游 `status-paths.ts` 的 147 个字段（27 个接口）。这里验证的是**语义**，
不是"键存在"——键存在但值是编的，比缺字段更糟。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))
import upstream  # noqa: E402
import shim  # noqa: E402
import credentials  # noqa: E402
import pool  # noqa: E402
import status_fields  # noqa: E402


PASSED: list[str] = []
TOKEN = "tok-do-not-print"


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def seed(tmp: Path, *, enterprise: str = "", uin: str = "10001") -> None:
    accounts = tmp / "accounts"
    accounts.mkdir(parents=True, exist_ok=True)
    doc = {
        "auth": {"accessToken": TOKEN, "refreshToken": "r", "expiresIn": 3600,
                 "domain": "www.codebuddy.cn", "expiresAt": int(time.time()) + 3600},
        "account": {"uid": "u1", "uin": uin, "nickname": "甲",
                    **({"enterpriseId": enterprise} if enterprise else {})},
        "backend": "domestic",
    }
    (accounts / f"account-acct_{uin}.json").write_text(json.dumps(doc), encoding="utf-8")
    credentials.seed()
    entries = credentials.load()
    for entry in entries:
        entry["auth"]["expiresAt"] = int(time.time()) + 3600
    credentials.save(entries)


def test_compose_always_returns_every_block() -> None:
    blocks = status_fields.compose()
    for key in ("account", "pool", "poolAccounts", "checkin", "credits", "accountCredits",
                "models", "poolModels", "tps", "recovery", "probe"):
        check(f"block {key} present", key in blocks, str(sorted(blocks)))


def test_checkin_labels_and_streak_fields() -> None:
    done = status_fields.checkin_block({"today_checked_in": True, "is_streak_day": True,
                                        "next_streak_day": 7, "streak_bonus_days": 7,
                                        "streak_bonus_credit": 50})
    check("done label", done["claimButtonText"] == "今日已签", done["claimButtonText"])
    check("streak day flag", done["isStreakDay"] is True)
    check("next streak", done["nextStreakDay"] == 7)
    check("bonus carried", done["streakBonusCredit"] == 50)

    todo = status_fields.checkin_block({"today_checked_in": False, "streak_bonus_credit": 30})
    check("todo label names the reward", todo["claimButtonText"] == "签到可得 30 积分", todo["claimButtonText"])

    plain = status_fields.checkin_block({})
    check("plain label", plain["claimButtonText"] == "签到", plain["claimButtonText"])
    check("missing numbers stay None", plain["nextStreakDay"] is None and plain["streakBonusCredit"] is None)


def test_credits_block_takes_the_nearest_expiry() -> None:
    payload = {"total_remaining": 12.5, "accounts": [
        {"id": "a", "package_rows": [{"name": "A", "remain": 10, "expires_at_ms": 2000, "monthly": True},
                                     {"name": "B", "remain": 2.5, "expires_at_ms": 1000, "monthly": False}]},
    ]}
    block = status_fields.credits_block(payload)
    check("nearest is the min", block["nearestExpiryMs"] == 1000, str(block["nearestExpiryMs"]))
    check("total carried", block["totalRemaining"] == 12.5)
    check("rows renamed to upstream names", block["packages"][0]["packageName"] in {"A", "B"}, str(block["packages"][0]))
    check("cycle refresh not invented", block["packages"][0]["cycleRefreshMs"] is None)


def test_model_block_uses_the_native_table() -> None:
    known = status_fields.model_block({"id": "kimi-k3-1", "maxInputTokens": 128000, "credits": "x0.5",
                                       "promotions": [{"label": "夜间折扣"}]})
    check("multimodal from the table", known["multimodal"] is True)
    check("verified", known["visionVerified"] is True)
    check("context mirrored", known["contextWindow"] == 128000 and known["nativeContextWindow"] == 128000)
    check("multiplier carried", known["creditMultiplier"] == "x0.5")
    check("promos listed", known["promos"] == ["夜间折扣"])

    text_only = status_fields.model_block({"id": "glm-5.2", "maxInputTokens": 1000000})
    check("text-only is not multimodal", text_only["multimodal"] is False)

    unknown = status_fields.model_block({"id": "brand-new-model"})
    check("unknown is not multimodal", unknown["multimodal"] is False)
    check("unknown is unverified", unknown["visionVerified"] is False)


def test_model_block_carries_the_name_and_bare_multiplier() -> None:
    """The 测试用模型 picker labels an option `name (multiplier)`.

    Both halves come from this block. When it published neither, every option fell
    back to the raw id with no rate — the picker showed `hy4flash-free` where the
    upstream shows `Hy4 flash (x0.00)`, and the whole point of the control (pick a
    free model) was invisible.
    """
    roster_row = status_fields.model_block({"id": "hy4flash-free", "name": "Hy4 flash", "credits": "x0.00"})
    check("name carried", roster_row["name"] == "Hy4 flash", str(roster_row.get("name")))
    check("multiplier is bare", roster_row["multiplier"] == "x0.00", str(roster_row.get("multiplier")))
    check("creditMultiplier keeps its raw form", roster_row["creditMultiplier"] == "x0.00")

    # The seed stores `x0.29 credits`; the roster stores `x0.29`. Both must land on
    # the same label, or the picker reads one way before a refresh and another after.
    seed_row = status_fields.model_block({"id": "glm-5.3", "name": "GLM-5.3", "credits": "x0.69 credits"})
    check("seed suffix stripped", seed_row["multiplier"] == "x0.69", str(seed_row.get("multiplier")))

    # 22 of the 58 models publish no rate at all. Those must stay blank rather than
    # claiming a rate: the label drops the parenthesis and the user sees the truth.
    unpriced = status_fields.model_block({"id": "wb-lite", "name": "wb-lite"})
    check("no rate stays empty", unpriced["multiplier"] == "", str(unpriced.get("multiplier")))
    check("no rate keeps the name", unpriced["name"] == "wb-lite")

    # A row with no name still needs something clickable, so the id stands in.
    nameless = status_fields.model_block({"id": "some-id"})
    check("id stands in for a missing name", nameless["name"] == "some-id", str(nameless.get("name")))

    check("_bare_multiplier handles None", status_fields._bare_multiplier(None) == "")
    check("_bare_multiplier handles an empty string", status_fields._bare_multiplier("  ") == "")


def test_account_block_converts_expiry_to_ms() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            seed(Path(tmp))
            block = status_fields.account_block()
            check("id is the account", block["id"] == "10001", str(block["id"]))
            check("name carried", block["accountName"] == "甲")
            check("source is direct", block["source"] == "direct")
            check("expiry in ms", isinstance(block["tokenExpiresAtMs"], int) and block["tokenExpiresAtMs"] > 10**12,
                  str(block["tokenExpiresAtMs"]))
            check("no token leaked", TOKEN not in json.dumps(block, ensure_ascii=False))
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_pool_block_reports_checkin_capability() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            seed(Path(tmp), enterprise="ent-1")
            block = status_fields.pool_block([{"id": "10001", "nickname": "甲"}])
            check("enterprise cannot check in", block["checkinSupported"] is False, str(block["checkinSupported"]))
            check("probe size is the upstream constant", block["probeInputTokens"] == 25000)
            check("target model named", bool(block["targetModelId"]), str(block["targetModelId"]))
            check("target source named", block["targetModelSource"] in {"settings", "default"}, str(block["targetModelSource"]))
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_pool_reconcile_drops_ids_that_cannot_match() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            seed(Path(tmp))
            pool.set_members(["acct_legacyhash", "10001"])
            result = pool.reconcile()
            check("changed", result.get("changed") is True, str(result))
            check("kept the known id", result.get("members") == ["10001"], str(result.get("members")))
            check("dropped reported", result.get("dropped") == ["acct_legacyhash"], str(result.get("dropped")))
            check("note explains the fix", "重新勾选" in str(result.get("note")), str(result.get("note")))
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_tps_block_reads_the_newest_successful_event() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            events = Path(tmp) / "shim-events.jsonl"
            events.write_text("\n".join([
                json.dumps({"status": 500, "tokens": 99, "tps": 1}),
                json.dumps({"status": 200, "tokens": 507, "tps": 84.3, "ttft_ms": 900, "ms": 6015,
                            "model": "deepseek-v4-flash", "at": 1}),
            ]) + "\n", encoding="utf-8")
            block = status_fields.tps_block()
            check("picks the successful sample", block["outputTokens"] == 507, str(block["outputTokens"]))
            check("tps carried", block["tokensPerSecond"] == 84.3)
            check("ttft carried", block["timeToFirstTokenMs"] == 900)
            check("sample counted", block["samples"] == 1)
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_probe_block_does_not_invent_a_retry_time() -> None:
    block = status_fields.probe_block()
    check("no retry time invented", block["retryAtMs"] is None)
    check("source says unknown", block["retrySource"] == "unknown")


def test_the_panel_and_the_ordering_agree_about_lapsing_credits() -> None:
    """面板的 `expiringSoon` 必须与排序用的 `pool._expiring_credit_of` 同源。

    曾经这里是第二份实现，只累加 `package_rows`。于是一个只有 `nearest_expiry_at`、
    没有分包明细的账号，排序已经认定整笔余额临期，面板却显示空白——同一账号两处
    结论相反，正是排序那次修复要消灭的不一致。
    """
    soon = time.time() + 3600
    with_packages = {"id": "a", "live_remaining": 100.0, "package_rows": [
        {"remaining": 30.0, "expires_at": soon},
        {"remaining": 20.0, "expires_at": time.time() + 3 * 24 * 3600 - 60},
        {"remaining": 50.0, "expires_at": time.time() + 5 * 86400},
    ]}
    deadline_only = {"id": "b", "live_remaining": 77.0, "nearest_expiry_at": soon}
    camel_deadline = {"id": "c", "live_remaining": 12.0, "nearestExpiry": time.time() + 7200}
    far_deadline = {"id": "d", "live_remaining": 77.0, "nearest_expiry_at": time.time() + 30 * 86400}

    for row in (with_packages, deadline_only, camel_deadline, far_deadline):
        check(f"panel matches ordering for {row['id']}",
              status_fields._lapsing_soon(row) == pool._expiring_credit_of(row),
              f"panel={status_fields._lapsing_soon(row)} pool={pool._expiring_credit_of(row)}")

    check("deadline without package detail is not a blank",
          status_fields._lapsing_soon(deadline_only) == 77.0)
    check("camelCase deadline is honoured",
          status_fields._lapsing_soon(camel_deadline) == 12.0)
    check("a date outside the window is zero, not unknown",
          status_fields._lapsing_soon(far_deadline) == 0.0)
    check("no deadline anywhere stays unknown",
          status_fields._lapsing_soon({"id": "e", "live_remaining": 5.0}) is None)


def test_the_pool_publishes_which_region_signs_in() -> None:
    """The card reads `pool.loginBackend`; it must actually exist.

    `card.js` has always done `pool.loginBackend || 'domestic'`, and the backend
    never published the field — so the fallback was the answer on EVERY render.
    The 国际版 tab therefore started a CN sign-in: a `copilot.tencent.com` QR and
    link on a panel the user had switched to the international gateway. The two
    regions are separate channels (different hosts, credentials refused across
    each other), so this field is what picks the channel, not a label.
    """
    import status_fields

    cn = status_fields.pool_block(region="cn")
    check("cn publishes domestic", cn.get("loginBackend") == "domestic", str(cn.get("loginBackend")))
    gl = status_fields.pool_block(region="global")
    check("global publishes global", gl.get("loginBackend") == "global", str(gl.get("loginBackend")))
    # Anything unrecognised must land on CN rather than silently offering the
    # international gateway, where a CN credential is refused.
    check("an unknown region falls back to cn",
          status_fields.pool_block(region="nonsense").get("loginBackend") == "domestic")
    # And it must survive the compose path the status route actually uses.
    composed = status_fields.compose(region="global")
    check("compose passes the region through",
          (composed.get("pool") or {}).get("loginBackend") == "global",
          str((composed.get("pool") or {}).get("loginBackend")))


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def test_an_unscoped_status_read_still_drops_hidden_accounts(monkeypatch, tmp_path) -> None:
    """The panel asks for status with NO region, and that must not disable the hide filter.

    `_accounts_for_region("")` used to return `upstream.accounts_view()` — every credential,
    unfiltered — as an early return. The panel's real call passes `region=""`, so the hide
    filter written below that return never executed for the user at all: 删除 looked
    correct, 保存 re-read status, and the account came straight back. Two earlier rounds of
    fixing the draft and the store both "passed" because every test called the function
    with an explicit region and never took this branch.
    """
    import plugin_api

    rows = [{"id": "keep", "backend": "domestic"},
            {"id": "gone", "backend": "domestic"}]
    # The unscoped read projects upstream.accounts_view(); the scoped one reads
    # credentials.accounts_for(region). Both must drop hidden accounts.
    monkeypatch.setattr(upstream, "accounts_view",
                        lambda: {"ok": True, "accounts": list(rows)})
    monkeypatch.setattr(credentials, "accounts_for", lambda region: list(rows))
    monkeypatch.setattr(credentials, "active", lambda region: {})
    monkeypatch.setattr(pool, "hidden_ids", lambda region=None: ["gone"])

    for scope in ("", "cn"):
        view = plugin_api._accounts_for_region(scope)
        ids = [row["id"] for row in view["accounts"]]
        assert "gone" not in ids, f"hidden account survived an unscoped read ({scope!r})"
        assert "keep" in ids, f"the filter dropped a visible account ({scope!r})"
