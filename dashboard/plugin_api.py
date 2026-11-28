"""Backend routes for the WorkBuddy desktop card — ``/api/plugins/hermes-workbuddy-connect/``.

The desktop half (``desktop/plugin.js``) cannot talk to the loopback bridge
directly: the renderer's origin would hit CORS, and shipping a token in the
front end would be worse. Instead this router runs inside the gateway process,
imports the plugin's own ``bridge``/``catalog`` modules, and exposes a small
read-mostly surface that the card polls.

Every handler returns a JSON object and never raises: the card renders an error
state from ``{"ok": false, "error": ...}`` instead of a blank panel.

Blocking bridge calls are pushed to a worker thread — these handlers run on the
gateway's event loop, and a slow upstream must not stall it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Response

# The plugin root holds catalog.py / overrides.py / provider_install.py.
_PLUGIN_ROOT = Path(__file__).resolve().parent.parent
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

import catalog  # noqa: E402
import model_settings  # noqa: E402
import overrides  # noqa: E402
import provider_install  # noqa: E402
import upstream  # noqa: E402

logger = logging.getLogger(__name__)

router = APIRouter()

# The status bar polls this; the credit ledger costs one upstream round-trip.
_STATUS_TTL = 45.0
#: Hard ceiling on one full status read. The host's HTTP layer abandons the request
#: well before this, so going past it means the caller gets a timeout instead of a
#: payload — that is how the status pill disappeared. Set below the shortest caller
#: deadline rather than above the slowest read.
_STATUS_BUDGET = 20.0
#: One entry per region scope ("all" for an unscoped read). Keyed rather than
#: single-slot because `?region=` means two requests can legitimately want two
#: different payloads inside one TTL.
_status_cache: dict[str, dict[str, Any]] = {}


import local_store

def invalidate_status() -> None:
    """Drop every cached scope. Called after anything that changes the ledger."""
    _status_cache.clear()


def _overrides_path() -> Path:
    return provider_install.provider_target() / "overrides.json"


def _report_path() -> Path:
    """Where the desktop half drops what it registered, or why it failed.

    A packaged Electron build has no readable console, so this file is the only
    way to see the renderer side of the card.
    """
    return local_store.data_dir() / "desktop-plugin-report.jsonl"


#: Largest transfer payload the import route accepts, in characters. Upstream names
#: TRANSFER_BODY_LIMIT (64 MiB) for the same route. A credential export is kilobytes, so this
#: is generous by four orders of magnitude and still bounds the memory a single request can
#: allocate: without it an oversized body is read, parsed and only then found unusable.
TRANSFER_BODY_LIMIT = 64 * 1024 * 1024

REGIONS = ("cn", "global")
DEFAULT_REGION = "cn"


class UnknownRegion(ValueError):
    """A `?region=` value that is not one of the two the vendor runs."""


def region_of(value, *, default=None) -> str:
    """Validate a region parameter; unknown values raise rather than guess.

    Upstream answers 400 on an unknown region, and that is right: silently falling
    back to CN would show a user the wrong account's credits while looking like a
    successful read. `default=None` means "no region filter" (the both-regions
    view a caller that never mentions region still gets).
    """
    text = str(value or "").strip().lower()
    if not text:
        return "" if default is None else str(default)
    if text not in REGIONS:
        raise UnknownRegion(f"unknown region: {text} (allowed: {', '.join(REGIONS)})")
    return text


def _hidden_ids_for_rows(rows: list[dict[str, Any]], region: str) -> set[str]:
    """Which of these rows the pool's hide list covers.

    The hide list is per region, and an account belongs to exactly one backend, so
    the honest answer is "hidden in its own region's list". A single-region read uses
    that region's file directly; an unscoped read (the card asks for `/status` with no
    region) has to consult each row's own backend — matching the whole list against one
    region would either show a hidden account again or hide an account the user never
    touched.
    """
    try:
        import pool as _pool_module

        if region:
            return set(_pool_module.hidden_ids(region))
        hidden: set[str] = set()
        for key in ("cn", "global"):
            hidden |= set(_pool_module.hidden_ids(key))
        return hidden
    except Exception:  # noqa: BLE001 - an unreadable list is "nothing hidden"
        return set()


def _accounts_for_region(region: str) -> dict:
    """The account view narrowed to one region; empty region keeps the full view.

    Region lives on each credential entry (`backend`), and `credentials.accounts_for`
    already filters on it — so this projects rather than re-derives.

    Both branches drop the accounts hidden for the pool. Hiding is what the card's
    删除 button does, and this projection is the ONLY list the table renders, so
    skipping the filter here made 删除 look dead: the hide was written, the card
    reloaded, and the row came straight back from the credential store. The unscoped
    branch was worse than a no-op — it did not even have the opportunity to filter.
    """
    if not region:
        view = upstream.accounts_view()
        if not isinstance(view, dict):
            return view
        rows = [row for row in (view.get("accounts") or []) if isinstance(row, dict)]
        hidden = _hidden_ids_for_rows(rows, "")
        kept = [row for row in rows if str(row.get("id") or "") not in hidden]
        return {**view, "accounts": kept, "hiddenCount": len(rows) - len(kept)}
    try:
        import credentials  # noqa: PLC0415 - lazy, like the other optional modules

        rows = credentials.accounts_for(region)
        active = credentials.active(region) or {}
        active_id = str(active.get("id") or "")
    except Exception as exc:  # noqa: BLE001 - an unreadable store is an error payload
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}", "accounts": []}

    hidden = _hidden_ids_for_rows(rows, region)
    projected = []
    skipped = 0
    for index, entry in enumerate(rows):
        account_id = str(entry.get("id") or "")
        if not account_id:
            continue
        if account_id in hidden:
            skipped += 1
            continue
        projected.append({
            "id": account_id,
            "uid": entry.get("uid") or "",
            "nickname": entry.get("nickname") or "",
            "backend": entry.get("backend") or region,
            "active": (account_id == active_id) if active_id else index == 0,
        })
    settings = {}
    try:

        settings = local_store.local_settings()  # noqa: SLF001 - shared shape
    except Exception:  # noqa: BLE001
        settings = {}
    return {"ok": True, "accounts": projected, "source": "direct",
            "region": region, "settings": settings, "hiddenCount": skipped}


def _cached_credits() -> dict[str, Any]:
    """The balance snapshot already in memory, with no network read.

    Fast mode must answer immediately, so it shows whatever the last real read
    left behind — and marks the response `detail: fast` rather than pretending the
    figure is current. An empty cache yields an empty payload: a card with no
    balance is honest, a card with an invented one is not.
    """
    try:
        cached = upstream._credits_view_cache.get("payload")  # noqa: SLF001
    except Exception:  # noqa: BLE001 - a missing cache is simply no figures
        return {}
    return cached if isinstance(cached, dict) else {}


#: Last successful check-in read, so `?detail=fast` can answer without a POST.
#: `upstream.checkin_status()` is a real upstream round-trip (measured 1.3 s here);
#: a first paint must not pay it. Full mode refreshes this on every read.
_CHECKIN_CACHE: dict[str, Any] = {"at": 0.0, "payload": {}}


def _cached_checkin() -> dict[str, Any]:
    """The last check-in read, with no network round-trip.

    An empty cache yields `{}` rather than a fabricated "not checked in": the card
    renders a missing field as 未知, and inventing `today_checked_in: False` would
    claim the user has not signed in when nobody has asked the upstream yet.
    """
    payload = _CHECKIN_CACHE.get("payload")
    return payload if isinstance(payload, dict) else {}


def _read_checkin() -> dict[str, Any]:
    """Read the check-in status and remember it for the next fast paint."""
    try:
        payload = upstream.checkin_status()
    except Exception as exc:  # noqa: BLE001 - a status read must not 500 the card
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    if isinstance(payload, dict) and payload.get("ok"):
        _CHECKIN_CACHE.update({"at": time.time(), "payload": payload})
    return payload if isinstance(payload, dict) else {}


def _safe_shim_status() -> dict[str, Any]:
    """`shim.status()` with the failure swallowed.

    A status read must not fail because the service probe did: the panel renders the rest of the
    payload, and "unknown" is a rendered state.
    """
    try:
        import shim

        return shim.status()
    except Exception as exc:  # noqa: BLE001
        return {"running": False, "ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _jwt_expiry_ms(token: str) -> int | None:
    """从一枚 JWT 里读 `exp`，折成毫秒时间戳；读不出就给 None。

    为什么不用 `credentials` 里的 `expiresAt`：真实登录记录里它是 **0**（这个上游
    不下发有效期字段），所以用它会算出一个 1970 年的日期。token 自己的 `exp` 才是
    权威——它同时是上游拒绝这枚 token 的依据。

    只读 payload，**不校验签名、不打印任何片段**：这里要一个时间戳，不是要验证身份。
    """
    parts = str(token or "").split(".")
    if len(parts) != 3:
        return None
    body = parts[1]
    try:
        padding = "=" * (-len(body) % 4)
        claims = json.loads(base64.urlsafe_b64decode(body + padding))
    except (ValueError, TypeError):
        return None
    if not isinstance(claims, dict):
        return None
    exp = claims.get("exp")
    if not isinstance(exp, (int, float)) or exp <= 0:
        return None
    return int(float(exp) * 1000)


def _collect_status(region: str = "", detail: str = "full") -> dict[str, Any]:
    fast = str(detail or "").lower() == "fast"
    # A full status read probes the service port, and with it stopped
    # that probe waits for its timeout — measured at 2.04s, which was the largest
    # cost in this function. The bridge is an optional observation surface now, so
    # fast mode reports it from cached knowledge instead of dialling it.
    shim_state = ({"running": False, "base_url": "", "models": 0, "probed": False}
             if fast else _safe_shim_status())
    state = shim_state  # the legacy `bridge` field reports the same probe
    payload: dict[str, Any] = {"ok": True, "bridge": state,
                               "detail": "fast" if fast else "full"}
    # The SHIM is what serves the models now; `bridge` above probes the old 8790 proxy, which is an
    # optional observation surface. Same object as `state` — one probe, two names.
    payload["shim"] = shim_state
    # Echo the scope so a caller (and a test) can tell a scoped read from an
    # unscoped one without diffing the account lists.
    payload["region"] = region or "all"
    pool = _accounts_for_region(region)
    # 不再因为桥接没跑就返回空页面：账号、签到、余额现在都是直连的，桥接只是
    # 一个可选进程。之前这个提前返回让整张卡片在桥接停掉时显示"没有数据"。
    payload["accounts"] = pool.get("accounts") or [] if pool.get("ok") else []
    payload["settings"] = pool.get("settings") or {} if pool.get("ok") else {}
    if not pool.get("ok"):
        payload["accounts_error"] = pool.get("error")
    # fast mode must not dial the upstream either: a POST for the check-in costs ~1.3 s,
    # which alone blew the first-paint budget.
    payload["checkin"] = _cached_checkin() if fast else _read_checkin()

    # 诊断页需要的"可引用事实"。放在这里而不是让卡片另外调五个路由：一屏诊断要么
    # 一次读全、要么部分为空，而部分为空的诊断页最容易被读成"插件坏了"。
    # 每一行都必须有真实出处，取不到就报 null 让卡片写"未知"，绝不填一个像样的默认值。
    try:
        import catalog as _catalog
        import cn_gateway as _cn_gateway
        import credentials as _credentials
        import model_settings as _model_settings

        health = _pool().credential_health()
        document: dict[str, Any] = {
            "credentialRejected": bool(health.get("rejected")),
            "credentialSignedOut": bool(health.get("signed_out")),
            "credentialUnknown": len(health.get("unknown") or []),
        }
        if health.get("error"):
            document["refreshError"] = str(health["error"])
        payload["diag"] = document
        payload["cnGateway"] = _cn_gateway.configured()
        # 「上游域名」与「网关」是两个不同的问题：域名是品牌主机（billing / 配置
        # 文档的归属方），网关是这个 socket 实际连到哪。拿网关地址冒充域名会让
        # 这两行永远相等，而它们本该能不一致——那正是排查时要看的东西。
        try:
            import upstream as _upstream  # noqa: PLC0415

            base = _upstream.GLOBAL_BASE if region == "global" else _upstream.CN_BILLING
            # 这一行回答「上游是哪台主机」。`upstream` 的常量带 scheme，因为它是
            # 用来拼 URL 的；诊断页要的是主机名，所以在这里剥掉，而不是让前端各写
            # 一遍剥离逻辑——那迟早会有一处漏掉，显示成 `https://www.x.cn`。
            payload["domain"] = base.split("://", 1)[-1].rstrip("/")
        except Exception as exc:  # noqa: BLE001 - 域名读不到不该拖垮整张卡片
            payload["domain"] = None
            document["domainError"] = f"{type(exc).__name__}"

        # 「登录有效期至」只对**当前生效账号**有意义，其余账号的 exp 在诊断页会被读成
        # "这台机器什么时候掉线"。解析失败给 null，不编一个日期。
        active = next((row for row in (payload.get("accounts") or []) if row.get("active")), None)
        expires_ms = None
        if active:
            for credential in _credentials.load():
                if str(credential.get("id")) != str(active.get("id")):
                    continue
                raw = str(((credential.get("auth") or {}).get("accessToken")) or "")
                expires_ms = _jwt_expiry_ms(raw)
                break
        payload["tokenExpiresAtMs"] = expires_ms

        # 「已启用的模型」= 目录里有、且没有被逐模型设置关掉的那些。目录本身已经把
        # 关掉的模型删掉了（provider_install 在重建时删除），所以这两个数只有在
        # "设置关掉但还没重建"时才会不同——那正是需要看见的状态。
        settings_rows = _model_settings.load(region or "cn")
        disabled = [mid for mid, options in settings_rows.items()
                    if isinstance(options, dict) and options.get("enabled") is False]
        # Same allow-list as `web.models`: the live roster, not the saved catalog. Reading
        # `_catalog.load()` here counted all 52 published ids, so the panel's "enabled"
        # total disagreed with the list right below it.
        try:
            _r = upstream.roster(region=_region_key(region))
            _live = [str(row.get("id")) for row in (_r.get("models") or []) if row.get("id")]
        except Exception:  # noqa: BLE001
            _live = []
        payload["enabledModelIds"] = [
            mid for mid in (_live or list(_catalog.load())) if mid not in disabled
        ]
    except Exception as exc:  # noqa: BLE001 - 诊断字段缺失不该拖垮整张卡片
        payload["diag"] = {"error": f"{type(exc).__name__}: {exc}"}

    # 上游卡片的具名块（WorkBuddyWeb*）：字段名对齐，卡片才不会只显示一半。
    # 全部本地数据，不发网络请求——余额用已缓存的快照，模型用本地目录。
    try:
        import catalog
        import status_fields

        # The model list is per region, not global. `catalog.load()` reads one shared
        # snapshot with no region parameter, so the card showed the CN roster while the
        # user was looking at 国际版 (and vice versa) — the two catalogs differ in both
        # ids and prices, so that is a correctness bug, not a cosmetic one.
        #
        # `model_settings.load(region)` is the per-region source of truth: it holds the
        # rows the user has actually touched for THAT region. Catalog metadata is merged
        # in for whatever ids it happens to know; an id the catalog has never seen still
        # appears (with the settings' own fields) rather than being silently dropped,
        # which is the failure mode that hid `deepseek-v4.1-flash` before.
        _settings_for_region = model_settings.load(_region_key(region))
        _catalog = catalog.load()
        # The rows are the LIVE roster, not the settings map and not the saved catalog.
        #
        # `model_settings.load()` holds only the models the user has touched, and
        # `catalog.load()` holds EVERY id the upstream catalog has ever published (52 on
        # this machine: `quick-answer`, `glm-5.0-turbo`, `kimi-k2-thinking`,
        # `hy4-preview-*`, `deepseek-v3-*`, `codewise-*`). Building the list from either
        # one offered models the cli roster does not route, so the panel advertised a
        # choice that could not be selected. `upstream.roster()` is the only source that
        # answers "what can actually be picked", and it is region-scoped, so it is also
        # the correct answer for 国际版.
        #
        # The saved settings are still consulted — per model, for the values the user
        # set. They just cannot ADD a row.
        try:
            _roster_doc = upstream.roster(region=_region_key(region))
            _roster_rows = _roster_doc.get("models") if isinstance(_roster_doc, dict) else None
        except Exception:  # noqa: BLE001 - a dead roster falls back to the settings map
            _roster_rows = None
        if _roster_rows:
            _live_ids = [str(row.get("id")) for row in _roster_rows if row.get("id")]
        else:
            # No roster right now: show what the user configured rather than an empty
            # panel, since those ids at least reflect a real prior answer.
            _live_ids = [mid for mid in _settings_for_region if _catalog.get(mid)]
        model_rows = []
        for mid in _live_ids:
            row = _settings_for_region.get(mid) or {}
            merged = dict(_catalog.get(mid) or {})
            merged.update({k: v for k, v in row.items() if v is not None})
            model_rows.append({"id": mid, **merged})
        payload["web"] = status_fields.compose(
            accounts=payload.get("accounts") or [],
            checkin=payload.get("checkin") or {},
            # 余额要真的去取一次（内部有 300s 缓存），否则卡片永远是 ——。
            # fast mode must not wait on billing: use whatever the cache holds.
            # The TTL must match the ledger's own (`CREDITS_TTL`, 300s), not exceed
            # it. An hour-long TTL here meant a corrected balance could stay wrong
            # on the panel for up to an hour after the fix shipped — and "spend the
            # expiring credits first" is a decision the user makes off this number,
            # so staleness is a correctness bug, not a latency tradeoff.
            credits=(upstream.credit_balances() if not fast
                     else _cached_credits()),
            models=model_rows,
            fast=fast,
            region=_region_key(region),
        )
    except Exception as exc:  # noqa: BLE001 - 卡片其余部分仍然可用
        payload["web"] = {"error": f"{type(exc).__name__}: {exc}"}
    return payload


# ── batch progress ────────────────────────────────────────────────────────────
#
# A batch is one blocking call, so progress has to be observed from outside it.
# The endpoint creates an entry, threads an `on_step` callback through the pool
# function, and the card polls `/pool/batch/{id}`. The lock is per-registry, not
# per-entry: steps arrive from the batch thread and reads from the request thread.
import threading as _threading

_BATCH_TTL = 600.0
_batch_lock = _threading.Lock()
_batches: dict[str, dict[str, Any]] = {}


def _batch_start(kind: str, ids: list[str]) -> str:
    """Open a batch entry and return its id."""
    import uuid as _uuid

    batch_id = _uuid.uuid4().hex[:16]
    with _batch_lock:
        _expire_batches()
        _batches[batch_id] = {
            "id": batch_id,
            "kind": kind,
            "total": len(ids),
            "done": 0,
            "rows": [],
            "state": "running",
            "started_at": time.time(),
            "finished_at": None,
        }
    return batch_id


def _expire_batches() -> None:
    """Drop entries older than the TTL; called under the lock."""
    cutoff = time.time() - _BATCH_TTL
    for key in [k for k, v in _batches.items() if (v.get("started_at") or 0) < cutoff]:
        _batches.pop(key, None)


def _batch_step(batch_id: str, row: dict[str, Any]) -> None:
    """Record one account's outcome. Called from the batch thread."""
    with _batch_lock:
        entry = _batches.get(batch_id)
        if entry is None:
            return
        entry["rows"].append(row)
        entry["done"] = len(entry["rows"])


def _batch_finish(batch_id: str, result: dict[str, Any]) -> None:
    with _batch_lock:
        entry = _batches.get(batch_id)
        if entry is None:
            return
        entry["state"] = "done" if result.get("ok", True) else "failed"
        entry["finished_at"] = time.time()
        if isinstance(result.get("error"), str):
            entry["error"] = result["error"]


def _batch_view(batch_id: str) -> dict[str, Any]:
    with _batch_lock:
        entry = _batches.get(batch_id)
        if entry is None:
            return {"ok": False, "error": "unknown batch id"}
        # Copy under the lock so a concurrent step cannot reorder the list mid-read.
        return {"ok": True, **entry, "rows": list(entry["rows"])}


@router.get("/status")
async def status(refresh: bool = False, region: str = "", detail: str = "full") -> dict[str, Any]:
    """Bridge health + account pool + credit ledger, cached for a few seconds.

    `?region=cn|global` narrows the account view to one region, mirroring upstream
    (`withWorkBuddyRegion`). An unknown value is a 400, not a silent fallback: a
    wrong-region answer looks exactly like a right one until credits are wrong.
    Omitting it keeps the previous both-regions behaviour.

    `?detail=fast` answers from local state only (no billing round-trip) so a first
    paint never waits on four account reads. It is not cached and does not replace
    the cache: a fast payload holds whatever balance the cache last saw, and
    storing that as the authoritative entry would freeze a stale figure for the
    full TTL.
    """
    try:
        scope = region_of(region)
    except UnknownRegion as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if str(detail or "").lower() == "fast":
        payload = await asyncio.to_thread(_collect_status, scope, "fast")
        return {**payload, "cached": False}

    now = time.monotonic()
    # Cache per region: one shared slot would serve a CN payload to a global
    # request for the whole TTL, which is the bug this whole change is about.
    key = scope or "all"
    entry = _status_cache.get(key)
    if not refresh and entry and now - float(entry.get("at") or 0) < _STATUS_TTL:
        return {**entry["payload"], "cached": True}
    # A full read walks the ledger once per account, so it is bounded by the
    # upstream's own timeouts — on a bad day that is minutes, not seconds, and the
    # host's HTTP layer gives up first. That is exactly how the status pill
    # disappeared before: the route never answered, so the caller saw a timeout
    # instead of a status. Answer with the last good payload plus an explicit
    # `stale` marker instead of blocking past the budget.
    try:
        payload = await asyncio.wait_for(
            asyncio.to_thread(_collect_status, scope), timeout=_STATUS_BUDGET)
    except asyncio.TimeoutError:
        logger.warning("status read exceeded %ss; serving the last snapshot", _STATUS_BUDGET)
        fallback = dict(entry["payload"]) if entry else {
            "ok": True, "bridge": {"running": False, "base_url": "", "models": 0, "probed": False},
            "shim": {"running": False, "base_url": "", "models": 0, "probed": False},
            "accounts": [], "settings": {}, "checkin": {}, "web": {},
        }
        fallback.update({"region": scope or "all", "cached": bool(entry),
                         "stale": True, "timeout": _STATUS_BUDGET})
        return fallback
    _status_cache[key] = {"at": now, "payload": payload}
    return {**payload, "cached": False}


@router.post("/checkin")
async def checkin(body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Daily check-in, domestic only.

    Only the domestic WorkBuddy has a check-in: the international build has no such
    endpoint, so asking it is not a failure to report but a thing that does not
    exist there. Answering `unsupported` keeps the international tab from showing a
    button whose only outcome is an error, and keeps the two regions from looking
    alike when they are not.
    """
    region = str((body or {}).get("region") or "cn").strip().lower()
    if region in ("global", "intl", "international", "overseas"):
        return {
            "ok": False,
            "unsupported": "no-checkin-in-global",
            "message": "国际版没有每日签到；签到仅国内版提供。",
        }
    result = await asyncio.to_thread(upstream.checkin)
    invalidate_status()  # the ledger just changed
    return result


@router.post("/accounts/refresh")
async def accounts_refresh(body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Re-scan the local credential sources and merge newly signed-in accounts.

    Without this, an account signed in through the official CLI or another tool
    only appeared after Hermes restarted: the store was read once and never
    re-scanned. `credentials.seed(force=True)` is the existing, tested entry point
    for that scan — this route only exposes it, and reports what changed rather
    than a bare ok.

    `?region` / `body.region` narrows the reported account list afterwards; the
    scan itself is region-agnostic because a credential file already says which
    side it belongs to.
    """
    options = body or {}
    try:
        scope = region_of(options.get("region") or "")
    except UnknownRegion as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    def run() -> dict[str, Any]:
        import credentials  # noqa: PLC0415

        before = len(credentials.load())
        result = credentials.seed(force=True)
        after = len(credentials.load())
        # README: 「重新检测账号」即可找回被「删除」（隐藏）的账号。这个路由只由
        # 用户点击触发（会话钩子/自动签到都不调它），因此在这里清除隐藏记录正是
        # 那条找回路径；凭据本身不动、桌面 App 登录不受影响。
        restored: list[str] = []
        try:
            import pool as _pool_module

            for region_key in _pool_module.REGIONS:
                for hidden_id in list(_pool_module.hidden_ids(region_key)):
                    _pool_module.unhide(hidden_id, region_key)
                    restored.append(hidden_id)
        except Exception:  # noqa: BLE001 - 清隐藏是附加动作，不该让一次重检测失败
            pass
        return {
            "ok": bool(result.get("ok", True)),
            "before": before,
            "after": after,
            "added": max(0, after - before),
            "restored": restored,
            "detail": result,
            "region": scope or "all",
        }

    payload = await asyncio.to_thread(run)
    # The account set just changed, so every cached status document is stale.
    invalidate_status()
    return payload


@router.get("/credits")
async def credits(refresh: bool = False) -> dict[str, Any]:
    """Live per-account balances (the number WorkBuddy itself shows)."""
    return await asyncio.to_thread(upstream.credit_balances, refresh=refresh)


#: 直连登录的在途任务。桥接不再参与，但卡片仍然需要一个 job id 来轮询，
#: 所以这里维护一份内存里的任务表（进程内，重启即失效——登录本来就是一次性动作）。
_DIRECT_JOBS: dict[str, dict[str, Any]] = {}


def _finish_direct_login(job_id: str) -> None:
    """后台等待授权 → 落盘。失败也只记状态，不抛。"""
    import login

    job = _DIRECT_JOBS.get(job_id)
    if not job:
        return
    try:
        finished = login.wait(job["state"], job["backend"], timeout=300.0)
        if not finished.get("ok"):
            job.update(status="failed", error=finished.get("error"))
            return
        saved = login.save(job["backend"], finished["auth"], finished["account"])
        if not saved.get("ok"):
            job.update(status="failed", error=saved.get("error"))
            return
        job.update(status="succeeded", account_id=saved.get("id"),
                   nickname=saved.get("nickname"), backend=saved.get("backend"))
    except Exception as exc:  # noqa: BLE001 - 任务失败不该带走路由
        job.update(status="failed", error=f"{type(exc).__name__}: {exc}")


@router.post("/accounts/login")
async def login_start(body: dict[str, Any]) -> dict[str, Any]:
    """Start a login; the reply carries the URL the user must open.

    One call, one reply. There used to be a "direct first, bridge fallback" pair of
    calls, but the fallback re-ran the same `login.begin` that had just failed — a
    second device-flow request for the same user, with the first one's result thrown
    away. The bridge is gone, so there is nothing to fall back to.
    """
    import login  # noqa: PLC0415 - imported here so a missing module fails loudly
    backend = str(body.get("backend") or "domestic")
    if backend not in ("domestic", "global"):
        return {"ok": False, "error": "backend 只能是 domestic 或 global"}
    result = await asyncio.to_thread(login.begin, backend)
    if result.get("ok") and result.get("auth_url") and result.get("state"):
        import threading
        import uuid as _uuid

        job_id = _uuid.uuid4().hex
        _DIRECT_JOBS[job_id] = {
            "id": job_id,
            "status": "pending",
            "backend": backend,
            "state": result["state"],
            "auth_url": result["auth_url"],
            "direct": True,
        }
        threading.Thread(target=_finish_direct_login, args=(job_id,), daemon=True).start()
        return {"ok": True, "id": job_id, "status": "pending",
                "auth_url": result["auth_url"], "direct": True}
    # Flatten: the card wants the job itself (`id`, `auth_url`), not a wrapper.
    return {**(result.get("body") or {}), "ok": bool(result.get("ok"))}


@router.get("/accounts/login/{job_id}")
async def login_status(job_id: str) -> dict[str, Any]:
    direct = _DIRECT_JOBS.get(job_id)
    if direct is not None:
        return {"ok": True, **{k: v for k, v in direct.items() if k != "state"}}
    return {"ok": False, "error": "unknown login job", "id": job_id}


@router.post("/accounts/delete")
async def delete_account(body: dict[str, Any]) -> dict[str, Any]:
    account_id = str(body.get("id") or "").strip()
    if not account_id:
        return {"ok": False, "error": "缺少账号 id"}
    import credentials  # noqa: PLC0415 - lazy, like the other optional modules
    result = await asyncio.to_thread(credentials.delete_account, account_id)
    result = {**(result.get("body") or {}), "ok": bool(result.get("ok")), "status": result.get("status")}
    invalidate_status()
    invalidate_status()  # the pool changed; balances must reload
    return result


@router.post("/accounts/activate")
async def activate(body: dict[str, Any]) -> dict[str, Any]:
    account_id = str(body.get("id") or "").strip()
    if not account_id:
        return {"ok": False, "error": "缺少账号 id"}
    result = await asyncio.to_thread(upstream.activate_account, account_id)
    invalidate_status()
    return result


@router.post("/settings")
async def settings(body: dict[str, Any]) -> dict[str, Any]:
    """更新设置：桥接的开关，以及插件自己的开关（不再只有桥接那一套）。

    `auto_checkin` / `channel_continue` 属于插件自己（`plugin-settings.json`），
    `cn_gateway` 走允许名单校验。桥接那两个键继续转发给桥接，因为那是它的语义。
    """
    changed: dict[str, Any] = {}
    failures: dict[str, str] = {}

    if "auto_checkin" in body:
        import auto_checkin

        result = await asyncio.to_thread(auto_checkin.set_enabled, bool(body["auto_checkin"]))
        if result.get("ok"):
            changed["auto_checkin"] = bool(body["auto_checkin"])
        else:
            failures["auto_checkin"] = str(result.get("error"))

    if "channel_continue" in body:
        import channel_continue

        result = await asyncio.to_thread(channel_continue.set_enabled, bool(body["channel_continue"]))
        if result.get("ok"):
            changed["channel_continue"] = bool(body["channel_continue"])
        else:
            failures["channel_continue"] = str(result.get("error"))

    if "cn_gateway" in body:
        import cn_gateway

        result = await asyncio.to_thread(cn_gateway.save_override, str(body["cn_gateway"] or ""))
        if result.get("ok"):
            changed["cn_gateway"] = result.get("base")
        else:
            failures["cn_gateway"] = str(result.get("reason") or result.get("error"))

    # Shim switches. Each is a plain boolean in DEFAULT_SETTINGS; they are validated
    # here because a string "false" from a form post must not become truthy.
    shim_patch: dict[str, Any] = {}
    for key in ("keep_prompt_last", "usage_identity", "stable_conversation_id",
                "image_tool", "video_tool", "drop_all_thinking"):
        if key in body:
            shim_patch[key] = bool(body[key])
    if "session_title" in body:
        title = body["session_title"]
        if isinstance(title, dict):
            shim_patch["session_title"] = {
                "enabled": bool(title.get("enabled")),
                "model": str(title.get("model") or "wb-lite"),
            }
        else:
            failures["session_title"] = "must be an object"
    if shim_patch:
        import shim as shim_module

        # `save_settings` answers `saved`/`error`, not `ok`. Ignoring the answer meant
        # a rejected write (bad key, unwritable file) was echoed back as `changed`,
        # so the card ticked a switch that had not been stored.
        result = await asyncio.to_thread(shim_module.save_settings, shim_patch)
        if result.get("saved") is False:
            failures["shim"] = str(result.get("error") or "未能保存")
        else:
            changed.update(shim_patch)
        invalidate_status()

    if "poll_interval_ms" in body:
        # Validated against the backend's own set rather than any integer: a one-second
        # poll would hit the upstream's limiter and turn a convenience into 429s.
        import shim as shim_module

        try:
            wanted = int(body["poll_interval_ms"])
        except (TypeError, ValueError):
            failures["poll_interval_ms"] = "must be an integer"
        else:
            if wanted in shim_module.POLL_INTERVALS_MS:
                await asyncio.to_thread(
                    shim_module.save_settings, {"poll_interval_ms": wanted})
                changed["poll_interval_ms"] = wanted
                invalidate_status()
            else:
                failures["poll_interval_ms"] = (
                    f"must be one of {list(shim_module.POLL_INTERVALS_MS)}")

    bridge_changes = {
        key: bool(body[key])
        for key in local_store.LOCAL_SETTING_KEYS
        if key in body
    }
    if bridge_changes:
        # These two live in the desktop client's own manager state, not in the shim's
        # settings: `shim.save_settings` silently skips keys it does not know, so the
        # write "succeeded" while the value never landed. `local_store` owns a real
        # writer for them now.
        result = await asyncio.to_thread(local_store.save_local_settings, bridge_changes)
        if result.get("ok"):
            changed.update(result.get("changed") or bridge_changes)
        else:
            failures["pool_settings"] = str(result.get("error") or "未能保存")

    if not changed and not failures:
        return {"ok": False, "error": "没有可更新的设置"}
    invalidate_status()
    return {"ok": not failures, "changed": changed, "failures": failures}


@router.get("/models")
async def models(query: str = "", refresh: bool = False) -> dict[str, Any]:
    # `upstream.roster()` answers a DOCUMENT (`{ok, models, count, …}`), not a list.
    # Handing the document to `merge_with_bridge` iterated its keys and called
    # `.get` on the strings `ok` / `models` / … — every call to this route was a
    # 500 AttributeError, so the model picker's list could never load.
    roster = await asyncio.to_thread(upstream.roster)
    rows = roster.get("models") if isinstance(roster, dict) else None
    if not rows:
        reason = (roster or {}).get("error") if isinstance(roster, dict) else None
        return {"ok": False, "error": reason or "上游名录当前不可达，读不到模型目录", "models": []}
    merged = catalog.merge_with_bridge(rows, refresh=refresh)
    text = query.strip().lower()
    if text:
        merged = [
            row for row in merged
            if text in row["id"].lower() or text in str(row.get("name", "")).lower()
        ]
    resolved = catalog.resolve(merged, overrides.load(_overrides_path()))
    return {"ok": True, "models": resolved}


@router.post("/models/vision")
async def set_vision(body: dict[str, Any]) -> dict[str, Any]:
    model_id = str(body.get("model") or "").strip()
    if not model_id:
        return {"ok": False, "error": "缺少模型 id"}
    enabled = bool(body.get("vision"))
    known = catalog.load()
    if model_id not in known:
        return {"ok": False, "error": f"未知模型：{model_id}"}
    try:
        overrides.set_option(_overrides_path(), model_id, "supports_vision", enabled)
    except (OSError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "model": model_id, "vision": enabled}


@router.get("/roster")
async def roster(refresh: bool = False) -> dict[str, Any]:
    """The app-channel model roster: 58 models, multipliers, promo badges, tiers.

    The bridge only publishes the CLI channel's subset, which carries no
    `credits` and no promotions — this is the document the desktop app reads.
    """
    return await asyncio.to_thread(upstream.roster, refresh)


@router.post("/probe")
async def probe(body: dict[str, Any]) -> dict[str, Any]:
    """Availability test: one real request at the requested size.

    Costs credits, so it only ever runs when asked. The reset time comes from
    the upstream's own body; when it states none, `retry_at` is null and the
    card must say so rather than invent a countdown.
    """
    model = str(body.get("model") or "").strip()
    account_id = str(body.get("account_id") or "").strip()
    credential = None
    if account_id:
        # 指定账号探测：用那个账号自己的凭据，不是当前激活的那个。
        try:
            import credentials as credentials_mod

            entry = next((item for item in credentials_mod.load()
                          if str(item.get("id")) == account_id), None)
            credential = upstream.credential_from_entry(entry) if entry else None
        except Exception:  # noqa: BLE001
            credential = None
        if credential is None:
            return {"ok": False, "error": f"找不到账号 {account_id}"}
    if not model:
        return {"ok": False, "error": "缺少 model"}
    # A model that has left the catalog cannot be probed: the upstream answers 404 and
    # the row would read "unavailable", blaming the ACCOUNT for a name that no longer
    # exists. Refuse explicitly instead, so the card can say the target is stale and
    # the user re-picks one — this is the `target-model-stale` state the README names,
    # and reporting it without refusing left the probe to spend credits on a 404.
    try:
        import catalog

        # `chat_models()` is the same roster the selector is built from, so "not in the
        # catalog" here means exactly what the user sees.
        known = {str(item) for item in catalog.chat_models()}
        if known and model not in known:
            return {
                "ok": False,
                "refused": "target-model-stale",
                "error": f"模型 {model} 已不在目录中，请重新选择目标模型",
            }
    except Exception:  # noqa: BLE001 - an unreadable catalog must not block a probe
        pass
    tokens = body.get("input_tokens")
    try:
        size = int(tokens) if tokens is not None else upstream.DEFAULT_PROBE_INPUT_TOKENS
    except (TypeError, ValueError):
        size = upstream.DEFAULT_PROBE_INPUT_TOKENS
    return await asyncio.to_thread(lambda: upstream.probe(model, size, credential=credential))


@router.get("/benefits")
async def benefits(refresh: bool = False) -> dict[str, Any]:
    return await asyncio.to_thread(upstream.benefits, refresh)


@router.post("/speed")
async def speed(body: dict[str, Any]) -> dict[str, Any]:
    """Measure one model's real output speed.

    Separate from `/probe` on purpose: a probe answers "does this model work",
    this answers "how fast is it right now". Both cost credits, so neither runs
    unless asked.
    """
    model = str(body.get("model") or "").strip()
    if not model:
        return {"ok": False, "error": "缺少 model"}
    sample = body.get("sample")
    return await asyncio.to_thread(
        lambda: upstream.measure_tps(model, sample=str(sample) if sample else None)
    )


@router.post("/benefits/claim")
async def claim_benefit(body: dict[str, Any]) -> dict[str, Any]:
    kind = str(body.get("kind") or "").strip()
    result = await asyncio.to_thread(upstream.claim_benefit, kind)
    invalidate_status()
    return result


@router.get("/busy")
async def busy(ids: str = "", region: str = "cn") -> dict[str, Any]:
    """Per-model load. Answers for every enabled model when `ids` is omitted.

    The upstream takes at most 50 ids per call, so a caller that wants the whole
    catalog would otherwise have to know the roster before it can ask about it —
    which is the wrong order. Defaulting here also keeps the card from having to
    build the list on every render.
    """
    model_ids = [part.strip() for part in ids.split(",") if part.strip()]
    if not model_ids:
        try:
            import model_settings

            model_ids = [str(mid) for mid in model_settings.load(region).keys()][:50]
        except Exception:  # noqa: BLE001 - an unreadable store must not 500 the card
            model_ids = []
    if not model_ids:
        return {"ok": False, "error": "缺少 ids"}
    return await asyncio.to_thread(upstream.busy, model_ids)


@router.post("/service")
async def service_action(body: dict[str, Any]) -> dict[str, Any]:
    """Restart or inspect the local model service (the shim).

    There is no proxy to start: the shim calls the upstream directly. So `restart` means "stop the
    listener and bring it back", which is exactly what a gateway restart does, and `status` reports
    the shim's own view.
    """
    import shim as shim_module

    action = str(body.get("action") or "status").strip().lower()
    if action == "status":
        result = await asyncio.to_thread(shim_module.status)
    elif action in {"start", "restart"}:
        # `restart` and `start` are the same operation here: the service is either listening or it
        # is not, and asking to start a running one should still end with it running.
        await asyncio.to_thread(shim_module.stop)
        result = await asyncio.to_thread(shim_module.start)
    elif action == "stop":
        result = await asyncio.to_thread(shim_module.stop)
    else:
        return {"ok": False, "error": f"未知动作：{action}"}
    invalidate_status()
    return {"ok": bool(result.get("ok", True)), "action": action, "result": result}


@router.post("/bridge")
async def bridge_alias(body: dict[str, Any]) -> dict[str, Any]:
    """Compatibility alias for a deployed desktop half that still posts to the old path.

    It forwards to the service handler rather than the old 8790 proxy: an older panel must not be able
    to start a process that would spend the same credits as the host.
    """
    return await service_action(body)




@router.post("/desktop-report")
async def desktop_report(body: dict[str, Any]) -> dict[str, Any]:
    """Accept a self-report from the desktop half (registered? failed why?)."""
    import json

    entry = {"at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    for key in ("status", "version", "error", "stack", "contributions", "origin"):
        if key in body:
            entry[key] = body[key]
    path = _report_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": True, "path": str(path)}


@router.get("/desktop-report")
async def desktop_report_log() -> dict[str, Any]:
    """Read back the last self-reports."""
    path = _report_path()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-20:]
    except OSError:
        lines = []
    return {"ok": True, "path": str(path), "entries": lines}


@router.post("/transfer/export")
async def transfer_export(response: Response,
                          body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Export the vault as text. The reply carries live tokens — the card warns.

    `no-store` is not decoration: this body contains real access and refresh
    tokens, and a browser or an intermediary that caches a POST response would
    leave them on disk. Nothing else in this router needs it, so it is set here
    rather than globally.
    """
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    import transfer

    options = body or {}
    wanted = options.get("accountIds") or options.get("account_ids")
    selected: list[str] | None = None
    if isinstance(wanted, list):
        selected = [str(item).strip() for item in wanted if str(item or "").strip()]
        if not selected:
            # An explicit empty list means "none of them", which is not the same as "all".
            raise HTTPException(status_code=400, detail="accountIds 不能是空列表")
    try:
        payload = await asyncio.to_thread(transfer.export_text, selected)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": True, "json": payload, "scoped": selected is not None}


@router.post("/transfer/preview")
async def transfer_preview(body: dict[str, Any]) -> dict[str, Any]:
    """Parse + redact only. Never writes, never returns a token."""
    import transfer

    text = str(body.get("text") or "")
    try:
        preview = await asyncio.to_thread(transfer.preview_transfer_file, text)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, **preview}


@router.post("/transfer/import")
async def transfer_import(body: dict[str, Any]) -> dict[str, Any]:
    import transfer

    text = str(body.get("text") or "")
    # Refuse before parsing. An oversized export is refused with the number, because "too
    # large" without a figure leaves the user guessing whether to retry the same file.
    if len(text) > TRANSFER_BODY_LIMIT:
        raise HTTPException(
            status_code=413,
            detail=f"导入内容 {len(text)} 字符，超过上限 {TRANSFER_BODY_LIMIT}")
    indexes = body.get("indexes")
    region = str(body.get("region") or "cn")
    selected: list[int] | None = None
    if isinstance(indexes, list):
        # Coerce explicitly. `[int(item) for item in indexes]` raised ValueError on a
        # string element and TypeError on an object, so a malformed request answered
        # 500 instead of naming the bad field.
        selected = []
        for position, item in enumerate(indexes):
            try:
                selected.append(int(item))
            except (TypeError, ValueError) as exc:
                raise HTTPException(
                    status_code=400,
                    detail=f"indexes[{position}] 不是整数：{item!r}") from exc
    result = await asyncio.to_thread(transfer.import_text, text, selected, region=region)
    invalidate_status()
    return result


@router.get("/activity")
async def activity(days: float = 1.0) -> dict[str, Any]:
    """What this channel has been doing lately — the card's live/at-a-glance strip.

    Hermes' counterpart of the upstream's `CodebuddyLive`. That pill exists there
    because the DSH plugin can start a *child* CLI agent (`codebuddy_ask`) and has
    to show the user what it is doing. Hermes has no such surface — it is already
    the agent — but the underlying question ("is this channel healthy, what is it
    carrying, how fast") is real and `shim.stats()` already answers it from the
    event log the shim writes anyway. No new collection, no new file.

    Deliberately returns the shim's own verdict string rather than inventing a
    second opinion: two verdicts on one screen disagree sooner or later.
    """
    try:
        import shim as shim_module  # noqa: PLC0415 - lazy, like the other optional modules

        payload = await asyncio.to_thread(shim_module.stats, max(float(days), 0.05))
        if not isinstance(payload, dict):
            return {"ok": False, "error": "stats shape"}
        return payload
    except Exception as exc:  # noqa: BLE001 - a readout must never 500 the card
        logger.warning("activity stats unavailable: %s", exc)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@router.get("/usage")
async def usage(days: float = 7.0, limit: int = 60) -> dict[str, Any]:
    """Request history for the card's chart: sizes, latency and tokens per request.

    Source is `shim-events.jsonl`, which the shim writes anyway — no new collection.
    """
    import json as _json
    import os
    import time as _time
    from pathlib import Path as _Path

    root = os.environ.get("WORKBUDDY_STATE_DIR")
    base = _Path(root) if root else _Path.home() / ".workbuddy2api"
    path = base / "shim-events.jsonl"
    cutoff = _time.time() - max(days, 0.1) * 86400
    points: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                record = _json.loads(line)
            except ValueError:
                continue
            at = record.get("at")
            if not isinstance(at, (int, float)) or at < cutoff:
                continue
            if record.get("status") != 200:
                continue
            points.append({
                "at": int(at),
                "ms": record.get("ms"),
                "tokens": record.get("tokens"),
                "tps": record.get("tps"),
                "ttft": record.get("ttft_ms"),
                "bytes": (record.get("body") or {}).get("bytes"),
            })
    except OSError:
        points = []
    trimmed = points[-max(1, int(limit)):]
    tokens = [p["tokens"] for p in trimmed if isinstance(p.get("tokens"), int)]
    latencies = [p["ms"] for p in trimmed if isinstance(p.get("ms"), int)]
    return {
        "ok": True,
        "points": trimmed,
        "count": len(points),
        "avg_tps": round(sum(p["tps"] for p in trimmed if isinstance(p.get("tps"), (int, float)))
                         / max(1, len([p for p in trimmed if isinstance(p.get("tps"), (int, float))])), 1),
        "avg_ms": int(sum(latencies) / len(latencies)) if latencies else None,
        "total_tokens": sum(tokens) if tokens else 0,
    }


@router.get("/searched-paths")
async def searched_paths(region: str = "cn") -> dict[str, Any]:
    """Where a credential could live, and why each candidate is not usable.

    A signed-out card that only says "not signed in" leaves the user with nothing to
    act on; the paths and their reasons are the actionable part.
    """
    import searched_paths as searched

    return await asyncio.to_thread(searched.probe_paths, region)


@router.get("/regions")
async def regions() -> dict[str, Any]:
    """The two providers as the card draws them: dot, name, account count, switch."""
    import provider_install

    counts = await asyncio.to_thread(upstream.regions_with_accounts)
    switches = provider_install.region_settings()
    return {
        "ok": True,
        "regions": [
            {
                "id": "cn",
                "label": "国内版",
                "accounts": counts.get("cn", 0),
                "enabled": True,  # the CN side is never switchable off
                "locked": True,
            },
            {
                "id": "global",
                "label": "国际版",
                "accounts": counts.get("global", 0),
                "enabled": bool(switches.get("global", counts.get("global", 0) > 0)),
                "locked": False,
            },
        ],
    }


@router.post("/regions/enabled")
async def region_enabled(body: dict[str, Any]) -> dict[str, Any]:
    import provider_install

    region = str(body.get("id") or "cn")
    enabled = bool(body.get("enabled"))
    result = await asyncio.to_thread(provider_install.set_region_enabled, region, enabled)
    invalidate_status()
    return result


@router.get("/plugin-settings")
async def plugin_settings() -> dict[str, Any]:
    """Our own switches (plugin-settings.json), separate from the bridge's."""
    import auto_checkin
    import channel_continue
    import shim as shim_module

    shim_config = shim_module.settings()
    return {
        "ok": True,
        "auto_checkin": auto_checkin.enabled(),
        "channel_continue": channel_continue.enabled(),
        # The shim's own switches. They have existed in DEFAULT_SETTINGS all along and
        # nothing exposed them: a user who wanted the real prompt hoisted, or the CLI
        # identity headers masked, had to edit shim-settings.json by hand.
        "keep_prompt_last": bool(shim_config.get("keep_prompt_last")),
        "usage_identity": bool(shim_config.get("usage_identity")),
        "session_title": shim_config.get("session_title") or {},
        # The two spending tools are opt-in and the registration path reads the same keys,
        # so the switch and the actual registration cannot disagree.
        "image_tool": bool(shim_config.get("image_tool")),
        "video_tool": bool(shim_config.get("video_tool")),
        # Strip historical reasoning before sending. On by default: an unsigned thinking
        # block cannot be replayed, so its only effect is the prose that makes the upstream
        # refuse the turn with 11128. Off is for diagnosis.
        "drop_all_thinking": bool(shim_config.get("drop_all_thinking", True)),
        # Whether the desktop side panel should be registered at all. The card reads this
        # before building its `registerMany` list, so turning it off withdraws the pane
        # instead of leaving an empty one.
    }


@router.get("/device")
async def device() -> dict[str, Any]:
    """Device identity: which tier is in use, salt/token freshness, next action.

    The card has always asked for this route (``ctx.rest('/device')``) and the
    backend never had it, so the SDK tab could only ever render "no data" — the
    failure looked like a missing device rather than a missing route. Never
    returns token bytes: ``device.status()`` strips them, and so does this.

    Imported lazily like the other optional modules, so a damaged ``device.py``
    degrades to an error payload instead of taking the whole router down.
    """
    try:
        import device as device_module  # noqa: PLC0415 - deliberately lazy

        payload = await asyncio.to_thread(device_module.status)
        return payload if isinstance(payload, dict) else {"ok": False, "error": "device status shape"}
    except Exception as exc:  # noqa: BLE001 - a readout must never 500 the card
        logger.warning("device status unavailable: %s", exc)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@router.post("/device/token")
async def device_token(body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Refresh (or clear) the device token.

    ``force`` re-mints it even when the cached one has not expired; ``clear``
    drops it so the next request derives a new identity. This is the write half
    the dialog needs — the tab was read-only, so a stale token could only be
    fixed from the CLI.
    """
    options = body or {}
    try:
        import device as device_module  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    try:
        if options.get("clear"):
            path = Path(device_module.token_file())
            if path.is_file():
                path.unlink()
            return {"ok": True, "cleared": True, "token": {"state": "absent"}}
        token = await asyncio.to_thread(device_module.read_device_token, force=bool(options.get("force")))
        return {"ok": True, "token": {k: v for k, v in token.items() if k != "token"}}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@router.get("/media/models")
async def media_models(refresh: bool = False) -> dict[str, Any]:
    """The generation catalog, split into images and videos.

    `upstream.media_models()` already answers this; the route was the only thing
    missing, which is why the card had no media panel while the CLI verbs
    (`hermes workbuddy image|video`) worked. Grouped exactly as upstream groups
    it, so a picker can drive either tool without re-deriving the split.
    """
    try:
        payload = await asyncio.to_thread(upstream.media_models, refresh)
        if not isinstance(payload, dict):
            return {"ok": False, "error": "media models shape"}
        return payload
    except Exception as exc:  # noqa: BLE001 - a readout must never 500 the card
        logger.warning("media models unavailable: %s", exc)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _safe_out_dir(value: Any) -> str | None:
    """Accept an `out_dir` only inside the plugin's own media directory.

    These two routes write a file to a caller-supplied path, and the dashboard
    router carries no authentication (it is loopback-only, but any local process
    can reach it). Passing the raw string through meant a request could drop a
    multi-megabyte file anywhere the host user can write. Resolution is done here,
    after `resolve()`, so `..` cannot escape either.

    An absolute path outside the media dir is refused rather than silently
    rewritten: a caller that asked for a directory it cannot have should hear so.
    """
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        import temp_files

        root = temp_files.media_dir().resolve()
    except Exception:  # noqa: BLE001 - no media dir means no place to write
        return None
    try:
        candidate = Path(raw).expanduser()
        # A relative value means "a subdirectory of the media dir", which is what the
        # card means by it. Resolving it against the process CWD instead made a plain
        # "sub" land outside the media dir and get refused for no visible reason.
        target = (candidate if candidate.is_absolute() else root / candidate).resolve()
    except (OSError, ValueError):
        return None
    if target != root and root not in target.parents:
        raise HTTPException(status_code=400,
                            detail=f"out_dir 必须在媒体目录内：{root}")
    return str(target)


@router.post("/media/image")
async def media_image(body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Generate one image. Spends real credits, so it only runs on an explicit call."""
    options = body or {}
    prompt = str(options.get("prompt") or "").strip()
    if not prompt:
        return {"ok": False, "error": "缺少 prompt"}
    try:
        result = await asyncio.to_thread(
            upstream.image_generate,
            prompt,
            model=options.get("model") or None,
            size=str(options.get("size") or upstream.DEFAULT_IMAGE_SIZE),
            n=int(options.get("n") or 1),
            out_dir=_safe_out_dir(options.get("out_dir")),
        )
        return result if isinstance(result, dict) else {"ok": True, "result": result}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@router.post("/media/video")
async def media_video(body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Submit one video job and poll it. Costs credits and runs tens of seconds."""
    options = body or {}
    prompt = str(options.get("prompt") or "").strip()
    if not prompt:
        return {"ok": False, "error": "缺少 prompt"}
    try:
        result = await asyncio.to_thread(
            upstream.video_generate,
            prompt,
            model=options.get("model") or None,
            seconds=int(options.get("seconds") or upstream.DEFAULT_VIDEO_SECONDS),
            # Named `image_url` on the function: image-to-video takes a URL, not a path.
            image_url=options.get("image_url") or options.get("image") or None,
            out_dir=_safe_out_dir(options.get("out_dir")),
        )
        return result if isinstance(result, dict) else {"ok": True, "result": result}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@router.post("/tps")
async def tps(body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Measure one model's real output speed, on demand.

    Upstream's `WORKBUDDY_TPS_PATH`. Different from the `bps` in `/usage`, which is
    history: a model whose past requests were short looks fast there, while this
    answers "how fast is it right now". Costs a small request, so it only runs when
    asked — the card must not call it on mount.
    """
    options = body or {}
    model_ids = [str(item) for item in (options.get("modelIds") or options.get("model_ids") or [])
                 if str(item).strip()]
    if not model_ids:
        raise HTTPException(status_code=400, detail="modelIds must contain at least one model")
    if len(model_ids) > 1:
        # Same rule as upstream: one measurement per request, so a slow model
        # cannot hide behind a fast one's timing.
        raise HTTPException(status_code=400, detail="a tps measurement accepts exactly one model")
    model_id = model_ids[0]
    try:
        result = await asyncio.to_thread(upstream.measure_tps, model_id)
    except Exception as exc:  # noqa: BLE001 - a speed test must never 500
        return {"ok": False, "model": model_id, "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": bool(result.get("ok")), "results": [result]}


@router.get("/device-sdk")
async def device_sdk() -> dict[str, Any]:
    """这一页要回答的问题：本机能不能取到真实设备参数，取到的是什么。

    与 `/device` 的分工：`/device` 描述"这次请求带了哪些设备头"，本路由描述"那枚
    token 从哪来、还能撑多久"。两者共用 `device.read_device_token()`，所以页面上
    显示的就是真正会发出去的值——另开一条读取路径迟早与实发值不一致。

    形状对齐上游 `GET /device-sdk`。**永不返回 token 字节**：只给 `masked`。
    """
    try:
        import device as device_module  # noqa: PLC0415 - 懒加载

        payload = await asyncio.to_thread(device_module.sdk_report)
        return payload if isinstance(payload, dict) else {"ok": False, "error": "device sdk shape"}
    except Exception as exc:  # noqa: BLE001 - 读数失败不该 500 掉整个卡片
        logger.warning("device sdk report unavailable: %s", exc)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@router.post("/device-sdk")
async def device_sdk_write(body: dict[str, Any] | None = None) -> dict[str, Any]:
    """改 SDK 总开关、SDK 目录，或取一次完整 token。

    三个动作写的是**三份不同的东西**，所以按 `action` 分派而不是靠"哪个键存在"猜：

    * `enabled` → 桥接设置里的设备开关（关掉后不发任何设备头，这是显式选择）
    * `dir` → `device.token_file`；空串表示回到自动发现
    * `reveal` → **只读**，返回完整值，不落盘、不缓存

    写入后一律重读快照：状态行是从读取结果算的，只改本地 state 会让"已关"与
    下面那行"正常"同时存在。
    """
    options = body or {}
    action = str(options.get("action") or "").strip().lower()

    if action == "reveal":
        # 完整值只在这一次响应里出现：不写日志、不进缓存、不回显到错误文案。
        try:
            import device as device_module  # noqa: PLC0415

            readout = await asyncio.to_thread(device_module.read_device_token, force=bool(options.get("force")))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        value = str(readout.get("token") or "")
        if not value:
            return {"ok": False, "error": str(readout.get("reason") or "没有可用的 token")}
        return {"ok": True, "value": value}

    if action == "enabled":
        import shim as shim_module  # noqa: PLC0415

        wanted = bool(options.get("enabled"))
        result = await asyncio.to_thread(
            shim_module.save_settings, {"device": {"enabled": wanted}})
        if result.get("saved") is False:
            return {"ok": False, "error": result.get("error") or "未能保存"}
        invalidate_status()
        return {"ok": True, "enabled": wanted}

    if action == "dir":
        import shim as shim_module  # noqa: PLC0415

        directory = str(options.get("dir") or "").strip()
        # 空串是合法输入：它表示"回到自动发现"，不是"清空了一个必填项"。
        result = await asyncio.to_thread(
            shim_module.save_settings, {"device": {"token_file": directory}})
        if result.get("saved") is False:
            return {"ok": False, "error": result.get("error") or "未能保存"}
        invalidate_status()
        return {"ok": True, "dir": directory}

    if action == "fallback":
        import shim as shim_module  # noqa: PLC0415

        wanted = bool(options.get("fallback"))
        result = await asyncio.to_thread(
            shim_module.save_settings, {"device": {"fallback_to_virtual": wanted}})
        if result.get("saved") is False:
            return {"ok": False, "error": result.get("error") or "未能保存"}
        invalidate_status()
        return {"ok": True, "fallback": wanted}

    return {"ok": False, "error": f"未知的 action：{action or '(空)'}"}


@router.get("/device-profile")
async def device_profile() -> dict[str, Any]:
    """The stored device profile: which tier, and each account's overrides.

    Upstream's `WORKBUDDY_DEVICE_PROFILE_PATH`. GET and POST describe the same
    document, so one route carries both.
    """
    try:
        import device as device_module  # noqa: PLC0415 - lazy, like the other optional modules

        return await asyncio.to_thread(device_module.profile_document)
    except Exception as exc:  # noqa: BLE001 - a readout must never 500 the card
        logger.warning("device profile unavailable: %s", exc)
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


@router.post("/device-profile")
async def device_profile_write(body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Change the tier, or override one account's ids.

    Two `kind`s because they answer different questions, and **both take effect
    immediately** — upstream made the same call: a device identity that needs a
    Save button turns "what did I actually send?" into a guess, which defeats the
    purpose of the control.
    """
    options = body or {}
    kind = str(options.get("kind") or "").strip()
    try:
        import device as device_module  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    try:
        if kind == "mode":
            result = await asyncio.to_thread(device_module.set_mode,
                                             str(options.get("mode") or ""))
            invalidate_status()
            return result
        if kind == "randomize":
            # Mint fresh ids for one account. A device fingerprint the platform has started
            # refusing cannot be argued with, and the derived value is deterministic, so a
            # new one is the only thing that changes the answer.
            account_id = str(options.get("accountId") or options.get("account_id") or "")
            if not account_id:
                raise HTTPException(status_code=400, detail="accountId is required")
            result = await asyncio.to_thread(device_module.randomize_account, account_id)
            invalidate_status()
            return result
        if kind == "account":
            account_id = str(options.get("accountId") or options.get("account_id") or "").strip()
            if not account_id:
                raise HTTPException(status_code=400, detail="accountId is required")
            machine_id = options.get("machineId")
            session_id = options.get("sessionId")
            result = await asyncio.to_thread(
                device_module.set_account, account_id,
                machine_id=str(machine_id) if isinstance(machine_id, str) else None,
                session_id=str(session_id) if isinstance(session_id, str) else None)
            invalidate_status()
            return result
        raise HTTPException(status_code=400, detail="kind must be mode or account")
    except ValueError as exc:
        # A malformed id or mode is the caller's mistake, not a server fault.
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/diagnostics")
async def diagnostics() -> dict[str, Any]:
    """Paths and versions — what a bug report needs, no credentials."""
    import shutil

    return {
        "ok": True,
        "base_url": __import__("shim").status().get("base_url"),
        "port": __import__("shim").status().get("port"),
        "uv": shutil.which("uv") or "",
        "accounts_dir": str(local_store.accounts_dir()),
        "data_dir": str(local_store.data_dir()),
        "provider_dir": str(provider_install.provider_target()),
        "overrides": overrides.load(_overrides_path()),
        "models_in_catalog": len(catalog.load()),
        # Which sources fed the catalog and which failed. Without this an empty
        # model list is unexplainable: `catalog.load` degrades silently (rightly —
        # a bad cache must not blank the picker), so the only way to tell a broken
        # seed from a missing file was to read the source.
        "catalog_sources": catalog.load_sources(),
    }


# ------------------------------------------------------- account pool (v0.6)

# These two modules are imported lazily: the card must keep rendering even if a
# file is missing after an upgrade, and a broken optional module should degrade
# to an error payload rather than to a 500 on every route in this router.


def _pool():
    import pool  # noqa: PLC0415 - deliberately lazy

    return pool


def _model_settings():
    import model_settings  # noqa: PLC0415 - deliberately lazy

    return model_settings


def _upstream():
    import upstream  # noqa: PLC0415 - deliberately lazy

    return upstream


def _region_key(value: Any) -> str:
    """Normalise a region query/body value to one of `REGIONS`.

    Anything unrecognised falls back to CN rather than raising: this is a
    read-mostly dashboard, and a stale bookmark carrying `?region=` must not
    turn into a 500. CN is the right default because it is the region every
    existing account and setting on this machine belongs to.
    """
    text = str(value or "").strip().lower()
    return "global" if text == "global" else "cn"


@router.get("/pool")
async def pool_state(region: str = "") -> dict[str, Any]:
    """The pool summary for one region, or for everything when region is omitted.

    Scoped like `/status`: a two-region install keeps independent account sets, so
    a summary that merged them would report members from the wrong side.
    """
    try:
        scope = region_of(region)
    except UnknownRegion as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not scope:
        summary = await asyncio.to_thread(_pool().summary)
        return summary

    def scoped() -> dict[str, Any]:
        pool_module = _pool()
        view = _accounts_for_region(scope)
        rows = view.get("accounts") or []
        summary = pool_module.summary(accounts=rows) if rows else {"ok": True, "accounts": []}
        return {**summary, "region": scope}

    return await asyncio.to_thread(scoped)


@router.post("/pool/members")
async def pool_members(body: dict[str, Any]) -> dict[str, Any]:
    ids = [str(item) for item in (body.get("ids") or []) if str(item).strip()]
    result = await asyncio.to_thread(_pool().set_members, ids)
    return {"ok": True, "state": result}


@router.post("/pool/order")
async def pool_order(body: dict[str, Any]) -> dict[str, Any]:
    """Sort order, plus the manual order when one is supplied.

    `order` stays the sort mode (manual / credits / expiry); `ids` persists a manual
    order so a refresh does not shuffle the list the user just arranged.
    """
    import probe_state

    order = str(body.get("order") or "")
    result = await asyncio.to_thread(_pool().set_order, order) if order else {}
    ids = body.get("ids")
    if isinstance(ids, list):
        saved = await asyncio.to_thread(probe_state.write_order_account_ids,
                                        [str(item) for item in ids])
        if not saved.get("ok"):
            return saved
        result = {**(result or {}), "orderAccountIds": saved["orderAccountIds"]}
    return {"ok": True, "state": result}


@router.post("/pool/manual-order")
async def pool_manual_order(body: dict[str, Any]) -> dict[str, Any]:
    """Save the user's explicit priority order; `ids: []` hands ordering back.

    Separate from `/pool/order` because they are different decisions: `order` is
    the automatic policy (available/expiring/credits/newest), this is the hand-set
    sequence that overrides it while non-empty.
    """
    ids = [str(item) for item in (body.get("ids") or []) if str(item).strip()]
    result = await asyncio.to_thread(_pool().set_manual_order, ids)
    return {"ok": True, "state": result}


@router.post("/pool/enabled")
async def pool_enabled(body: dict[str, Any]) -> dict[str, Any]:
    result = await asyncio.to_thread(_pool().set_enabled, bool(body.get("enabled")))
    return {"ok": True, "state": result}


@router.post("/pool/prefs")
async def pool_prefs(body: dict[str, Any]) -> dict[str, Any]:
    """「更多设置」里那两项：测试用模型与测试请求体积。

    One route for both because the card has ONE Save button over them (upstream
    does the same): saving half a preference set is how a pool ends up probing a
    model the user did not pick with a body size they did not choose.

    `target_model: ""` is meaningful and means 「自动」 — resolve a free model from
    the region's catalog. It is therefore stored as an empty string rather than
    deleted, so 「自动」 survives a restart instead of silently reverting to the
    default model id.
    """
    import probe_state

    patch: dict[str, Any] = {}
    if "target_model" in body:
        patch["target_model"] = str(body.get("target_model") or "").strip()
    if "probe_input_tokens" in body:
        try:
            size = int(body.get("probe_input_tokens") or 0)
        except (TypeError, ValueError):
            return {"ok": False, "error": "probe_input_tokens 必须是整数"}
        if size < 0:
            return {"ok": False, "error": "probe_input_tokens 不能为负"}
        # 0 means "the module default"; anything else is a size the upstream's volume
        # limiter will actually be asked about, so it is stored as given.
        patch["probe_input_tokens"] = size or None
    if not patch:
        return {"ok": False, "error": "没有要保存的设置"}

    result = await asyncio.to_thread(probe_state.write_prefs, patch)
    if result.get("ok"):
        invalidate_status()
    return result


@router.post("/pool/checkin")
async def pool_checkin(body: dict[str, Any]) -> dict[str, Any]:
    """Batch check-in. Idempotent per account: already-signed ones are not re-sent.

    Also opens a progress entry, so the reply carries a `batch_id` the card can
    poll. The batch still returns its full result — the entry is an observer, not
    the answer, so a caller that never polls behaves exactly as before.
    """
    ids = [str(item) for item in (body.get("ids") or []) if str(item).strip()]
    batch_id = _batch_start("checkin", ids)
    invalidate_status()

    def run() -> dict[str, Any]:
        return _pool().batch_checkin(ids, on_step=lambda row: _batch_step(batch_id, row))

    try:
        result = await asyncio.to_thread(run)
    except Exception as exc:  # noqa: BLE001 - the entry must not stay "running"
        _batch_finish(batch_id, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        raise
    _batch_finish(batch_id, result)
    return {**result, "batch_id": batch_id}


@router.get("/pool/batch/{batch_id}")
async def pool_batch(batch_id: str) -> dict[str, Any]:
    """Per-account progress for a running or finished batch."""
    return _batch_view(batch_id)


@router.get("/accounts/health")
async def accounts_health() -> dict[str, Any]:
    """Refused credential or missing login? The card renders the difference.

    A rejected credential is not an empty pool: the account list stays on screen
    and only the refused accounts need a fresh login.
    """
    return await asyncio.to_thread(_pool().credential_health)


@router.post("/pool/probe")
async def pool_probe(body: dict[str, Any]) -> dict[str, Any]:
    """Batch probe — this one spends real credits, so it only runs when asked."""
    ids = [str(item) for item in (body.get("ids") or []) if str(item).strip()]
    # `model` may be omitted: `batch_probe` then picks the region's zero-multiplier
    # model. Requiring it here would force the caller to name a paid one by hand.
    model = str(body.get("model") or "").strip()
    # A caller may pin the probe size; 0 keeps the module default.
    try:
        input_tokens = int(body.get("input_tokens") or 0)
    except (TypeError, ValueError):
        input_tokens = 0
    batch_id = _batch_start("probe", ids)

    def run() -> dict[str, Any]:
        return _pool().batch_probe(ids, model,
                                   on_step=lambda row: _batch_step(batch_id, row),
                                   input_tokens=input_tokens)

    try:
        result = await asyncio.to_thread(run)
    except Exception as exc:  # noqa: BLE001 - never leave an entry "running"
        _batch_finish(batch_id, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
        raise
    _batch_finish(batch_id, result)
    return {**result, "batch_id": batch_id}


@router.get("/pool/suggest")
async def pool_suggest() -> dict[str, Any]:
    """One name to move to, not a list to think about."""
    return await asyncio.to_thread(_pool().suggest)


@router.post("/accounts/hide")
async def accounts_hide(body: dict[str, Any]) -> dict[str, Any]:
    """Hide, never delete: the desktop app's own login stays untouched.

    `region` is required in practice. `pool.hide` writes a per-region file, so calling it
    without one wrote the international card's hide into the DOMESTIC list: the account
    vanished from the wrong region's rotation, the international card reloaded unchanged,
    and the button looked dead. Defaulting to the body's region keeps a caller that omits
    it behaving as the UI that sent it.
    """
    account_id = str(body.get("account_id") or "").strip()
    if not account_id:
        return {"ok": False, "error": "缺少 account_id"}
    region = str(body.get("region") or "cn")
    result = await asyncio.to_thread(_pool().hide, account_id, region)
    invalidate_status()
    return {"ok": True, "hidden": result, "region": region}


@router.post("/accounts/unhide")
async def accounts_unhide(body: dict[str, Any]) -> dict[str, Any]:
    account_id = str(body.get("account_id") or "").strip()
    if not account_id:
        return {"ok": False, "error": "缺少 account_id"}
    region = str(body.get("region") or "cn")
    result = await asyncio.to_thread(_pool().unhide, account_id, region)
    invalidate_status()
    return {"ok": True, "hidden": result, "region": region}


# ------------------------------------------------------ model settings (v0.6)


@router.get("/models/settings")
async def models_settings(region: str = "cn") -> dict[str, Any]:
    """Per-model settings for ONE region.

    The two regions are separate upstream products, so the roster and the saved
    settings are both region-scoped. `region` defaults to CN because that is the
    only region this build's accounts cover.
    """
    region_key = _region_key(region)

    def build() -> dict[str, Any]:
        settings = _model_settings()
        roster = _upstream().roster(region=region_key)
        rows = roster.get("models") if roster.get("ok") else None
        document = settings.summary(rows, region=region_key)
        # Surface WHY the list is empty rather than an empty list: a region with no
        # credentials is the normal state for `global` on this machine, and a blank
        # panel would read as a bug.
        document["ok"] = bool(roster.get("ok"))
        document["error"] = roster.get("error")
        document["accounts"] = _upstream().regions_with_accounts().get(region_key, 0)
        return document

    return await asyncio.to_thread(build)


@router.post("/models/refresh")
async def models_refresh(body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Re-read the live roster and repair the saved catalog.

    `catalog.repair()` had exactly one caller — the CLI — so a user reading the panel could not
    refresh the catalog at all, and a model that appeared upstream stayed invisible until they
    dropped to a terminal. Repair rather than blindly overwrite: it reports what changed, so a
    silent rewrite of the saved catalog does not happen behind the user's back.

    Scoped by region: the two regions publish different ids and different prices, so
    refreshing 国际版 against the CN roster would write the wrong catalog.
    """
    import catalog

    region_key = _region_key((body or {}).get("region"))
    result = await asyncio.to_thread(catalog.repair, None, region=region_key)
    # A repair with no live rows means the roster was unreachable. Reporting 200 with "nothing
    # changed" would read as "you are up to date", which is the opposite of the truth.
    if not result or result.get("ok") is False:
        detail = (result or {}).get("error") or "上游名录当前不可达，目录未刷新"
        raise HTTPException(status_code=503, detail=detail)
    invalidate_status()
    return {"ok": True, "region": region_key, "changed": result}


@router.post("/models/settings")
async def models_settings_save(body: dict[str, Any]) -> dict[str, Any]:
    region_key = _region_key(body.get("region"))
    raw_models = body.get("models")
    patch: dict[str, Any] = raw_models if isinstance(raw_models, dict) else {}
    result = await asyncio.to_thread(_model_settings().save, patch, region_key)
    # Apply at once: a settings page whose changes need a restart is a settings
    # page nobody trusts.
    applied = await asyncio.to_thread(provider_install.sync_model_settings)
    return {"ok": True, "region": region_key, "settings": result, "applied": applied}


@router.post("/models/settings/reset")
async def models_settings_reset(body: dict[str, Any] | None = None) -> dict[str, Any]:
    """Clear per-model settings — for one region, or everything when none is given."""
    raw = (body or {}).get("region")
    region_key = _region_key(raw) if str(raw or "").strip() else ""
    result = await asyncio.to_thread(_model_settings().reset, region_key)
    applied = await asyncio.to_thread(provider_install.sync_model_settings)
    return {"ok": True, "region": region_key or "all", "settings": result, "applied": applied}


# 成长中心（连签兑换 / 今日活跃）单独一个模块：它带真写操作，和这里只读为主
# 的面板路由分开审。
# 本文件会被两种方式加载：作为插件包（dashboard/ 在 sys.path 上）和被单测用
# importlib 直接从文件路径执行（此时不在）。两种都要能 import 到邻居模块。
_DASHBOARD_DIR = Path(__file__).resolve().parent
if str(_DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(_DASHBOARD_DIR))
import growth_api  # noqa: E402

growth_api.install(router)
