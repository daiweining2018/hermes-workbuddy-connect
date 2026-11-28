"""成长中心：连签档位兑换与「今日活跃」点亮。

两个能力都是**每账号每天一次**的事实，不是可以反复重试的任务，所以这里
只提供幂等原语，调度与是否自动由上层（CLI / 面板按钮 / 将来的定时器）决定。

## 路径前缀不统一，是试出来的，别顺手「统一」掉

参考实现（issue #286 附件，真机试出）与上游实际行为：

* 签到/计费域：``/v2/billing/meter/*`` —— **必须**带 ``/v2``
* 成长域（连签、兑换）：``/activity/growth/*`` —— **不能**带 ``/v2``，带上就是 404
* 热力墙：``/v2/activity/growth/heatmap`` —— 这一条**偏偏要**带 ``/v2``

三条互相矛盾，所以每个常量各自带注释。

## 今日活跃只认控制台 ACP 会话

``/v2/chat/completions`` 正常计费但热力墙不动（实测 ``is_active: false``）。
上游只把**控制台 ACP 通道**里的一轮对话算作「真实对话」：

1. ``POST /console/as/conversations/`` → ``data.{id, session:{link,token,sessionId}}``
2. ``GET  /console/as/conversations/{id}/session``（首包没带 link/token 时）
3. ``GET  {session.link}``（``Accept: text/event-stream``）→ 响应头 ``acp-connection-id``
4. ``POST {session.link}`` JSON-RPC 2.0：``initialize``，再 ``session/prompt``
5. 尽力 ``DELETE {session.link}`` 收尾

``activate()`` 先读热力墙：今天已经活跃就**一条会话都不发**。发出去之后轮询
4×1.5s 确认，确认不到就如实报 failed —— 不能因为「请求成功了」就说点亮了。

模块只有 stdlib；所有网络细节走 ``_http_json`` / ``_http_sse`` 两个可替换的
函数，于是状态机可以离线单测。
"""

from __future__ import annotations

from pathlib import Path

import http.client
import json
import time
import urllib.error
import urllib.request
from typing import Any

import upstream

# 成长域：读接口先试 ``/v2`` 前缀，404 再退回裸路径（见 ``_get``）。写接口只有一条。
GROWTH_PATH = "/activity/growth"
STREAK_PATH = GROWTH_PATH + "/streak"
REDEEM_SUMMARY_PATH = GROWTH_PATH + "/redeem/summary"
REDEEM_PATH = GROWTH_PATH + "/redeem"
# 热力墙也走同一条读规则；真机实测它偏偏只认 ``/v2``，所以先试 ``/v2`` 正好命中。
HEATMAP_PATH = GROWTH_PATH + "/heatmap"

# 连签档位。上游在 streak.redemption_status 里用 ``tier_7d_status`` 这样的键，
# 兑换请求里用的却是 ``7d`` —— 两种写法都要认。
TIERS = ("7d", "14d", "28d")

DEFAULT_PROMPT = "你好"
VERIFY_ATTEMPTS = 4
VERIFY_INTERVAL = 1.5
BATCH_GAP = 0.4
HTTP_TIMEOUT = 30.0


# ---------------------------------------------------------------------------
# 传输层（可替换，测试用）
# ---------------------------------------------------------------------------


def _http_json(
    url: str,
    headers: dict[str, str],
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = HTTP_TIMEOUT,
) -> tuple[int, str]:
    """One JSON request. Returns ``(status, body)``; never raises."""
    return upstream._request(url, headers, method=method, payload=payload, timeout=timeout)  # noqa: SLF001


def _http_sse_open(url: str, headers: dict[str, str], *, timeout: float = HTTP_TIMEOUT) -> tuple[int, dict[str, str]]:
    """Open the SSE endpoint just far enough to read its headers, then hang up.

    Reading the body would block: it is an event stream that stays open. Only
    the ``acp-connection-id`` header matters here.
    """
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return response.status, {k.lower(): v for k, v in response.headers.items()}
    except urllib.error.HTTPError as error:
        return error.code, {k.lower(): v for k, v in (error.headers or {}).items()}
    except (http.client.HTTPException, urllib.error.URLError, OSError, TimeoutError) as error:
        return 0, {"error": str(error)}


# ---------------------------------------------------------------------------
# 解析（纯函数）
# ---------------------------------------------------------------------------


def _document(raw: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _data_of(document: dict[str, Any]) -> dict[str, Any]:
    data = document.get("data")
    return data if isinstance(data, dict) else document


def _code_of(document: dict[str, Any]) -> int | None:
    code = document.get("code")
    return code if isinstance(code, int) else None


def tier_status(redemption: Any) -> dict[str, str]:
    """``{tier: available|locked|claimed|unknown}`` from a redemption_status block.

    Measured vocabulary on the live gateway: ``locked`` (streak too short),
    ``claimed`` (already taken this cycle), ``available`` (claimable now).
    

    The upstream spells each entry two ways depending on endpoint
    (``tier_7d_status`` vs ``tier_7d``); both are read, and an unrecognised
    value stays ``unknown`` rather than being treated as claimable.
    """
    out: dict[str, str] = {}
    block = redemption if isinstance(redemption, dict) else {}
    for tier in TIERS:
        value = block.get(f"tier_{tier}_status", block.get(f"tier_{tier}"))
        out[tier] = value if isinstance(value, str) and value else "unknown"
    return out


def available_tiers(redemption: Any) -> list[str]:
    """Only the tiers the gateway marked ``available``.

    Everything else — ``locked``, ``redeemed``, ``unknown`` — is left alone.
    Redeeming a locked tier is a refused write that teaches us nothing, and a
    repeated run must be a no-op rather than a second attempt.
    """
    return [tier for tier, status in tier_status(redemption).items() if status == "available"]


def resolve_acp_endpoint(link: str) -> str:
    """Normalise a session link to its ACP endpoint, without doubling the suffix."""
    value = (link or "").strip().replace("http://", "https://").rstrip("/")
    if not value:
        return ""
    if value.endswith("/api/v1/acp") or value.endswith("/acp"):
        return value
    return value + "/api/v1/acp"


def sse_result(raw: str, rpc_id: int) -> dict[str, Any]:
    """The JSON-RPC result for ``rpc_id`` in an SSE body.

    Raises ``RuntimeError`` when that frame carries an ``error``: a JSON-RPC
    error is a real failure, not a missing frame, and swallowing it would let
    an unlit account report success.
    """
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        try:
            frame = json.loads(line[5:].strip())
        except ValueError:
            continue
        if not isinstance(frame, dict) or frame.get("id") != rpc_id:
            continue
        if frame.get("error"):
            raise RuntimeError(f"ACP RPC error: {str(frame['error'])[:200]}")
        result = frame.get("result")
        return result if isinstance(result, dict) else {}
    return {}


# ---------------------------------------------------------------------------
# 读
# ---------------------------------------------------------------------------


def _credential(account_id: str | None) -> dict[str, Any]:
    credential = upstream._credential_for(account_id or "")  # noqa: SLF001
    if credential is None:
        raise LookupError("找不到这个账号的凭据（可能已从本机移除）")
    return credential


def _get(credential: dict[str, Any], bare_path: str, timeout: float = HTTP_TIMEOUT) -> dict[str, Any]:
    """GET a growth path, trying the ``/v2`` spelling first and the bare one second.

    The attachment that documents this API disagrees with itself about whether the
    growth domain carries ``/v2`` (see the module note). Rather than pin one
    spelling and be wrong on half the deployments, a 404 on the first form retries
    the second — the same rule the upstream's ``readGrowthData`` follows. Only a
    clean envelope is accepted; a business error is raised as-is, because retrying
    it under the other prefix would just spend a second request to hear the same
    refusal.
    """
    base = upstream._billing_base(credential)  # noqa: SLF001
    headers = upstream._base_headers(credential)  # noqa: SLF001
    last = ""
    for path in ("/v2" + bare_path, bare_path):
        status, raw = _http_json(base + path, headers, timeout=timeout)
        document = _document(raw)
        if status == 404:
            last = f"HTTP 404: {path}"
            continue
        if status != 200:
            raise RuntimeError(f"HTTP {status}: {(document.get('msg') or raw)[:120]}")
        code = _code_of(document)
        if code not in (None, 0, 200):
            raise RuntimeError(f"上游 code {code}: {document.get('msg') or ''}".strip())
        return _data_of(document)
    raise RuntimeError(last or "HTTP 404")


def streak_status(account_id: str | None = None) -> dict[str, Any]:
    """Today's streak picture. Read-only, one request."""
    credential = _credential(account_id)
    data = _get(credential, STREAK_PATH)
    streak_raw = data.get("streak")
    streak: dict[str, Any] = streak_raw if isinstance(streak_raw, dict) else {}
    # MEASURED 2026-11-21: `redemption_status` is a SIBLING of `streak` under
    # `data`, not a child of it. Reading only the nested spelling left every
    # tier at "unknown", which would have made redemption silently impossible.
    # `or`, not a `get` default: the sibling key is present-but-null on some
    # responses, and a default only fires when the key is ABSENT — so a null
    # sibling would have shadowed the nested spelling that does carry the tiers.
    redemption = data.get("redemption_status") or streak.get("redemption_status")
    cards_raw = data.get("makeup_cards")
    cards: dict[str, Any] = cards_raw if isinstance(cards_raw, dict) else {}
    days = streak.get("days")
    statuses = tier_status(redemption)
    detail: list[dict[str, Any]] = []
    tiers_raw = redemption.get("tiers") if isinstance(redemption, dict) else None
    for entry in tiers_raw if isinstance(tiers_raw, list) else []:
        if not isinstance(entry, dict):
            continue
        tier = str(entry.get("tier") or "")
        detail.append({
            "tier": tier,
            "status": statuses.get(tier, "unknown"),
            "days": entry.get("days"),
            "credit": entry.get("credit"),
            "energy": entry.get("energy"),
        })
    return {
        "ok": True,
        "days": days if isinstance(days, int) else 0,
        "next_tier": streak.get("next_tier"),
        "next_tier_remaining": streak.get("next_tier_remaining"),
        "tiers": statuses,
        "tiers_detail": detail,
        "available": available_tiers(redemption),
        "makeup_cards": cards.get("balance"),
    }


def heatmap_today(account_id: str | None = None) -> dict[str, Any]:
    """Today's heatmap cell. Read-only; a failure is an empty answer, not a throw."""
    try:
        credential = _credential(account_id)
        data = _get(credential, HEATMAP_PATH)
    except (LookupError, RuntimeError):
        return {}
    today = data.get("today")
    return today if isinstance(today, dict) else {}


def is_active_today(account_id: str | None = None) -> bool:
    return bool(heatmap_today(account_id).get("is_active"))


def pick_model(account_id: str | None = None) -> str | None:
    """A model id from THIS account's region roster.

    Never hardcoded: the CN and global catalogs differ, and the reference
    implementation's ``deepseek-r1`` is not in either.
    """
    try:
        credential = _credential(account_id)
        region = upstream._region(credential)  # noqa: SLF001
        document = upstream.roster(region=region)
    except Exception:  # noqa: BLE001 - a model pick must never sink activation
        return None
    models = document.get("models") if isinstance(document, dict) else None
    if not isinstance(models, list):
        return None
    for model in models:
        if not isinstance(model, dict):
            continue
        model_id = str(model.get("id") or "")
        # "auto" is a routing alias, not a model the console can prompt.
        if model_id and "auto" not in model_id.lower():
            return model_id
    return None


# ---------------------------------------------------------------------------
# 写
# ---------------------------------------------------------------------------


def redeem_tier(account_id: str | None, tier: str) -> dict[str, Any]:
    """Redeem ONE tier. Callers must have seen it ``available`` first."""
    if tier not in TIERS:
        raise ValueError(f"不支持的档位：{tier}")
    credential = _credential(account_id)
    url = upstream._billing_base(credential) + REDEEM_PATH  # noqa: SLF001
    status, raw = _http_json(url, upstream._base_headers(credential), method="POST", payload={"tier": tier})  # noqa: SLF001
    document = _document(raw)
    code = _code_of(document)
    if status != 200 or code not in (None, 0, 200):
        raise RuntimeError(f"HTTP {status} code {code}: {(document.get('msg') or raw)[:120]}")
    return {"ok": True, "tier": tier, "data": _data_of(document)}


def redeem_available(account_id: str | None = None) -> dict[str, Any]:
    """Redeem every tier marked available for one account. Idempotent.

    Returns ``{status: done|skipped|failed, redeemed: [...], days, reason?}``.
    A locked-only snapshot is ``skipped`` and sends no write at all.
    """
    try:
        snapshot = streak_status(account_id)
    except (LookupError, RuntimeError) as error:
        return {"status": "failed", "reason": str(error), "redeemed": []}
    if not snapshot.get("available"):
        return {
            "status": "skipped",
            "reason": "没有可兑换的档位",
            "redeemed": [],
            "days": snapshot.get("days"),
        }
    done: list[str] = []
    reason = ""
    for tier in snapshot["available"]:
        try:
            redeem_tier(account_id, tier)
            done.append(tier)
        except (LookupError, RuntimeError) as error:
            reason = str(error)
            break
    if not done:
        return {"status": "failed", "reason": reason, "redeemed": [], "days": snapshot.get("days")}
    return {
        "status": "done",
        "redeemed": done,
        "days": snapshot.get("days"),
        "reason": reason,
    }


def _acp_headers(token: str, origin: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = {
        "accept": "application/json, text/plain, */*",
        "content-type": "application/json",
        "x-codebuddy-request": "1",
        "x-client-platform": "web",
        "user-agent": upstream.PRODUCT_UA,
        "authorization": f"Bearer {token}",
    }
    if origin:
        headers["origin"] = origin
        headers["referer"] = origin.rstrip("/") + "/"
    if extra:
        headers.update(extra)
    return headers


def _acp_post_json(url: str, token: str, origin: str, *, payload: dict[str, Any], timeout: float = 60.0) -> dict[str, Any]:
    status, raw = _http_json(url, _acp_headers(token, origin), method="POST", payload=payload, timeout=timeout)
    document = _document(raw)
    if status != 200:
        raise RuntimeError(f"HTTP {status}: {(document.get('msg') or raw)[:120]}")
    return document


def start_conversation(account_id: str | None, *, model: str | None = None, prompt: str = DEFAULT_PROMPT) -> dict[str, Any]:
    """The four-step console ACP session. Returns ``{conversationId, sessionId}``.

    Raises on any step that cannot be completed — a half-open session lights
    nothing, and reporting success would be a lie the heatmap contradicts.
    """
    credential = _credential(account_id)
    host = upstream._billing_base(credential)  # noqa: SLF001
    token = credential["token"]
    chosen = model or pick_model(account_id)
    if not chosen:
        raise RuntimeError("该区目录里没有可用的模型 id")

    created: dict[str, Any] | None = None
    last = ""
    # Some builds reject the `plugins` field outright; retry once without it on
    # 400/404 (both spellings were measured).
    for with_plugins in (True, False):
        payload: dict[str, Any] = {"prompt": prompt, "model": chosen}
        if with_plugins:
            payload["plugins"] = []
        try:
            created = _acp_post_json(host + "/console/as/conversations/", token, host, payload=payload)
            break
        except RuntimeError as error:
            last = str(error)
            if "HTTP 400" not in last and "HTTP 404" not in last:
                raise
    if created is None:
        raise RuntimeError(f"建会话失败: {last}")

    data = _data_of(created)
    conversation_id = str(
        data.get("id") or data.get("conversationId") or (data.get("info") or {}).get("id") or ""
    )
    if not conversation_id:
        raise RuntimeError("建会话响应里没有 conversation id")

    session = data.get("session") if isinstance(data.get("session"), dict) else None
    if not session or not session.get("link") or not session.get("token"):
        status, raw = _http_json(
            host + f"/console/as/conversations/{conversation_id}/session",
            _acp_headers(token, host),
        )
        if status != 200:
            raise RuntimeError(f"取会话失败 HTTP {status}")
        session = _data_of(_document(raw))

    link = resolve_acp_endpoint(str(session.get("link") or session.get("endpoint") or ""))
    runtime_token = str(session.get("token") or session.get("accessToken") or "")
    session_id = str(session.get("sessionId") or session.get("session_id") or "")
    if not link or not runtime_token or not session_id:
        raise RuntimeError("会话响应缺少 ACP 连接凭证")

    status, headers = _http_sse_open(
        link,
        _acp_headers(runtime_token, host, {"accept": "text/event-stream"}),
    )
    connection_id = headers.get("acp-connection-id") or ""
    if not connection_id:
        raise RuntimeError(f"ACP 连接响应缺少 connection id（HTTP {status}）")

    def rpc(method: str, params: dict[str, Any], rpc_id: int) -> dict[str, Any]:
        status_code, raw = _http_json(
            link,
            _acp_headers(
                runtime_token,
                host,
                {"accept": "application/json, text/event-stream", "acp-connection-id": connection_id},
            ),
            method="POST",
            payload={"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params},
            timeout=60.0,
        )
        if status_code != 200:
            raise RuntimeError(f"ACP {method} HTTP {status_code}")
        return sse_result(raw, rpc_id)

    rpc(
        "initialize",
        {
            "protocolVersion": 1,
            "clientInfo": {"name": "hermes-workbuddy-connect", "version": "1.0"},
            "clientCapabilities": {
                "fs": {"readTextFile": False, "writeTextFile": False},
                "_meta": {"codebuddy.ai": {"question": False, "terminalOutput": False}},
            },
        },
        1,
    )
    rpc("session/prompt", {"sessionId": session_id, "prompt": [{"type": "text", "text": prompt}]}, 2)

    # Best effort: a failed close must not fail an otherwise-lit session.
    try:
        _http_json(
            link,
            _acp_headers(runtime_token, host, {"acp-connection-id": connection_id}),
            method="DELETE",
            timeout=10.0,
        )
    except Exception:  # noqa: BLE001
        pass

    return {"conversationId": conversation_id, "sessionId": session_id}


def activate(
    account_id: str | None = None,
    *,
    model: str | None = None,
    prompt: str = DEFAULT_PROMPT,
    verify_attempts: int = VERIFY_ATTEMPTS,
    verify_interval: float = VERIFY_INTERVAL,
) -> dict[str, Any]:
    """Make sure this account is 'active today'. Sends NOTHING when it already is.

    Returns ``{status: already_active|activated|failed, ...}``. ``activated``
    means the heatmap confirmed it — a sent session that never lit is
    ``failed`` with the reason, never a success.
    """
    before = heatmap_today(account_id)
    if before.get("is_active"):
        return {"status": "already_active", "score": before.get("score"), "date": before.get("date")}

    try:
        conversation = start_conversation(account_id, model=model, prompt=prompt)
    except (LookupError, RuntimeError, ValueError) as error:
        return {"status": "failed", "reason": str(error)}

    for index in range(max(1, verify_attempts)):
        if index:
            time.sleep(verify_interval)
        now = heatmap_today(account_id)
        if now.get("is_active"):
            return {
                "status": "activated",
                "conversationId": conversation["conversationId"],
                "score": now.get("score"),
                "date": now.get("date"),
            }
    return {
        "status": "failed",
        "reason": "ACP 会话已发出，但热力墙今天仍未点亮",
        "conversationId": conversation["conversationId"],
    }


# ---------------------------------------------------------------------------
# 批量（逐行隔离，一个账号失败不影响其它行）
# ---------------------------------------------------------------------------


def _targets(account_ids: list[str] | None) -> list[tuple[str, str]]:
    import pool  # local import: pool imports upstream, keep the cycle out of module load

    rows = pool.summary(with_credits=False).get("accounts") or []
    wanted = set(account_ids or [])
    out: list[tuple[str, str]] = []
    for row in rows:
        account_id = str(row.get("id") or "")
        if not account_id:
            continue
        if wanted and account_id not in wanted:
            continue
        out.append((account_id, str(row.get("name") or account_id)))
    return out


def attempts_path() -> Path:
    """Where the growth attempt log lives, beside the other state files."""
    import shim

    return shim.settings_path().with_name("growth-attempts.json")


def _read_attempts() -> dict[str, Any]:
    try:
        import state_files

        document = state_files.read_json(attempts_path(), {})
    except Exception:  # noqa: BLE001 - a broken log must not break a growth call
        return {}
    return document if isinstance(document, dict) else {}


def record_attempt(capability: str, *, ok: bool, account_id: str = "",
                   error: Any = "") -> dict[str, Any]:
    """Append one attempt for `capability` (redeem / activate) and return the updated row.

    Keyed by local date then capability, so "how many times today did redeem fail" is a lookup. The
    upstream remains the source of truth about whether today is already settled — this only records
    that WE tried, which is the fact the upstream cannot supply.
    """
    import time as _time

    day = _time.strftime("%Y-%m-%d")
    document = _read_attempts()
    per_day = document.get(day) if isinstance(document.get(day), dict) else {}
    previous = per_day.get(capability) if isinstance(per_day.get(capability), dict) else {}
    row = {
        "tries": int(previous.get("tries") or 0) + 1,
        "failures": int(previous.get("failures") or 0) + (0 if ok else 1),
        "lastOk": bool(ok),
        "lastAttemptAt": int(_time.time()),
        "lastError": str(error or "")[:200],
        "account": str(account_id or "")[:64],
    }
    per_day[capability] = row
    document[day] = per_day
    for key in sorted(document)[:-14]:
        document.pop(key, None)
    try:
        import state_files

        state_files.write_json(attempts_path(), document, indent=1)
    except Exception:  # noqa: BLE001 - logging must never fail the attempt
        pass
    return row


def last_attempts() -> dict[str, Any]:
    """Today's per-capability rows, or {} when nothing has been tried today."""
    import time as _time

    document = _read_attempts()
    today = document.get(_time.strftime("%Y-%m-%d"))
    return today if isinstance(today, dict) else {}


def redeem_all(account_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Redeem for each selected account, serially. Never throws."""
    rows: list[dict[str, Any]] = []
    issued = 0
    for account_id, name in _targets(account_ids):
        if issued:
            time.sleep(BATCH_GAP)
        result = redeem_available(account_id)
        if result["status"] != "skipped":
            issued += 1
        rows.append(
            {
                "id": account_id,
                "name": name,
                "status": result["status"],
                "message": result.get("reason") or f"兑换 {','.join(result['redeemed'])}",
                "redeemed": result["redeemed"],
                "days": result.get("days"),
            }
        )
        # The record, not the decision: the upstream still decides whether today is settled, but a
        # failure must be visible across processes.
        record_attempt("redeem", ok=result["status"] not in ("failed", "error"),
                       account_id=account_id, error=result.get("reason") or "")
    return rows


def activate_all(account_ids: list[str] | None = None, *, model: str | None = None) -> list[dict[str, Any]]:
    """Ensure 'active today' for each selected account, serially. Never throws."""
    rows: list[dict[str, Any]] = []
    issued = 0
    for account_id, name in _targets(account_ids):
        if issued:
            time.sleep(BATCH_GAP)
        result = activate(account_id, model=model)
        if result["status"] == "activated":
            issued += 1
        rows.append(
            {
                "id": account_id,
                "name": name,
                "status": result["status"],
                "message": result.get("reason") or ("今日已活跃，未发送会话" if result["status"] == "already_active" else "已点亮"),
                "score": result.get("score"),
            }
        )
    return rows


def summary(account_ids: list[str] | None = None, *, with_upstream: bool = False) -> dict[str, Any]:
    """Read-only overview. Upstream reads are opt-in: three accounts cost six GETs."""
    rows: list[dict[str, Any]] = []
    for account_id, name in _targets(account_ids):
        row: dict[str, Any] = {"id": account_id, "name": name}
        if with_upstream:
            today = heatmap_today(account_id)
            row["active_today"] = bool(today.get("is_active"))
            row["score"] = today.get("score")
            try:
                snapshot = streak_status(account_id)
                row["days"] = snapshot["days"]
                row["available"] = snapshot["available"]
                row["tiers"] = snapshot["tiers"]
            except (LookupError, RuntimeError) as error:
                row["streak_error"] = str(error)
        rows.append(row)
    return {"ok": True, "with_upstream": with_upstream, "accounts": rows}
