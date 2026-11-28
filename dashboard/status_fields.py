"""上游设置卡片要的字段（对应 `status-paths.ts` 的 `WorkBuddyWeb*` 接口）。

## 这个模块解决什么问题

我们的 `/status` 原本只回自己需要的字段（`accounts` / `settings` / `checkin`），
而上游卡片读的是一组**具名结构**：`WorkBuddyWebPool`、`WorkBuddyWebPoolAccount`、
`WorkBuddyWebCheckin`、`WorkBuddyWebCredits`、`WorkBuddyWebModel`、`WorkBuddyWebTpsResult`、
`WorkBuddyWebRecovery`、`WorkBuddyWebProbeResult`、`WorkBuddyWebAccount`。
字段名对不上，卡片就只能显示一半——这就是"设置面 69%"的实质。

## 三条纪律

1. **字段在，语义在**：取不到的值给 `None` 并在 `*Source` 里说明来源，绝不编一个数字。
2. **每个 builder 都不许抛**：卡片是只读展示，一个字段取不到不该让整页 500。
3. **名字用上游的**：`snake_case` 版照旧保留（我们自己代码在用），这里只补上游具名块。
"""

from __future__ import annotations

import pathlib
import time
from typing import Any

#: 探测用的输入规模（上游 `DEFAULT_PROBE_INPUT_TOKENS`）。
DEFAULT_PROBE_INPUT_TOKENS = 25000


def _auto_checkin_attempt() -> dict[str, Any]:
    """Today's auto-check-in attempt record, or {} when nothing was tried."""
    try:
        import auto_checkin

        record = auto_checkin.last_attempt()
    except Exception:  # noqa: BLE001 - a missing log must not fail the status read
        return {}
    return record if isinstance(record, dict) else {}


def _safe(fn, default):
    try:
        return fn()
    except Exception:  # noqa: BLE001 - 一个字段失败不该毁掉整页
        return default


def _ms(seconds: Any) -> int | None:
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return None
    return int(value * 1000) if value > 0 else None


# ── account ──────────────────────────────────────────────────────────────────


def account_block(credential: dict[str, Any] | None = None) -> dict[str, Any]:
    """`WorkBuddyWebAccount`：当前选中的账号 + 令牌绝对到期时刻。"""
    entry: dict[str, Any] = credential or {}
    if not entry:
        try:
            import credentials

            entry = credentials.active() or {}
        except Exception:  # noqa: BLE001
            entry = {}
    auth = entry.get("auth") if isinstance(entry.get("auth"), dict) else {}
    return {
        "id": entry.get("id") or "",
        "accountName": entry.get("nickname") or entry.get("id") or "",
        "domain": auth.get("domain") or entry.get("endpoint") or "",
        "source": "direct" if entry.get("auth") else "none",
        "selected": bool(entry.get("active", True)) if entry else False,
        "tokenExpiresAtMs": _ms(auth.get("expiresAt")),
    }


# ── pool ─────────────────────────────────────────────────────────────────────


def _hidden_rows(hidden_ids: set[str], region: Any) -> list[dict[str, str]]:
    """Name each hidden account from the credential store.

    Must not read `rows`: hidden accounts are excluded from that projection by
    definition, so asking it about hidden ids always answers "none of them", which is
    how the list came to show 0 hidden accounts immediately after something was hidden.
    A name we cannot resolve still gets listed — losing the label is acceptable, losing
    the row is not, because that row is the only way back.
    """
    if not hidden_ids:
        return []
    names: dict[str, str] = {}
    try:
        import credentials

        for entry in credentials.load():
            account_id = str(entry.get("id") or "")
            if account_id in hidden_ids:
                names[account_id] = str(entry.get("nickname") or account_id)
    except Exception:  # noqa: BLE001
        pass
    return [{"id": account_id, "nickname": names.get(account_id, account_id)}
            for account_id in sorted(hidden_ids)]


def _pool_members(region: str = "cn") -> list[str]:
    """成员 id 列表；顺手把桥接时代的旧 id 对齐掉（`pool.reconcile()`）。

    `region` 一路透传到 `reconcile()`。不传的话 reconcile 会读默认区域的成员表，
    国际版面板就会拿国内版的 id 去比国际版账号——每一个都对不上，界面于是渲染出
    一整批并不存在的「失效成员」。
    """
    try:
        import pool

        result = pool.reconcile(region)
        return [str(item) for item in (result.get("members") or [])]
    except Exception:  # noqa: BLE001
        return []


def _target_model() -> tuple[str, str]:
    """池探测/切换用的目标模型，以及它的来源。

    Empty string means 「自动」: the caller then resolves a free model out of the
    region's own catalog. That distinction matters — a saved model that no longer
    exists must read as stale, not silently fall back to the default id, because
    the user would be paying for a model they did not pick.
    """
    try:
        import probe_state

        target = str(probe_state.read_pref("target_model") or "")
        if target:
            return target, "settings"
    except Exception:  # noqa: BLE001
        pass
    return "deepseek-v4-flash", "default"


def _probe_input_tokens() -> int:
    """测试请求体积：用户保存的值，或模块默认（2.5 万）。"""
    try:
        import probe_state

        raw = probe_state.read_pref("probe_input_tokens")
        if isinstance(raw, int) and raw > 0:
            return raw
    except Exception:  # noqa: BLE001
        pass
    return DEFAULT_PROBE_INPUT_TOKENS


def pool_block(accounts: list[dict[str, Any]] | None = None, *,
               fast: bool = False, region: str = "cn") -> dict[str, Any]:
    """`WorkBuddyWebPool`：成员、顺序、目标模型、签到能力。

    ``fast`` 表示「首帧，不许发网络请求」。`pool.summary()` 会给每一行补上账本读数，
    而账本要按账号逐个请求上游——本机 8 个账号实测 14.5 秒。之前 fast 模式照样走
    这条路（`_collect_status` 传了缓存余额，但 `pool_block` 自己又去调了一次
    `pool.summary`），于是「fast」实际比 full 还慢，卡片首帧仍然要等十几秒。
    fast 分支只用本地事实：限流原因、成员、幽灵成员、隐藏列表都读本地文件。
    """
    rows = accounts or []
    members = _pool_members(region)
    names = {str(row.get("id")): str(row.get("nickname") or row.get("id") or "") for row in rows}
    target, source = _target_model()

    # Both live in our own pool store; read them defensively so a missing module
    # or a corrupt file degrades to "no manual order / no measurements" rather
    # than taking the whole status payload down.
    manual_order: list[str] = []
    probes: dict[str, dict] = {}
    pool_warning = None
    ghost_members: list[dict] = []
    hidden: list[dict[str, Any]] = []
    try:
        import pool

        manual_order = pool.manual_order(region)
        probes = pool.probes(region)
        if fast:
            # No ledger, no `summary()`. `excludedBy` is what the warning rule reads,
            # and it is computed from local probe facts only.
            annotated = []
            for row in rows:
                account_id = str(row.get("id") or "")
                try:
                    code = pool._excluded_reason(row, account_id)  # noqa: SLF001
                except Exception:  # noqa: BLE001
                    code = None
                annotated.append({**row, "excludedBy": code})
            # The warning is a statement about THIS region's pool ("on but nothing
            # picked"), so it must read this region's state. Passing no region read the
            # default one and then judged the international rows against it.
            pool_warning = pool._pool_warning(pool.state(region), annotated)  # noqa: SLF001
            ghost_members = pool._ghost_members(rows, members, region)  # noqa: SLF001
            hidden_ids = set(pool.hidden_ids(region))
            # Build from the credential store, NOT from `rows`. A hidden account is
            # invisible precisely because it was removed from `rows`, so filtering the
            # visible rows by "is hidden" can only ever return the empty set - the list
            # then renders as "已隐藏 0" right after the user hid something, and the 删除
            # button looks like it did nothing. The store is the only place a hidden id
            # still has a name to show.
            hidden = _hidden_rows(hidden_ids, region)
        else:
            # Always ask for the summary, even with no rows: the warning is about the
            # pool's configuration ("on but nothing picked"), which does not depend on
            # whether an account list was passed in. Deriving it from an empty row list
            # would silently report "no warning" exactly when the user needs it.
            summary = pool.summary(accounts=rows, region=region) if rows else pool.summary(region=region)
            pool_warning = summary.get("warning")
            ghost_members = summary.get("ghost_members") or []
            # The hidden list comes from the SAME summary. A second `pool.summary()`
            # here cost a second full pass over the ledger on the one path that
            # already pays for it.
            for row in summary.get("hidden_accounts") or []:
                hidden.append({"id": str(row.get("id") or ""),
                               "nickname": str(row.get("nickname") or row.get("name") or "")})
    except Exception:  # noqa: BLE001
        manual_order, probes = [], {}

    known: set[str] = set()
    try:
        import catalog

        known = set(catalog.load())
    except Exception:  # noqa: BLE001
        pass

    try:
        import credentials

        active = credentials.active() or {}
        enterprise = bool(active.get("enterpriseId"))
    except Exception:  # noqa: BLE001
        active, enterprise = {}, False

    done_today = False
    try:
        import daily_done

        done_today = str(active.get("id")) in daily_done.done_ids("checkin")
    except Exception:  # noqa: BLE001
        pass

    return {
        "hiddenAccounts": hidden,
        "memberAccountIds": members,
        # 企业账号没有签到写入，所以"能不能签"是能力问题而不是状态问题
        "checkinSupported": not enterprise,
        "autoCheckinToday": done_today,
        # Today's attempt tally. A success needs no explanation; a failure does — without the count
        # and instant a repeated refusal was invisible, and a user could not tell a broken switch
        # from a signed-out account from an upstream "already signed in".
        "autoCheckinAttempt": _safe(_auto_checkin_attempt, {}),
        "targetModelId": target,
        "targetModelSource": source,
        # Which region's sign-in this panel should start. The card has read
        # `pool.loginBackend` all along and fallen back to 'domestic' when it was
        # missing — and it was ALWAYS missing, so the 国际版 tab offered a CN QR
        # code and a CN login link no matter what the user picked. The two regions
        # are separate channels (different hosts, different credentials, refused
        # across each other), so this is the field that decides which one is used.
        "loginBackend": "global" if region == "global" else "domestic",
        "staleTargetModelId": target if known and target not in known else None,
        # The user's explicit priority order, which is NOT the membership list and
        # NOT the automatic policy. Empty means "let `order` decide". Reporting
        # members here (as this used to) made the card unable to tell a manual
        # order from the default one.
        "orderAccountIds": manual_order,
        "orderMode": "manual" if manual_order else "auto",
        "probeInputTokens": _probe_input_tokens(),
        # Probe measurements outlive the request that produced them, so the card
        # can show "tested 3 min ago · usable" without re-spending credits.
        "probes": probes,
        # Ids signed today, from the batch store: a row can say "已签" without
        # re-asking the upstream on every render.
        "poolCheckinToday": _checkin_today(),
        # How often the card should re-read. Published so the card does not hardcode a
        # number the user cannot change; 0 means the timer is off.
        "pollIntervalMs": _poll_interval_ms(),
        "pollIntervalChoices": list(_poll_interval_choices()),
        # Why a batch/rotation would find nobody, and members with no local
        # sign-in behind them. Both come from pool.summary so the card and the CLI
        # read one source rather than each deriving its own answer.
        "warning": pool_warning,
        "ghostMembers": ghost_members,
        # The card counts `memberAccountIds` directly; an "effective" variant existed only
        # while the card read it, and a field nothing reads is how the payload drifts.
        "memberNames": [names.get(member, member) for member in members],
    }


def _poll_interval_ms() -> int:
    """The stored refresh interval, clamped to the values the backend accepts."""
    try:
        import shim

        raw = shim.settings().get("poll_interval_ms")
        if isinstance(raw, int) and raw in shim.POLL_INTERVALS_MS:
            return raw
        return shim.DEFAULT_SETTINGS["poll_interval_ms"]
    except Exception:  # noqa: BLE001 - a readout must not fail on a settings read
        return 300000


def _poll_interval_choices() -> tuple[int, ...]:
    """The intervals a caller may pick, so the card can offer them without guessing."""
    try:
        import shim

        return shim.POLL_INTERVALS_MS
    except Exception:  # noqa: BLE001
        return (0, 60000, 120000, 300000, 600000, 1800000)


def _checkin_today() -> list[str]:
    """Account ids marked as signed today, from the local batch store.

    Read from `daily_done` rather than from the upstream: the row already knows a
    mark was written, and asking the network per row would make every render pay
    for a fact we recorded ourselves.
    """
    try:
        import daily_done

        return list(daily_done.done_ids("checkin"))
    except Exception:  # noqa: BLE001 - a missing store is "nothing signed yet"
        return []


def pool_account_block(row: dict[str, Any], *, credits_row: dict[str, Any] | None = None,
                       probes: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """One pool row: whether it can be used, why not, and WHEN it recovers.

    excludedBy is a CODE (see pool.EXCLUSION_CODES) so the card can translate it, and
    retryAtMs is the instant the account becomes usable again — DSH prints
    「被限流 · 约 7 小时后恢复」 and needs that number.
    """
    credit = credits_row or {}
    target, source = _target_model()
    account_id = str(row.get("id") or "")

    # Ask the pool, not a second copy of the rule: the card and suggest() must not disagree
    # about whether an account is benched.
    code: str | None = None
    retry_at: float | None = None
    try:
        import pool

        # `probes` is read once by the caller and reused: the function used to call
        # `pool.probes()` per row, which is one disk read per account inside the fast path.
        facts = (probes if probes is not None else pool.probes()).get(account_id) or {}
        code = pool._excluded_reason(row, account_id)  # noqa: SLF001
        retry_at = pool._failure_until(facts)  # noqa: SLF001
    except Exception:  # noqa: BLE001 - a status read must not fail on this

        code, retry_at = None, None

    nearest = credit.get("nearest_expiry")
    return {
        "id": account_id,
        "nearestExpiryMs": _ms_from_text(nearest),
        "excludedBy": code,
        # Epoch milliseconds, or None when usable or when the upstream stated no time.
        "retryAtMs": int(retry_at * 1000) if isinstance(retry_at, (int, float)) else None,
        "canCheckin": not row.get("enterprise"),
        "testModelId": target,
        "testModelSource": source,
        "staleTestModelId": None,
    }


def _ms_from_text(value: Any) -> int | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = time.strptime(value, "%Y-%m-%d %H:%M:%S")
        return int(time.mktime(parsed) * 1000)
    except (ValueError, OverflowError):
        return None


# ── checkin ──────────────────────────────────────────────────────────────────


def checkin_block(status: dict[str, Any] | None = None) -> dict[str, Any]:
    """`WorkBuddyWebCheckin`：连签细节 + 按钮文案。"""
    data = status or {}
    next_streak = data.get("next_streak_day")
    bonus_days = data.get("streak_bonus_days")
    bonus_credit = data.get("streak_bonus_credit")
    if data.get("today_checked_in"):
        label = "今日已签"
    elif bonus_credit:
        label = f"签到可得 {bonus_credit} 积分"
    else:
        label = "签到"
    streak_days = data.get("streak_days")
    return {
        "todayCheckedIn": bool(data.get("today_checked_in")),
        # 当前连签天数（上游卡片直接显示这个；next_streak_day 是"下一个档位"）
        "streakDays": streak_days if isinstance(streak_days, int) else None,
        "isStreakDay": bool(data.get("is_streak_day")),
        "nextStreakDay": next_streak if isinstance(next_streak, int) else None,
        "streakBonusDays": bonus_days if isinstance(bonus_days, int) else None,
        "streakBonusCredit": bonus_credit if isinstance(bonus_credit, (int, float)) else None,
        "claimButtonText": label,
    }


# ── credits ──────────────────────────────────────────────────────────────────


def credits_block(credits: dict[str, Any] | None = None) -> dict[str, Any]:
    """`WorkBuddyWebCredits` + 逐包字段的上游命名。

    包按 `(PackageName, SubProductCode)` 聚合成一行（`upstream._group_packages`），
    否则 21 个包里有 20 个同名「运营裂变包」会在面板上画成 20 行同样的字。
    聚合是**展示**口径：合计、包数、组内最近到期日；`deadlines_differ` 为真时
    前端应当说「到期日不一」而不是挑一个日期冒充全部。
    """
    payload = credits or {}
    rows = []
    nearest_ms: int | None = None
    for row in payload.get("accounts") or []:
        for package in row.get("package_rows") or []:
            expires = _expiry_ms(package)
            if isinstance(expires, int) and (nearest_ms is None or expires < nearest_ms):
                nearest_ms = expires
        # Prefer the server-side grouping when it exists; fall back to per-pack rows
        # so a status document written by an older build still renders.
        groups = row.get("package_groups")
        if isinstance(groups, list) and groups:
            for group in groups:
                rows.append({
                    "packageName": group.get("name") or "",
                    "remain": _remaining_of({"remaining": group.get("remaining")}),
                    "expiresAtMs": group.get("soonest_expiry_ms"),
                    "cycleRefreshMs": None,
                    "monthly": str(group.get("kind") or "").endswith("subscription"),
                    "packCount": group.get("count"),
                    "deadlinesDiffer": bool(group.get("deadlines_differ")),
                })
            continue
        for package in row.get("package_rows") or []:
            expires = _expiry_ms(package)
            rows.append({
                "packageName": package.get("name") or "",
                "remain": _remaining_of(package),
                "expiresAtMs": expires,
                # 月包才有周期刷新；包数据里没有就是 None，不编 0
                "cycleRefreshMs": None,
                "monthly": bool(package.get("monthly")),
            })
    return {
        "totalRemaining": payload.get("total_remaining"),
        "nearestExpiryMs": nearest_ms,
        "packages": rows,
    }


def _expiry_ms(package: dict[str, Any]) -> int | None:
    """A package deadline in ms, whichever spelling the payload used."""
    value = package.get("expires_at_ms")
    if isinstance(value, int):
        return value
    seconds = package.get("expires_at")
    if isinstance(seconds, (int, float)) and seconds:
        return int(seconds * 1000)
    return None


def _remaining_of(package: dict[str, Any]) -> float | None:
    for key in ("remain", "remaining"):
        value = package.get(key)
        if isinstance(value, (int, float)):
            return float(value)
    return None


def _lapsing_soon(row: dict[str, Any]) -> float | None:
    """Credits on this account that lapse inside the pool's expiring window.

    Delegates to `pool._expiring_credit_of` instead of re-deriving the rule, because a
    second copy drifted: this one only summed `package_rows`, so an account whose ledger
    carried a `nearest_expiry_at` but no per-package detail showed a blank while the
    ordering had already decided its whole balance was lapsing. The panel and the
    routing then disagreed about the same account, which is the exact bug the ordering
    was fixed for. One producer, one answer.

    Returns None (not 0.0) when the row carries no deadline at all: "unknown" and
    "nothing expiring" are different claims and the card draws them differently.
    """
    try:
        import pool
    except Exception:  # noqa: BLE001 - a panel must render without the pool module
        return None
    rows = row.get("package_rows")
    has_package_detail = isinstance(rows, list) and any(isinstance(p, dict) for p in rows)
    has_deadline = any(row.get(key) for key in ("nearest_expiry_at", "nearest_expiry", "nearestExpiry"))
    if not has_package_detail and not has_deadline:
        return None
    try:
        return pool._expiring_credit_of(row)  # noqa: SLF001 - the rule lives in one place
    except Exception:  # noqa: BLE001
        return None


def account_credit_block(row: dict[str, Any]) -> dict[str, Any]:
    """`WorkBuddyWebAccountCredit`：单个账号的余额 + 最近到期。"""
    packages = row.get("package_rows") or []
    nearest = min((moment for moment in (_expiry_ms(p) for p in packages)
                   if isinstance(moment, int)), default=None)
    return {
        "id": row.get("id"),
        "selected": bool(row.get("active")),
        "liveRemaining": row.get("live_remaining"),
        "expiringSoon": _lapsing_soon(row),
        "nearestExpiryMs": nearest,
        "excludedBy": None,
    }


# ── models ───────────────────────────────────────────────────────────────────


def _bare_multiplier(raw: Any) -> str:
    """`x0.29 credits` → `x0.29`.

    Two formats reach us: the seed stores `x0.29 credits`, the live roster stores
    the bare `x0.29`. The picker shows the multiplier next to the model name, where
    a trailing `credits` would read as `Hy4 flash (x0.29 credits)` — the word is
    already implied by the column, so it is stripped here rather than in the card.

    An empty credits field stays empty: it means "the upstream published no rate",
    and inventing `x1.00` for those 22 models would misprice them.
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.lower().endswith("credits"):
        text = text[: -len("credits")].strip()
    return text


def model_block(row: dict[str, Any]) -> dict[str, Any]:
    """`WorkBuddyWebModel`：上下文、倍率、活动标签、原生模态。"""
    try:
        import native_modality

        multimodal = native_modality.native_modality_of(str(row.get("id") or "")) == "multimodal"
        verified = native_modality.is_verified(str(row.get("id") or ""))
    except Exception:  # noqa: BLE001
        multimodal, verified = False, False
    promos = [promo.get("label") for promo in (row.get("promotions") or []) if isinstance(promo, dict)]
    return {
        "id": row.get("id"),
        # The picker labels an option by `name`, and falls back to the raw id when
        # there is none — which is how `hy4flash-free` showed up as `hy4flash-free`
        # instead of `Hy4 flash`. Carried here so the card never has to guess.
        "name": row.get("name") or row.get("id"),
        "contextWindow": row.get("maxInputTokens") or row.get("context"),
        "nativeContextWindow": row.get("maxInputTokens"),
        "maxTokens": row.get("maxOutputTokens") or row.get("max_output"),
        "creditMultiplier": row.get("credits"),
        # Same fact as `creditMultiplier`, without the trailing `credits` word, so the
        # option label can read `Hy4 flash (x0.00)` like the upstream's own picker.
        "multiplier": _bare_multiplier(row.get("credits")),
        "multimodal": multimodal,
        "visionVerified": verified,
        "promos": promos,
        # `roster_seen.mark` writes these onto every roster row, but nothing carried
        # them to the card — so "new" was a recorded fact nobody could see. Both are
        # passed through rather than recomputed: the store already decided.
    }


def _ms_from_epoch(value: Any) -> int | None:
    """Epoch seconds from the roster store, as milliseconds for the card."""
    if isinstance(value, (int, float)) and value > 0:
        return int(float(value) * 1000)
    return None


def pool_model_block(row: dict[str, Any]) -> dict[str, Any]:
    """`WorkBuddyWebPoolModel`：池里展示模型时只需要倍率。"""
    return {"id": row.get("id"), "creditMultiplier": row.get("credits")}


# ── runtime numbers ──────────────────────────────────────────────────────────


def tps_block() -> dict[str, Any]:
    """`WorkBuddyWebTpsResult`：最近一次请求的速度画像（来自 shim 事件）。"""
    event: dict[str, Any] = {}
    try:
        import os

        import shim

        # WORKBUDDY_STATE_DIR 优先：测试沙箱与被重定向的状态目录必须读到自己的事件文件，
        # 否则测试会去读用户真实的事件（也就会读到别人的 84 tok/s）。
        override = os.environ.get("WORKBUDDY_STATE_DIR")
        base = pathlib.Path(override) if override else shim.state_dir()
        path = base / "shim-events.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines()[-20:]
        import json

        for line in reversed(lines):
            candidate = json.loads(line)
            if candidate.get("status") == 200 and candidate.get("tokens"):
                event = candidate
                break
    except Exception:  # noqa: BLE001
        event = {}
    tokens = event.get("tokens")
    return {
        "tokensPerSecond": event.get("tps"),
        "timeToFirstTokenMs": event.get("ttft_ms"),
        "outputTokens": tokens,
        "elapsedMs": event.get("ms"),
        "samples": 1 if tokens else 0,
        "model": event.get("model"),
        "at": event.get("at"),
    }


def recovery_block(region: str = "cn") -> dict[str, Any]:
    """`WorkBuddyWebRecovery`：被拒之后"换账号"还是"重新登录"。"""
    try:
        import credential_recovery
        import credentials

        active = credentials.active(region) or {}
        if not active:
            return {"usableAccount": None, "reloginRequired": True}
        result = credential_recovery.recover(region, str(active.get("id") or ""))
        usable = result.get("usable_account")
        return {
            "usableAccount": ({
                "accountId": usable.get("account_id"),
                "accountName": usable.get("account_name"),
            } if usable else None),
            "reloginRequired": bool(result.get("relogin_required")),
        }
    except Exception:  # noqa: BLE001
        return {"usableAccount": None, "reloginRequired": False}


def probe_block() -> dict[str, Any]:
    """`WorkBuddyWebProbeResult`：429 恢复时刻与来源。

    我们不在卡片里发起真实探测（那要花积分），所以这里只回"没有探测结果"，
    并明确 `retrySource: "unknown"`——留空比编一个恢复时间诚实。
    """
    return {"retryAtMs": None, "retrySource": "unknown", "elapsedMs": None}


def compose(accounts: list[dict[str, Any]] | None = None,
            checkin: dict[str, Any] | None = None,
            credits: dict[str, Any] | None = None,
            models: list[dict[str, Any]] | None = None,
            *, fast: bool = False, region: str = "cn") -> dict[str, Any]:
    """把上游具名块一次性拼好。任何一块失败都只影响它自己。

    ``fast`` 只影响 `pool` 那一块：它是唯一会去读账本的 builder。首帧不许发网络请求，
    所以这条路径必须能被告知这一点，否则 `?detail=fast` 依旧要等十几秒。
    """
    credit_rows = {str(row.get("id")): row for row in (credits or {}).get("accounts") or []}
    # One read for the whole build. See the note in `pool_account_block`.
    probe_facts: dict[str, dict[str, Any]] = _safe(
        lambda: __import__("pool").probes(), {}) or {}
    return {
        "account": _safe(lambda: account_block(), {}),
        "pool": _safe(lambda: pool_block(accounts, fast=fast, region=region), {}),
        "poolAccounts": [
            # `row.get(id)` passed the BUILTIN, so the credits lookup was always
            # `None` and every pool row lost its balance/expiry figures.
            _safe(lambda row=row: pool_account_block(
                row, credits_row=credit_rows.get(str(row.get("id"))),
                probes=probe_facts), {})
            for row in (accounts or [])
        ],
        "checkin": _safe(lambda: checkin_block(checkin), {}),
        "credits": _safe(lambda: credits_block(credits), {}),
        "accountCredits": [_safe(lambda row=row: account_credit_block(row), {})
                           for row in (credits or {}).get("accounts") or []],
        "models": [_safe(lambda row=row: model_block(row), {}) for row in (models or [])],
        "poolModels": [_safe(lambda row=row: pool_model_block(row), {}) for row in (models or [])],
        "tps": _safe(tps_block, {}),
        "recovery": _safe(recovery_block, {}),
        "probe": _safe(probe_block, {}),
    }
