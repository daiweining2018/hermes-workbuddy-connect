"""Our own WorkBuddy upstream client — the parts the local bridge cannot answer.

The bridge (`workbuddy2api`, port 8790) speaks five endpoint families and no
more: chat, messages, responses, models, checkin. Everything the WorkBuddy app
itself knows — the app-channel model roster with its credit multipliers and
promotion badges, the benefit campaigns, per-model load, whether a model will
accept a request of a given size — lives behind documents the bridge never
reads.

This module reads them directly, with the same credential the bridge already
holds (`~/.workbuddy2api/accounts/account-acct_*.json`). Nothing is written
back, no token is logged, and every call is read-only except `claim_benefit`
and `probe`, both of which the user has to ask for.

Measured 2026-11-20 against the CN region:

    GET  https://www.workbuddy.cn/v3/config           58 models, 5 promotions,
                                                     1 tier, per-model `credits`
    POST https://copilot.tencent.com/v2/chat/completions   chat (probe)

`/v3/config` answers a DIFFERENT document per client channel, and the
difference is the whole reason this module exists: with the CLI user agent it
returns 35 models and no promotion feed, with the app user agent it returns 58
models plus `modelPromotions` / `modelTiers`. The bridge asks as the CLI
channel, so its roster can never carry a badge. We ask as the app.

Stdlib only, like the rest of the Python half.
"""

from __future__ import annotations

import datetime as _dt
import binascii
import http.client
import json
import shutil
import re
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any


# The app's own product identity. The version suffixes are inert (measured:
# `WorkBuddy/1.0.0 CLI/2.63.2 CodeBuddy/2.63.2` answers identically); what
# selects the document is the CHANNEL the header claims.
PRODUCT_UA = "WorkBuddy/5.8.3 WorkBuddy/5.8.3 CLI/2.161.0"
CLI_UA = "CLI/2.63.2 CodeBuddy/2.63.2"

CN_BILLING = "https://www.codebuddy.cn"
#: 出厂默认。真正的取值走 `cn_gateway.base()`：企业网络会按 SNI 重置这个主机，
#: 桌面端能用而我们不能用，就是因为桌面端读了 failover 列表（上游 issue #220）。
CN_CHAT = "https://copilot.tencent.com"


import local_store

def cn_chat() -> str:
    """当前生效的国内网关 base（用户覆盖值优先，非法值已由 cn_gateway 拒绝）。"""
    try:
        import cn_gateway

        return cn_gateway.base()
    except Exception:  # noqa: BLE001 - 便利功能，绝不能拖垮主链路
        return CN_CHAT
GLOBAL_BASE = "https://www.workbuddy.ai"

# Hosts that answer the app-channel config. Measured byte-identical on the CN
# region, so the first that answers wins and a corporate SNI filter on one of
# them does not take the roster down with it.
CONFIG_HOSTS = ("https://www.workbuddy.cn", "https://copilot.tencent.com")

CONFIG_PATH = "/v3/config"
#: The pre-`/v3/config` CN catalog. Only read while `/v3/config` is unreachable —
#: it publishes neither `modelPromotions` nor `modelTiers`, so a catalog read
#: through here cannot draw a campaign badge.
LEGACY_MODELS_PATH = "/v2/enterprises/personal/models"
CHAT_PATH = "/v2/chat/completions"
BUSY_PATH = "/v2/chat/busy"

CONFIG_TTL_SECONDS = 600
BENEFIT_TTL_SECONDS = 1800

# How a probe is sized. The upstream rate-limits by REQUEST VOLUME (~20k passes,
# ~30k is refused), so a tiny ping answers a different question than the one the
# user is asking.
DEFAULT_PROBE_INPUT_TOKENS = 25_000
PROBE_INPUT_TOKEN_CHOICES = (10_000, 20_000, 30_000, 50_000, 100_000)
_CHARS_PER_TOKEN = 4.5
_PROBE_FILLER = "The quick brown fox jumps over the lazy dog. "
_PROBE_SYSTEM = "You are a helpful assistant. Answer in one word."
_PROBE_MAX_TOKENS = 16

_config_cache: dict[str, dict[str, Any]] = {}
_benefit_cache: dict[str, Any] = {"at": 0.0, "value": None}

# Business codes worth telling apart, all seen in real refusals.
CODE_RATE_LIMIT = 6004
CODE_MODEL_BUSY = 14003
#: `11115` is the CONTEXT-WINDOW refusal, not a credit one. Upstream calls it
#: `CONTEXT_TOO_LONG_CODE` and answers it in two shapes (numbers, or a localized
#: sentence with no numbers). Reading it as "out of credit" told the user to top
#: up when the only useful move was to compact the conversation, and — worse —
#: `needs_wait()` treated it as a cooldown, so a too-long prompt benched a
#: perfectly healthy account.
CODE_CONTEXT_TOO_LONG = 11115
CODE_POLICY = 11140
CODE_CHANNEL = 11128
#: `14018` is the real credits-exhausted code (`Credits exhausted`).
CODE_OUT_OF_CREDIT = 14018
CODE_TOOL_SCHEMA = 11133
#: The other tool-definition refusal (`11129`, "invalid function call
#: parameters"). Same meaning, different code depending on the model family —
#: DeepSeek answers 11129 where GLM/Kimi/MiMo answer 11133 (upstream #253).
CODE_TOOL_PARAMS = 11129


# ---------------------------------------------------------------- credentials


def _direct_credential(region: str | None = None) -> dict[str, Any] | None:
    """凭据来自我们自己的存储（`credentials.py`），不再依赖桥接。

    这是"直连 WorkBuddy"的接入点：`credentials` 负责种入/续期，这里只把它投影成
    与桥接文件同形的 `{id, nickname, uid, domain, token, endpoint}`，让上层无感。
    """
    try:
        import credentials
    except Exception:  # noqa: BLE001 - 便利功能，缺了就当没有
        return None
    entry = credentials.active(region)
    if not entry:
        return None
    return credential_from_entry(entry)


def credential_from_entry(entry: dict[str, Any]) -> dict[str, Any] | None:
    """把一个自有凭据条目投影成 `{id, nickname, uid, domain, token, endpoint}`。"""
    auth = entry.get("auth") if isinstance(entry.get("auth"), dict) else {}
    token = str(auth.get("accessToken") or "")
    if not token:
        return None
    backend = "global" if str(entry.get("backend")) == "global" else "domestic"
    return {
        "id": entry.get("id") or "",
        "nickname": entry.get("nickname") or "",
        "uid": entry.get("uid") or "",
        "domain": backend,
        "token": token,
        "endpoint": entry.get("endpoint") or (GLOBAL_BASE if backend == "global" else cn_chat()),
        "source": "direct",
    }


def rotate_credential(region: str, exclude_id: str = "") -> dict[str, Any] | None:
    """换一个账号（429 用）。没有别的账号就返回 None，绝不假装换了。

    顺序按自有存储里的顺序，跳过 `exclude_id`（刚被限流的那个）。这就是上游
    `account-pool` 的 429 换号语义，只是从桥接搬到了我们自己的凭据上。
    """
    try:
        import credentials
    except Exception:  # noqa: BLE001
        return None
    for entry in credentials.accounts_for(region):
        if str(entry.get("id")) == str(exclude_id):
            continue
        candidate = credential_from_entry(entry)
        if candidate:
            return candidate
    return None


def refresh_credential(credential: dict[str, Any] | None = None) -> bool:
    """续期（401 之后调用）。返回是否拿到了新 token。"""
    try:
        import credentials
    except Exception:  # noqa: BLE001
        return False
    target = credential or {}
    for entry in credentials.load():
        if target.get("id") and entry.get("id") == target.get("id"):
            return credentials.refresh_and_save(entry)
    entry = credentials.active()
    return bool(entry) and credentials.refresh_and_save(entry)


def credential_for_id(account_id: str, region: str | None = None) -> dict[str, Any] | None:
    """One named account's credential, or None when that account is not usable.

    The pool decides WHO serves; this turns that decision into a token. Kept apart
    from `credential_for_region` (which answers "whichever account is active")
    because rotation needs a specific account and must not silently accept a
    different one — serving from an account the ranking did not pick would make
    "当前使用" a lie.

    A named account that has no token is None, not a fallback: the caller then moves
    to the next candidate, which is exactly the rotation the user asked for.
    """
    wanted = str(account_id or "").strip()
    if not wanted:
        return None
    try:
        import credentials  # noqa: PLC0415 - lazy, like the rest
    except Exception:  # noqa: BLE001 - no store means no named credential
        return None
    for entry in credentials.load():
        if str(entry.get("id") or "") != wanted:
            continue
        if region:
            backend = str(entry.get("backend") or "domestic")
            if (backend == "global") != (region == "global"):
                return None
        return credential_from_entry(entry)
    return None


def credential_for_region(region: str) -> dict[str, Any] | None:
    """The first usable credential whose own domain belongs to `region`.

    Region is a property of the credential, not of the model: the same model id
    can exist on both sides while the balances behind it never mix.
    """
    direct = _direct_credential(region)
    if direct:
        return direct
    for account_id, _path, data in local_store.account_records():
        auth = data.get("auth") if isinstance(data, dict) else None
        if not isinstance(auth, dict) or not auth.get("accessToken"):
            continue
        backend = str(data.get("backend") or "domestic")
        if (backend == "global") != (region == "global"):
            continue
        account = data.get("account") or {}
        return {
            "id": data.get("id") or account_id,
            "nickname": account.get("nickname") or "",
            "uid": account.get("uid") or "",
            "domain": backend,
            "token": auth["accessToken"],
            "endpoint": data.get("endpoint") or (GLOBAL_BASE if backend == "global" else cn_chat()),
        }
    return None


def regions_with_accounts() -> dict[str, int]:
    """How many usable credentials each region has. Drives which provider exists."""
    counts = {"cn": 0, "global": 0}
    try:
        import credentials

        for entry in credentials.load():
            auth = entry.get("auth") if isinstance(entry.get("auth"), dict) else {}
            if str(auth.get("accessToken") or ""):
                counts["global" if str(entry.get("backend")) == "global" else "cn"] += 1
    except Exception:  # noqa: BLE001
        pass
    if counts["cn"] or counts["global"]:
        return counts
    for _account_id, _path, data in local_store.account_records():
        auth = data.get("auth") if isinstance(data, dict) else None
        if isinstance(auth, dict) and auth.get("accessToken"):
            counts["global" if str(data.get("backend") or "domestic") == "global" else "cn"] += 1
    return counts


def accounts_view() -> dict[str, Any]:
    """The account list in the shape the pool code expects, bridge-free.

    `bridge.accounts()` answers ``{ok, accounts:[{id, nickname, active, backend}],
    settings}``. Our own store can produce the same projection — `credentials.load()`
    holds the accounts and `credentials.active_id()` names the selected one — so the
    bridge is only consulted when the store is empty (a machine that has never been
    seeded). Keeping one shape means callers do not care which source answered.

    This is the accessor that lets `upstream` stop depending on the bridge: DSH's
    plugin reads its own credential store and never spawns a proxy, and we can do
    the same because `credentials.py` already refreshes tokens itself.
    """
    try:
        import credentials  # noqa: PLC0415 - lazy

        entries = credentials.load()
    except Exception:  # noqa: BLE001 - fall through to the bridge
        entries = []
    if entries:
        active_id = ""
        try:
            active_id = credentials.active_id()
        except Exception:  # noqa: BLE001
            active_id = ""
        rows = []
        for index, entry in enumerate(entries):
            account_id = str(entry.get("id") or "")
            if not account_id:
                continue
            rows.append({
                "id": account_id,
                "uid": entry.get("uid") or "",
                "nickname": entry.get("nickname") or "",
                "backend": entry.get("backend") or "domestic",
                "active": (account_id == active_id) if active_id else index == 0,
            })
        if rows:
            settings = {}
            try:
                settings = local_store.local_settings()  # noqa: SLF001 - shared shape
            except Exception:  # noqa: BLE001
                settings = {}
            return {"ok": True, "accounts": rows, "source": "direct", "settings": settings}
    # Nothing in the store: a machine that has never been seeded. Ask the bridge, but
    # tolerate its absence — `import bridge` inside the block above makes `bridge` a
    # LOCAL name, so reaching here without a fresh import raised UnboundLocalError on
    # a first run. That is the one case this fallback exists for, so it must work when
    # there is no account AND no bridge: an empty answer is the honest one.
    try:

        return accounts_view()
    except Exception as exc:  # noqa: BLE001 - a first run has no bridge either
        return {"ok": True, "accounts": [], "source": "empty", "settings": {},
                "note": f"还没有账号：{type(exc).__name__}"}


def active_credential() -> dict[str, Any] | None:
    """The account the bridge is currently serving, with its bearer token.

    Returns the same shape `bridge.credits()` uses, so a caller can hold one
    credential and pass it around: `{id, nickname, uid, domain, token}`.
    """
    direct = _direct_credential()
    if direct:
        return direct
    accounts = accounts_view()
    active_id = None
    if accounts.get("ok"):
        for row in accounts.get("accounts") or []:
            if row.get("active"):
                active_id = row.get("id")
                break
    files = local_store.account_files()  # noqa: SLF001 - same package, one source of truth
    chosen = None
    for account_id, _path, data in files:
        token = ((data.get("auth") or {}).get("accessToken") or "").strip()
        if not token:
            continue
        account_id = data.get("id") or ""
        if active_id and account_id == active_id:
            chosen = data
            break
        if chosen is None:
            chosen = data
    if chosen is None:
        return None
    account = chosen.get("account") or {}
    return {
        "id": chosen.get("id") or "",
        "nickname": account.get("nickname") or "",
        "uid": account.get("uid") or "",
        "domain": chosen.get("backend") or "domestic",
        "token": (chosen.get("auth") or {}).get("accessToken") or "",
        "endpoint": chosen.get("endpoint") or cn_chat(),
    }


def _region(credential: dict[str, Any]) -> str:
    return "global" if credential.get("domain") == "global" else "cn"


def _billing_base(credential: dict[str, Any]) -> str:
    return GLOBAL_BASE if _region(credential) == "global" else CN_BILLING


def _chat_base(credential: dict[str, Any]) -> str:
    return GLOBAL_BASE if _region(credential) == "global" else cn_chat()


def _base_headers(credential: dict[str, Any]) -> dict[str, str]:
    origin = _billing_base(credential)
    headers = {
        "Authorization": f"Bearer {credential['token']}",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "User-Agent": PRODUCT_UA,
        "X-Requested-With": "XMLHttpRequest",
        "X-Product": "WorkBuddy",
        "X-Agent-Purpose": "conversation",
        "X-IDE-Name": "WorkBuddy",
        "X-IDE-Type": "WorkBuddy",
        "X-IDE-Version": "5.8.3",
        "Origin": origin,
        "Referer": f"{origin}/",
        "X-Domain": credential.get("domain") or "domestic",
    }
    if credential.get("uid"):
        headers["X-User-Id"] = credential["uid"]
    return headers


def _conversation_headers() -> dict[str, str]:
    """The identity triple the chat endpoint requires (business code 11128)."""
    return {
        "X-Conversation-ID": str(uuid.uuid4()),
        "X-Conversation-Request-ID": str(uuid.uuid4()),
        "X-Conversation-Message-ID": str(uuid.uuid4()),
    }


def _request(
    url: str,
    headers: dict[str, str],
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 30.0,
    attempts: int = 2,
) -> tuple[int, str]:
    """One call, with a transport retry — except where a retry could bill twice.

    `attempts=1` is for the PAID submits (image generation, video task creation):
    a timeout there means the upstream may already have accepted and billed the
    work, so resending it produces a second charge and a second image/video. Every
    other caller here reads state (config, roster, balance, check-in), where a
    resend is harmless and the gateway truncates replies often enough that the
    retry is worth having.
    """
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    # This gateway truncates chunked replies often enough that a single lost
    # chunk would blank a whole panel. `IncompleteRead` is an HTTPException, not
    # an OSError, so it has to be named to be retried at all.
    last_error: object = None
    for _attempt in range(max(1, int(attempts))):
        request = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode("utf-8", "replace")
        except (http.client.HTTPException, urllib.error.URLError, OSError, TimeoutError) as error:
            last_error = error
            continue
    return 0, str(last_error)


def request_with_headers(
    url: str,
    headers: dict[str, str],
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    timeout: float = 30.0,
) -> tuple[int, str, dict[str, str]]:
    """Like `_request`, but also returns the response headers.

    Added rather than changing `_request`'s signature: two dozen call sites do not
    need headers, and widening a return tuple everywhere would be a lot of churn
    for one caller. `Retry-After` is the reason this exists — it is the server
    stating exactly when a retry works, and it outranks anything inferred from the
    body text.
    """
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            collected = {key.lower(): value for key, value in response.headers.items()}
            return response.status, response.read().decode("utf-8", "replace"), collected
    except urllib.error.HTTPError as error:
        collected = {key.lower(): value for key, value in (error.headers or {}).items()}
        return error.code, error.read().decode("utf-8", "replace"), collected
    except (http.client.HTTPException, urllib.error.URLError, OSError, TimeoutError) as error:
        return 0, str(error), {}


def _json(raw: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return None


# ------------------------------------------------------------------ schedule


def _now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=8)))


def _hhmm(value: str) -> _dt.time | None:
    """Parse `HH:MM`, accepting `24:00` as the end of the day.

    A window that "runs until midnight" is written `24:00` at least as often as `00:00`, and
    rejecting it made the whole schedule read as active — the opposite of the intended window.
    `24:00` becomes 23:59:59.999999 so it sorts after every real time in the day while still
    closing the window at the end.
    """
    match = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", value or "")
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if minute > 59:
        return None
    if hour == 24 and minute == 0:
        return _dt.time(23, 59, 59, 999999)
    if hour > 23:
        return None
    return _dt.time(hour, minute)


def _schedule_zone(schedule: dict[str, Any]) -> _dt.tzinfo | None:
    """The zone a schedule's windows are written in, or None when it does not say.

    `zoneinfo` reads the IANA name the payload carries. An unreadable name yields None, which means
    "compare in local time" — the previous behaviour, now the fallback rather than the rule.
    """
    name = schedule.get("timezone") or schedule.get("timeZone") or schedule.get("tz")
    if not isinstance(name, str) or not name.strip():
        return None
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name.strip())
    except Exception:  # noqa: BLE001 - an unknown zone must not break the badge
        return None


def window_active(schedule: Any, now: _dt.datetime | None = None) -> bool:
    """Whether a promotion's `schedule` covers `now`.

    The shape upstream publishes today is
    `{"daily": [{"start": "23:00", "end": "7:50"}], "timezone": "Asia/Shanghai"}`,
    and a window whose end is earlier than its start wraps midnight (the night
    discount does exactly that).

    An ABSENT or unrecognised schedule counts as active: a badge the upstream
    published and we could not read is still a badge the user should see. The
    opposite default would hide promotions on the first day upstream adds a key.
    """
    if not isinstance(schedule, dict) or not schedule:
        return True
    windows = schedule.get("daily")
    if not isinstance(windows, list) or not windows:
        return True
    moment_dt = now or _now()
    zone = _schedule_zone(schedule)
    if zone is not None:
        # The windows are written on the promotion author's clock; comparing them to this
        # machine's wall time read the wrong hours for everyone outside that zone.
        try:
            moment_dt = moment_dt.astimezone(zone)
        except (ValueError, OSError):
            pass
    moment = moment_dt.time()
    readable = 0
    for window in windows:
        if not isinstance(window, dict):
            continue
        start = _hhmm(str(window.get("start") or ""))
        end = _hhmm(str(window.get("end") or ""))
        if start is None or end is None:
            # Skip THIS window, not the whole schedule: one malformed entry must not mask the
            # others. If nothing at all parses we still fall back to active, below.
            continue
        readable += 1
        # Compare at MINUTE granularity. A window `0:00-23:59` is written to cover the whole of the
        # 23:59 minute, but `moment <= end` compared seconds too: at 23:59:30 the comparison was
        # false, so an all-day window stopped covering its own last minute. The schedule has no
        # second field, so neither should the comparison.
        minute_of_day = moment.hour * 60 + moment.minute
        start_minute = start.hour * 60 + start.minute
        end_minute = end.hour * 60 + end.minute
        if start_minute <= end_minute:
            if start_minute <= minute_of_day <= end_minute:
                return True
        elif minute_of_day >= start_minute or minute_of_day <= end_minute:  # wraps midnight
            return True
    # No window covered `now`. If at least one window was readable, that is a real answer. If
    # NONE could be read, fall back to active — the documented default: a badge we cannot read is
    # still a badge the user should see, and hiding it on the first day upstream changes a spelling
    # would be worse than showing a stale one.
    return True if readable == 0 else False


def _promo_label(promo: dict[str, Any]) -> str:
    badge = promo.get("badge") or {}
    for key in ("labelZh", "label", "textZh", "text", "labelEn"):
        value = badge.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _promo_view(promo: dict[str, Any], now: _dt.datetime) -> dict[str, Any] | None:
    model_ids = [str(m) for m in (promo.get("modelIds") or []) if m]
    if not model_ids or promo.get("enabled") is False:
        return None
    label = _promo_label(promo)
    if not label:
        return None
    return {
        "id": promo.get("id") or "",
        "label": label,
        "color": (promo.get("badge") or {}).get("color") or "",
        "kind": promo.get("kind") or "",
        "model_ids": model_ids,
        "active": window_active(promo.get("schedule"), now),
        "schedule": promo.get("schedule"),
        "discount": promo.get("discount"),
    }


# -------------------------------------------------------------- config roster


def _config_hosts(region: str) -> tuple[str, ...]:
    """The hosts that answer this region's `/v3/config`.

    The two regions do NOT share a host, and getting this wrong is silent:
    `credential_for_region("global")` returns a token scoped to
    `workbuddy.ai` / `codebuddy.ai`, and sending it to `www.workbuddy.cn`
    answers HTTP 401 — which `config_document` then reports as "该区没有可用的
    账号凭证" only if it were absent, or as a plain host-level HTTP error if it
    is present. Measured: the CN host set answers 401 for a global token, and
    vice versa; the credential is only valid against its own brand domain.

    The global side reads `workbuddy.ai`, and `codebuddy.ai` only when the
    credential itself was issued there — `oauth.ts` documents that the two
    brand domains do not accept each other's tokens.
    """
    if region != "global":
        return CONFIG_HOSTS
    return ("https://www.codebuddy.ai",) if _is_codebuddy_domain(region) else (GLOBAL_BASE,)


def _is_codebuddy_domain(region: str) -> bool:
    """Whether this region's credential belongs to the `codebuddy.ai` brand.

    Reads the credential rather than a setting: the domain is stamped on the
    account by whoever issued it, and a user with both kinds signed in must get
    each one sent to its own host.
    """
    credential = credential_for_region(region)
    domain = str((credential or {}).get("domain") or "").strip().lower()
    return domain == "codebuddy.ai" or domain.endswith(".codebuddy.ai")


def config_document(refresh: bool = False, region: str | None = None) -> dict[str, Any]:
    """The app-channel product config, cached per region.

    Cache key is the region, not the account: switching accounts inside a region
    does not change the document, while crossing regions always does — the two
    catalogs are different products with different prices.
    """
    import time

    key = "global" if region == "global" else "cn"
    cache = _config_cache.setdefault(key, {"doc": None, "at": 0.0, "host": ""})
    now = time.time()
    if not refresh and cache["doc"] is not None and now - cache["at"] < CONFIG_TTL_SECONDS:
        return {
            "ok": True,
            "data": cache["doc"],
            "host": cache["host"],
            "cached": True,
            "region": key,
        }
    credential = credential_for_region(key) if region else active_credential()
    if credential is None:
        return {"ok": False, "error": f"该区没有可用的账号凭证（{key}）"}
    headers = _base_headers(credential)
    last_error = ""
    for host in _config_hosts(key):
        status, raw = _request(host + CONFIG_PATH, headers)
        if status != 200:
            last_error = f"{host} → HTTP {status}"
            continue
        document = _json(raw)
        data = (document or {}).get("data") if isinstance(document, dict) else None
        if not isinstance(data, dict) or not data.get("models"):
            last_error = f"{host} → 响应里没有 models"
            continue
        _config_cache[key].update({"at": now, "doc": data, "host": host, "error": None})
        return {"ok": True, "data": data, "host": host, "cached": False, "region": key}
    # CN has a documented second door. The README says it plainly: "If CN cannot
    # read `/v3/config`, it falls back to the legacy
    # `/v2/enterprises/personal/models` and logs a line, so that path is used
    # only while degraded." Without it, a CN `User-Agent` change upstream turns
    # "degraded" into "no catalog at all" — and the failure mode is a silently
    # empty model list, which reads like "you have no models".
    #
    # Deliberately CN only: the global gateways do not publish this path (the
    # international `/v3/config` is its own product document), so probing it
    # there would just add a guaranteed 404.
    if key == "cn":
        fallback = _legacy_cn_models(credential)
        if fallback is not None:
            _config_cache[key].update(
                {"at": now, "doc": fallback, "host": "legacy:/v2/enterprises/personal/models", "error": None}
            )
            return {
                "ok": True,
                "data": fallback,
                "host": "legacy:/v2/enterprises/personal/models",
                "cached": False,
                "region": key,
                "degraded": True,
            }
    _config_cache[key]["error"] = last_error
    return {"ok": False, "error": last_error or "配置文档读取失败"}


def _legacy_cn_models(credential: dict[str, Any]) -> dict[str, Any] | None:
    """The pre-`/v3/config` CN catalog, reshaped into the modern document.

    Two things matter and both are behavioural, not cosmetic:

    * **It carries no `modelPromotions` and no `modelTiers`** — that is why the
      README calls this the degraded path. Returning the rows without those keys
      is the honest answer; inventing empty lists would make "we are degraded"
      indistinguishable from "upstream has no campaign today".
    * **It lists models by `modelId`, not `id`.** Every consumer downstream
      (`_row_of`, `_cli_roster_ids`, the badge reader) keys on `id`, so the
      rename happens here once instead of at six call sites.
    """
    status, raw = _request(_chat_base(credential) + LEGACY_MODELS_PATH, _base_headers(credential))
    if status != 200:
        return None
    document = _json(raw)
    data = (document or {}).get("data") if isinstance(document, dict) else None
    rows = data.get("models") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        return None
    reshaped: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        item = dict(row)
        if not item.get("id"):
            item["id"] = item.get("modelId") or item.get("model_id")
        if not item.get("id"):
            continue
        reshaped.append(item)
    if not reshaped:
        return None
    return {"models": reshaped}


def promotions(now: _dt.datetime | None = None, refresh: bool = False,
               region: str | None = None) -> list[dict[str, Any]]:
    document = config_document(refresh=refresh, region=region)
    if not document.get("ok"):
        return []
    moment = now or _now()
    views = []
    for promo in document["data"].get("modelPromotions") or []:
        if isinstance(promo, dict):
            view = _promo_view(promo, moment)
            if view is not None:
                views.append(view)
    return views


def _tier_view(tier: dict[str, Any]) -> dict[str, Any] | None:
    model_ids = [str(m) for m in (tier.get("modelIds") or []) if m]
    if not model_ids or tier.get("enabled") is False:
        return None
    label = (tier.get("badge") or {}).get("label") or ""
    return {
        "id": tier.get("id") or "",
        "label": label,
        "model_ids": model_ids,
        "hover": (tier.get("hover") or {}).get("textZh") or "",
    }


CHECKIN_STATUS_PATH = "/v2/billing/meter/checkin-activity-status"
CHECKIN_PATH = "/v2/billing/meter/daily-checkin"


def checkin_status(credential: dict[str, Any] | None = None) -> dict[str, Any]:
    """今天的签到状态。直连上游，不再经过桥接的 `/v1/checkin-status`。

    上游应答的 `data` 字段与桥接归一化后的形状**完全一致**（实测 2026-11-22）：
    `today_checked_in` / `streak_days` / `daily_credit` / `today_credit` /
    `total_credits` / `checkin_dates` / `week_progress` …，所以这里只是转发。
    """
    cred = credential or active_credential()
    if cred is None:
        return {"ok": False, "error": "没有可用的账号凭证"}
    url = _billing_base(cred) + CHECKIN_STATUS_PATH
    status, raw = _request(url, _base_headers(cred), method="POST", payload={})
    if status != 200:
        return {"ok": False, "error": f"HTTP {status}", "status": status}
    try:
        payload = json.loads(raw)
    except ValueError:
        return {"ok": False, "error": "应答不是 JSON", "status": status}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    return {"ok": True, "status": status, **data}


CREDITS_TTL = 300.0
_credits_view_cache: dict[str, Any] = {"at": 0.0, "payload": None}
CREDIT_RESOURCE_PATH = "/v2/billing/meter/get-user-resource"
# Ceiling on page-walking in `_collect_all_pages`. The endpoint does not page today,
# so this only bounds the day it starts: enough for ~10k packages at the declared
# page size, few enough that a misbehaving server cannot stall a balance refresh.
_PAGE_HARD_CAP = 50


def _group_packages(packages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse per-pack rows into one row per package name.

    Measured on a real CN account (2026-11-27): 21 live packs, **2 distinct names**,
    one of them repeated 20 times (「CodeBuddy个人版国内运营裂变包」, 100 credits
    each). Drawn row-per-pack that is a wall of identical lines — the operator cannot
    tell 2000 credits from 100 at a glance. Grouped, it is two lines.

    Grouping key is `(name, kind)`, not name alone. `SubProductCode` separates a
    monthly subscription (its deadline is the *current cycle's* end, so it will
    refresh) from a one-off gift (that deadline is final). Two packs that share a
    label but differ there must not be merged — the merged row would have to invent
    a single deadline, and whichever one it picked would be wrong for the other.

    **A nameless pack is never merged.** Grouping needs a name to group under; two
    nameless packs are not "the same pack", they are two packs we cannot label. Each
    gets its own group (keyed by index) so its amount and deadline still reach the
    card. Folding them into one `""` row would sum credits that expire on different
    days and hide both real deadlines behind one invented one — the exact drift the
    per-package test in `test_expiring_credits.py` exists to catch.

    Sorted by remaining descending so the biggest pack is first, ties broken by name
    for a stable order.
    """
    buckets: dict[tuple[str, str], dict[str, Any]] = {}
    for index, pack in enumerate(packages):
        if not isinstance(pack, dict):
            continue
        name = str(pack.get("name") or "")
        kind = str(pack.get("kind") or "")
        # Nameless packs get a unique key so they cannot collapse together.
        key = (name, kind) if name else ("", f"\x00{index}")
        entry = buckets.get(key)
        if entry is None:
            buckets[key] = {
                "name": name,
                "kind": kind,
                "remaining": round(float(pack.get("remaining") or 0), 2),
                "count": 1,
                # The soonest deadline in the group: it is the one that actually
                # costs the user credits first, so it is the honest number to show.
                "soonest_expiry_at": pack.get("expires_at"),
                "soonest_expiry_ms": pack.get("expires_at_ms"),
                # Fill this in below once every member is known.
                "deadlines_differ": False,
            }
            continue
        entry["remaining"] = round(entry["remaining"] + float(pack.get("remaining") or 0), 2)
        entry["count"] += 1
        expiry = pack.get("expires_at")
        current = entry.get("soonest_expiry_at")
        if expiry is not None and (current is None or expiry < current):
            entry["soonest_expiry_at"] = expiry
            entry["soonest_expiry_ms"] = pack.get("expires_at_ms")

    # A group whose members expire on different days cannot honestly show one date as
    # "the" deadline — say so instead of picking one silently. Nameless packs are
    # singleton groups by construction, so they can never disagree with themselves.
    for (name, kind), entry in buckets.items():
        if not name or entry["count"] < 2:
            continue
        expiry = entry.get("soonest_expiry_at")
        entry["deadlines_differ"] = any(
            p.get("expires_at") != expiry
            for p in packages
            if isinstance(p, dict)
            and str(p.get("name") or "") == name
            and str(p.get("kind") or "") == kind
        )

    groups = list(buckets.values())
    for entry in groups:
        entry["soonest_expiry"] = _stamp_text(entry.get("soonest_expiry_at"))
    # Soonest-expiring first — the same order the spending rule uses ("spend the
    # credits that lapse first"). This also preserves the upstream's own row order
    # for a ledger whose packages all share one deadline, which the card's
    # per-package test reads.
    groups.sort(key=lambda g: (
        g.get("soonest_expiry_at") is None,
        g.get("soonest_expiry_at") or 0.0,
        str(g.get("name") or ""),
    ))
    return groups


def _balance_of(credential: dict[str, Any], *, now: float | None = None) -> dict[str, Any]:
    """One account's spendable balance, summed over unexpired credit packages.

    Same endpoint the official client reads (`get-user-resource`): the response
    lists packages, each with a remaining amount and an end time, so the number a
    user cares about is the sum of the ones still valid.
    """
    token = str(credential.get("token") or "")
    if not token:
        return {"ok": False, "error": "没有可用的 access token（账号可能已过期）"}
    # No `PackageEndTimeRange*` filter: the subscription package (个人体验版 /
    # 套餐基础积分) carries an empty `ExpiredTime`, so any end-time window drops it
    # and the balance comes back short by the whole plan allowance. Measured on
    # 账号A: with the window 80 packages / 4220; without it 81 / 4720.
    # Expiry is judged per-package below instead, where the field is in hand.
    body = {
        "PageNumber": 1,
        "PageSize": 100,
        "ProductCode": "p_tcaca",
        "Status": [0, 3],
    }
    status, raw = _request(
        _billing_base(credential) + CREDIT_RESOURCE_PATH,
        _base_headers(credential),
        method="POST",
        payload=body,
    )
    if status != 200:
        return {"ok": False, "error": f"HTTP {status}", "status": status, "raw": raw[:200]}
    document = _json(raw)
    if not isinstance(document, dict):
        return {"ok": False, "error": "余额应答不是 JSON 对象"}
    # Measured shape: {"code":0,"data":{"Response":{"Data":{
    #   "Accounts":[{... "CapacityRemainPrecise": 4262, "ExpiredTime": "..."}],
    #   "TotalCount":81,"TotalDosage":4262}}}}
    # Field names are PascalCase and the nesting is two levels deeper than the
    # other billing endpoints, so this walks it explicitly rather than guessing.
    try:
        data_block = document["data"]["Response"]["Data"]
    except (KeyError, TypeError):
        return {"ok": False, "error": "余额应答结构不认识"}
    rows = data_block.get("Accounts") or []
    # The endpoint currently IGNORES every paging argument — `PageNumber`/`PageSize`,
    # their case variants, `Limit`/`Take`, and `Status` all come back with the same
    # full list — so one request happens to be complete. That is not a guarantee: it
    # is undocumented server behaviour, and the day it starts paging, the balance
    # silently under-reports and nothing raises. Verified by comparing the row count
    # against `TotalCount` (they match on all four accounts: 81/75/74/17) rather than
    # trusting it. Walk the remaining pages only if the first one is short, so the
    # normal path stays a single round-trip.
    declared_total = _num(data_block.get("TotalCount"))
    if declared_total is not None and len(rows) < declared_total:
        rows = _collect_all_pages(rows, credential, body, declared_total)
    total = 0.0
    soonest: float | None = None
    live_packages = 0
    # Per-package detail, kept rather than discarded. Summing to one number loses the
    # only fact the pool's ordering needs: HOW MUCH lapses soon. With just the total and
    # the soonest date, an account holding 9000 credits where 50 expire tomorrow looks
    # entirely "about to lapse", and the rule spends the wrong pile.
    packages: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        # Which field is "remaining" depends on the package kind. A subscription
        # package (套餐基础积分) reports `CapacityRemain` = the FULL allowance (500)
        # because it refills monthly and never truly depletes; the spendable figure
        # is the per-cycle remainder (325.98 of 500). Bonus packs have no cycle, so
        # `CycleCapacityRemainPrecise` mirrors `CapacityRemainPrecise` and either is
        # correct. Reading the wrong one over-reports by the consumed amount.
        #
        # Discriminated by `SubProductCode`: bonus packs carry `..._bonus_pack`, the
        # subscription carries the plain `sp_tcaca_codebuddy_ide`. A stable code,
        # unlike `PackageName`/`SubProductName` which are display strings. The cycle
        # counters (`RemainCycles` 0, `TotalCycles` 1) are identical on both kinds
        # and separate nothing, and comparing the remain fields is circular.
        # An ABSENT code must not be read as "subscription" — that would treat every
        # unknown package as refilling and drop its deadline, disabling the very
        # rule this file guards. Absent means "not known to be cycled".
        sub_code = str(item.get("SubProductCode") or "").lower()
        is_cycled = bool(sub_code) and "bonus" not in sub_code
        if is_cycled:
            remaining = _num(
                item.get("CycleCapacityRemainPrecise"),
                item.get("CycleCapacityRemain"),
                item.get("CapacityRemainPrecise"),
                item.get("CapacityRemain"),
            )
            # A cycled package's deadline is its current cycle's end: it does not
            # vanish then, it refills, so nothing here is "lost if unspent" and it
            # must not drive the expiring-first ranking.
            expires = None
        else:
            remaining = _num(item.get("CapacityRemainPrecise"), item.get("CapacityRemain"))
            # `ExpiredTime` is the intuitive field and is EMPTY on every package
            # that still holds balance — only already-drained ones carry a date
            # there, which made every live package look perpetual and silently
            # disabled the expiring-first rule. `DeductionEndTime` (epoch ms) is
            # the real deadline and is populated on exactly the packages with
            # credits left. Prefer it, fall back to the text field.
            expires = _parse_epoch_ms(item.get("DeductionEndTime")) or _parse_stamp(
                item.get("ExpiredTime")
            )
        if remaining is None:
            continue
        if remaining <= 0:
            continue
        # An already-expired package is not balance. The upstream keeps returning it,
        # and counting it would report credits the account can never spend — inflating
        # `live_remaining` and, worse, feeding the ordering a number that does not
        # correspond to anything spendable. A missing deadline is NOT treated as
        # expired: that would drop real credits on a parsing gap.
        if expires is not None and expires <= time.time():
            continue
        live_packages += 1
        total += remaining
        if expires and (soonest is None or expires < soonest):
            soonest = expires
        packages.append({
            "remaining": round(remaining, 2),
            "expires_at": expires,
            # The dashboard reads `expires_at_ms`/`remain`; the ranking reads
            # `expires_at`/`remaining`. Publishing both keeps the two from drifting
            # apart the way `nearest_expiry` already did.
            "expires_at_ms": int(expires * 1000) if expires else None,
            "remain": round(remaining, 2),
            # The name is what makes the list readable. Measured on a real CN
            # account (2026-11-27): 21 live packages carried only TWO distinct
            # names, one of them 20 times over —
            # 「CodeBuddy个人版国内运营裂变包」. Without a name the panel can only
            # draw 20 identical rows, which reads as a rendering bug; with it, they
            # collapse into one row carrying 20 packs.
            "name": str(item.get("PackageName") or "").strip(),
            # Which kind of pack this is, so aggregation never merges a monthly
            # subscription (refreshes on a cycle, so its deadline is the cycle end)
            # with a one-off gift (expires once, for good). Two packs can share a
            # display name and still differ here.
            "kind": str(item.get("SubProductCode") or ""),
        })
    return {
        "ok": True,
        "live_remaining": round(total, 2),
        "packages": live_packages,
        # Two spellings of one fact, because three call sites already read the text
        # form (`pool.summary`, `status_fields.pool_account_block`, the card) while the
        # ranking reads epoch. Publishing only `_at` left every consumer of the text
        # key reading None, which silently disabled the "spend expiring credits first"
        # rule and made the panel claim no expiry date at all.
        "nearest_expiry_at": soonest,
        "nearest_expiry": _stamp_text(soonest),
        "package_rows": packages,
        # One row per package NAME, which is what the panel draws. The raw rows stay
        # published above for anything that needs per-pack deadlines (the "spend the
        # soonest-expiring credits first" rule reads them); this list exists purely
        # so the operator sees 「运营裂变包 ×20 · 2000」 instead of 20 identical rows.
        "package_groups": _group_packages(packages),
        # Did we see every package the server said exists? `live_remaining` is only
        # trustworthy when this is True. False means the list came back short and
        # paging could not close the gap, so the number is a FLOOR, not the balance —
        # surfaced rather than swallowed so a partial sum is never mistaken for the
        # real one. None when the server did not declare a total at all.
        "complete": (
            None
            if declared_total is None
            else len(rows) >= declared_total
        ),
        "declared_packages": int(declared_total) if declared_total is not None else None,
        "rows_seen": len(rows),
    }


def _collect_all_pages(
    first_rows: list[Any],
    credential: dict,
    body: dict,
    declared_total: float,
) -> list[Any]:
    """Gather every package when the first response was short of `TotalCount`.

    Only reached if the endpoint starts honouring paging. Rows are deduplicated by
    identity because a server that pages inconsistently repeats rows across pages —
    summing repeats would double-count credits, which is a worse failure than
    under-reporting because it invents balance. Identity falls back through several
    keys since the measured shape uses `AccountId` but a future one may not.

    Bounded: paging stops once every declared row is in hand, when a page adds
    nothing new (a server ignoring `PageNumber` would otherwise loop forever on the
    same first page), or after a hard page cap. A shortfall that survives all of that
    is reported by the caller rather than silently passed off as the balance.
    """
    seen: set[str] = set()
    merged: list[Any] = []

    def _absorb(items: Any) -> int:
        added = 0
        for item in items or []:
            if not isinstance(item, dict):
                continue
            key = (
                item.get("AccountId")
                or item.get("PackageId")
                or item.get("Id")
                or f"{item.get('SubProductCode')}|{item.get('CreateTime')}|"
                f"{item.get('CapacityRemainPrecise')}"
            )
            key = str(key)
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)
            added += 1
        return added

    _absorb(first_rows)
    page = 2
    while len(merged) < declared_total and page <= _PAGE_HARD_CAP:
        try:
            status, raw = _request(
                _billing_base(credential) + CREDIT_RESOURCE_PATH,
                _base_headers(credential),
                method="POST",
                payload={**body, "PageNumber": page, "PageSize": int(declared_total)},
            )
        except Exception:  # noqa: BLE001 - a failed page ends the walk; earlier pages are kept
            break
        if status != 200:
            break
        document = _json(raw)
        try:
            block = document["data"]["Response"]["Data"]
        except (KeyError, TypeError):
            break
        if not _absorb(block.get("Accounts")):
            # Nothing new: the server is replaying a page it already sent, so further
            # pages will not help. Stop instead of spinning to the cap.
            break
        page += 1
    return merged


def _stamp_text(moment: float | None) -> str | None:
    """Epoch seconds as `%Y-%m-%d %H:%M:%S` — the shape the card and status parse.

    Local time, matching `_parse_stamp`'s inverse and the format the upstream itself
    sends, so a round-trip through these two functions is lossless to the second.
    """
    if moment is None:
        return None
    import datetime as _dt

    try:
        return _dt.datetime.fromtimestamp(float(moment)).strftime("%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError, OSError):
        return None


def _num(*values: Any) -> float | None:
    """First value that parses as a float; None if none do.

    Upstream sends the same quantity under several keys with mixed precision
    (`CapacityRemain` int, `CapacityRemainPrecise` float) and omits whichever
    does not apply to the package kind, so callers pass a preference order and
    take the first that is actually present.
    """
    for value in values:
        if value in (None, ""):
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def _parse_epoch_ms(value: Any) -> float | None:
    """Epoch MILLISECONDS (the shape `DeductionEndTime` uses) to epoch seconds.

    Guarded against a value that is already in seconds: 1e9-ish is a plausible
    epoch-second stamp (2001), 1e12-ish is the millisecond form, so anything
    under 1e11 is taken as seconds rather than dividing a valid date into 1970.
    """
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return number / 1000.0 if number >= 1e11 else number


def _parse_stamp(value: Any) -> float | None:
    """`2026-11-30 23:59:59` (or epoch-ish) to epoch seconds; None if unreadable."""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    import datetime as _dt

    for layout in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return _dt.datetime.strptime(text[:len(layout) + 2].strip(), layout).timestamp()
        except ValueError:
            continue
    return None


def credit_balances(*, refresh: bool = False, ttl: float = CREDITS_TTL) -> dict[str, Any]:
    """Per-account balances, bridge-free — the shape `bridge.credits()` answered.

    `bridge.credits()` never talked to the proxy either (it read the credential
    files and called the billing host itself), so this is not a behaviour change;
    it moves the code where it belongs and removes the last reason to import
    `bridge` on a read path.
    """
    import time as _time

    now = _time.time()
    cached = _credits_view_cache.get("payload")
    if not refresh and cached and now - float(_credits_view_cache.get("at") or 0) < ttl:
        return cached

    view = accounts_view()
    rows: list[dict[str, Any]] = []
    total = 0.0
    for entry in view.get("accounts") or []:
        account_id = str(entry.get("id") or "")
        credential = _credential_for(account_id)
        if credential is None:
            rows.append({**entry, "ok": False, "error": "无凭证"})
            continue
        snapshot = _balance_of(credential)
        if snapshot.get("ok"):
            total += float(snapshot.get("live_remaining") or 0)
        rows.append({**entry, **snapshot})
    rows.sort(key=lambda r: (not r.get("active"), -(r.get("live_remaining") or 0)))
    payload = {
        "ok": True,
        "accounts": rows,
        "total_remaining": round(total, 2),
        "at": int(now),
    }
    _credits_view_cache.update({"at": now, "payload": payload})
    return payload


def checkin_account(account_id: str) -> dict[str, Any]:
    """Check in ONE account by id, without the bridge.

    The pool's batch sign-in used `bridge.checkin_account`, which meant a whole
    batch needed a proxy process. `credentials.py` can mint a credential for any
    stored account, and `checkin()` already talks to the upstream endpoint, so the
    pair replaces the bridge call with the same result shape callers expect:
    ``{ok, ...}`` with a ``body`` carrying what the upstream said.
    """
    credential = _credential_for(account_id)
    if credential is None:
        return {"ok": False, "error": "无凭证"}
    result = checkin(credential)
    if not result.get("ok"):
        return result
    return {**result, "body": {k: v for k, v in result.items() if k != "ok"}}


def activate_account(account_id: str) -> dict[str, Any]:
    """Select an account in our own store; the bridge is told only if it is up.

    Switching used to be a bridge call. It is really a pointer in the credential
    store, which `credentials.set_active` already writes, so this works with no
    proxy running — and still mirrors to the bridge when one happens to be alive,
    because that process keeps its own notion of the active account.
    """
    direct = False
    try:
        import credentials  # noqa: PLC0415 - lazy

        direct = credentials.set_active(account_id)
    except Exception:  # noqa: BLE001 - a store failure must not crash the switch
        direct = False
    if direct:
        # Drop the balance cache so the next read reflects the new active account.
        try:

            _credits_view_cache.update({"at": 0.0, "payload": None})
        except Exception:  # noqa: BLE001 - cache invalidation is best-effort
            pass
        # There is no bridge to mirror the switch into: the store is the only
        # place an account lives now, so nothing else has to agree with it.
        return {"ok": True, "direct": True}
    # The store refused or is empty. There used to be a `bridge` fallback here;
    # the bridge module no longer exists, and the reference itself raised
    # UnboundLocalError before it could even fail cleanly. An honest answer is
    # the only one left: no store, no account to switch to.
    return {"ok": False, "error": "没有可切换的账号：账号池为空"}


def checkin(credential: dict[str, Any] | None = None) -> dict[str, Any]:
    """执行今天的签到，并用状态端点**确认**，而不是相信 POST 的 200。

    上游对"今天已经签过"同样回 200，所以 `checked` 只能来自重新读取的状态；
    这也是桥接那条注释的意思：成功的 POST 必须由状态端点确认。
    """
    cred = credential or active_credential()
    if cred is None:
        return {"ok": False, "error": "没有可用的账号凭证"}
    url = _billing_base(cred) + CHECKIN_PATH
    status, raw = _request(url, _base_headers(cred), method="POST", payload={})
    if status != 200:
        # "今天已签到" 是幂等成功，不是失败：上游回 400 + code 10001，措辞是
        # `今天已签到，请明天再来`。把它报成失败会让每天的第一次调用看起来像坏了。
        already = "已签到" in raw or '"code":10001' in raw.replace(" ", "")
        if already:
            confirmed = checkin_status(cred)
            if confirmed.get("today_checked_in"):
                return {
                    "ok": True,
                    "checked": True,
                    "already": True,
                    "status": status,
                    **{key: value for key, value in confirmed.items() if key != "ok"},
                }
        return {"ok": False, "error": f"HTTP {status}", "status": status, "raw": raw[:200]}
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    confirmed = checkin_status(cred)
    checked = bool(confirmed.get("today_checked_in"))
    return {
        "ok": True,
        "checked": checked,
        "status": status,
        **{key: value for key, value in confirmed.items() if key != "ok"},
        **data,
    }


def _native_image_default(model_id: str, raw: dict[str, Any]) -> bool:
    try:
        import native_modality

        platform = bool(raw.get("supportsImages")) and not raw.get("disabledMultimodal")
        return native_modality.image_default_for(model_id, platform)
    except Exception:  # noqa: BLE001 - 表缺失时退回平台判断
        return bool(raw.get("supportsImages"))


#: The gateway's own "this model is not connected" code. Measured on the CN
#: config's placeholder rows: `11102 model [default-1.2] service info not found`,
#: whose `displayMsg.zh` is 「当前模型不可用，请切换模型」.
CODE_MODEL_NOT_WIRED = 11102


def _cli_roster_ids(data: dict[str, Any]) -> list[str]:
    """The ids the CLI channel actually serves, in the app's own order.

    `/v3/config` ships TWO different model lists, and which one you get depends on
    the `User-Agent` you ask with:

    * `data["models"]` — the full App-channel catalog (~58 rows CN). This is what
      the desktop app's *model screen* is built from, and it includes rows the CLI
      cannot serve: internal autocomplete endpoints, image/video endpoints, router
      slots, retired chat models.
    * `data["agents"][name=="cli"]["models"]` — the CLI agent's own roster, 17 ids
      CN. Short, and every entry is one the CLI channel can actually run and bill.

    This plugin's chat requests go out on the CLI channel, so the second list is
    the only one that is both reachable and priced. Reading `data["models"]` and
    trying to *subtract* the unreachable rows is what this function replaces: that
    approach needed a hand-maintained deny-list (and got 37 models where the app
    showed 16), because "which of these 58 can the CLI serve" is exactly the
    question `agents.cli.models` already answers.

    Order is preserved deliberately — it is the app's own picker order, so a
    screenshot diffs cleanly against the list.
    """
    agents = data.get("agents")
    if not isinstance(agents, list):
        return []
    for agent in agents:
        if not isinstance(agent, dict) or agent.get("name") != CLI_AGENT_NAME:
            continue
        roster = agent.get("models")
        if not isinstance(roster, list):
            return []
        return [str(m) for m in roster if m]
    return []


def _is_router_slot(model_id: str) -> bool:
    """Whether this id is a dispatch slot rather than a model.

    `auto` decides which model to use at request time; it carries no `credits` of
    its own and resolves to whatever the router picks, so offering it means
    offering "let WorkBuddy choose" priced at an unknown number. Upstream's own
    CLI roster lists it first, which is why it has to be removed explicitly
    rather than filtered by shape: it is a well-formed string in a well-formed
    list, just not a model.
    """
    return model_id.strip().lower() in ROUTER_MODEL_IDS


#: The one agent whose roster this plugin serves. `agents` in `/v3/config` holds
#: task agents; `cli` is the one the chat channel runs as.
CLI_AGENT_NAME = "cli"

#: Ids that are routing decisions, not models. See `_is_router_slot`.
ROUTER_MODEL_IDS = frozenset({"auto", "default-model"})


def _is_excluded_model(raw: dict[str, Any]) -> bool:
    """Rows this plugin does not offer.

    Two independent rules, both about the row's own shape:

    * Not in the CLI agent's roster — see `_cli_roster_ids`. The roster travels on
      the document, so this needs the caller's roster; when none is supplied the
      check passes and only the router rule applies.
    * A router slot — see `_is_router_slot`.

    Matched on id, never on display name: upstream renames labels freely, and two
    Hy4 flash rows share the exact display name `Hy4 flash` while being different
    ids with different prices (`hy4flash-free` x0.00, `hy4flash` x0.03). Id is the
    only key that stays unambiguous.

    A `custom-local:*` row is never filtered here: a locally registered model
    (`~/.workbuddy/models.json`) does not come from upstream's roster at all, so
    the CLI roster has no business judging it.
    """
    model_id = str(raw.get("id") or "").strip()
    if not model_id:
        return False
    if model_id.lower().startswith("custom-local:"):
        return False
    return _is_router_slot(model_id)


def _says_model_unavailable(raw: dict[str, Any]) -> bool:
    """Whether this roster row is a placeholder the gateway cannot actually serve.

    Judged on the row's own shape, never on its id or display name — the CN config
    publishes `Claude-3.7-Sonnet` / `Claude-4.0-Sonnet` under the ids
    `default-1.1` / `default-1.2`, and hardcoding either name would go stale the
    moment upstream renames them.

    A servable row carries a price (`credits`) or a `reasoning` block or an
    explicit `contextWindow`; the two placeholder rows carry none of the three.
    But that shape alone is NOT enough to call a row dead — the CN config also
    publishes 18 rows with no price and no reasoning block that are perfectly
    alive: `codewise-*` completion engines, `hunyuan-image-alpha*`, and the video
    models (`kling-video-v3`, `minimax-video-h3`), which have no multiplier
    because they bill per generation, not per token. Hiding those would be a
    worse bug than showing the two dead ones.

    What separates the placeholders from all 18 is a self-contradiction inside the
    row: they declare `supportsReasoning: true` / `onlyReasoning: true` and then
    ship no `reasoning` block, so nothing says which tiers they accept. That is a
    row whose configuration is incomplete, and it is the exact condition the
    gateway answers `11102 service info not found` for. The 18 live rows declare
    no reasoning capability at all and contradict nothing.
    """
    if not isinstance(raw, dict):
        return False
    if str(raw.get("credits") or "").strip():
        return False
    if isinstance(raw.get("reasoning"), dict) and raw["reasoning"]:
        return False
    if isinstance(raw.get("contextWindow"), dict) and raw["contextWindow"]:
        return False
    # No price, no reasoning block, no context window — now separate the two
    # dead placeholders from the 18 live non-token-billed rows.
    claims_reasoning = bool(raw.get("supportsReasoning")) or bool(raw.get("onlyReasoning"))
    return claims_reasoning


def roster(refresh: bool = False, region: str | None = None) -> dict[str, Any]:
    """Models as the APP sees them: 58 of them, each with multiplier and badges.

    The bridge's `/v1/models` answers the CLI channel's roster, which is a
    strict subset — no `auto`, no promotions, no `credits`. This is the document
    that carries all three, so the card and the CLI both read it here.
    """
    document = config_document(refresh=refresh, region=region)
    if not document.get("ok"):
        return {"ok": False, "error": document.get("error"), "region": region or "cn"}
    data = document["data"]
    moment = _now()
    promo_views = promotions(now=moment, refresh=False, region=region)
    by_model: dict[str, list[dict[str, Any]]] = {}
    for view in promo_views:
        if not view["active"]:
            continue
        for model_id in view["model_ids"]:
            by_model.setdefault(model_id, []).append({"label": view["label"], "color": view["color"]})
    tier_by_model: dict[str, dict[str, Any]] = {}
    for tier in data.get("modelTiers") or []:
        if not isinstance(tier, dict):
            continue
        view = _tier_view(tier)
        if view is None:
            continue
        for model_id in view["model_ids"]:
            tier_by_model[model_id] = {"label": view["label"], "hover": view["hover"]}
    # Walk the CLI agent's roster, not `data["models"]`. The order is the app's
    # own, and the membership is already exactly "what this channel can serve" —
    # see `_cli_roster_ids` for why reading the full App catalog and subtracting
    # rows was the wrong model. Rows are looked up in `data["models"]` because that
    # is where the details (credits, context, reasoning) live; a roster id with no
    # detail row cannot be priced and is skipped rather than emitted half-blank.
    raw_by_id: dict[str, dict[str, Any]] = {}
    for raw in data.get("models") or []:
        if isinstance(raw, dict) and raw.get("id"):
            raw_by_id[str(raw["id"])] = raw
    roster_ids = _cli_roster_ids(data)
    if not roster_ids:
        # No `agents` block: fall back to the full catalog and let the per-row
        # rules decide. A degraded list beats an empty picker, but say so — an
        # empty roster here would otherwise look like "the app serves nothing".
        roster_ids = list(raw_by_id)
    models = []
    seen: set[str] = set()
    for model_id in roster_ids:
        raw = raw_by_id.get(model_id)
        # In the CLI roster but with no detail row: nothing to price it from.
        if raw is None:
            continue
        # Upstream's own "this row is switched off" flag. `parseUpstreamModel`
        # in the reference implementation reads it FIRST and returns nothing,
        # before any other field is consulted — so a disabled row is not a
        # degraded row, it is not a row. Today `wb-lite` is the only one and the
        # zero-window rule happens to drop it too (it declares no window), but
        # relying on that coincidence means the day a disabled row does declare
        # a window it silently re-enters the picker. This is the rule, not the
        # accident.
        if raw.get("disabled") is True:
            continue
        # A row with a zero window is unusable and upstream sends these while a
        # model is being rolled out or retired: `maxInputTokens` / `maxOutputTokens`
        # of 0 means "no window declared", and offering it means a request that
        # either fails or silently truncates. Skip it. (`or 0` because the field
        # can be absent entirely, which is the same condition.)
        if not (raw.get("maxInputTokens") or 0) or not (raw.get("maxOutputTokens") or 0):
            continue
        # The CN config lists two `Claude-*-Sonnet` rows under placeholder ids
        # (`default-1.1` / `default-1.2`) that are NOT wired to anything: no
        # `credits`, no `reasoning` block, no `contextWindow`, and calling one
        # answers `11102 model [default-1.2] service info not found` (「当前模型不可用，
        # 请切换模型」). They are dropped here rather than marked, because a row the
        # gateway cannot serve is not a choice worth offering anywhere: not in the
        # model screen, not in the picker, not in the provider's list.
        if _says_model_unavailable(raw):
            continue
        # Router slots (`auto`, `default-model`) are dispatch decisions, not
        # models — see `_is_router_slot`.
        if _is_excluded_model(raw):
            continue
        seen.add(model_id)
        models.append(_row_of(raw, by_model, tier_by_model))

    # Keep what the user already turned on, even if it left the roster.
    #
    # `/v3/config` degrades: asked without the client User-Agent it answers
    # `{"agents": null, "models": null}` (measured), and a roster refresh landing
    # in that window would otherwise take every model the user had enabled out of
    # the picker — mid-session, with no message. The snapshot written by the last
    # good refresh is the record of what those models are, so a kept id is
    # rebuilt from it rather than emitted as a bare id with no window or price.
    #
    # Appended after the roster, in the order they were enabled, so the app's own
    # ordering stays intact for the models that ARE in the roster.
    for raw in _kept_rows(seen):
        models.append(_row_of(raw, by_model, tier_by_model))

    return {
        "ok": True,
        "host": document.get("host"),
        "cached": document.get("cached", False),
        "models": models,
        "promotions": promo_views,
        "count": len(models),
    }


def _kept_rows(already_offered: set[str]) -> list[dict[str, Any]]:
    """Roster-shaped rows for enabled models absent from the current roster.

    Reads the last-good catalog snapshot (`catalog.cache_path`) and returns only
    the entries the user has ticked on and the roster did not just serve. Returns
    `[]` on any failure: losing the safety net must never take the roster down
    with it — the roster is the primary answer, this is a supplement.
    """
    try:
        import catalog
        import model_settings

        enabled = model_settings.load("cn")
        if not isinstance(enabled, dict) or not enabled:
            return []
        wanted = [
            model_id for model_id, view in enabled.items()
            if isinstance(view, dict) and view.get("enabled") is True
            and model_id not in already_offered
        ]
        if not wanted:
            return []
        snapshot = catalog.load(region="cn")
        if not isinstance(snapshot, dict):
            return []
    except Exception:  # noqa: BLE001 - the supplement must never break the roster
        return []

    rows: list[dict[str, Any]] = []
    for model_id in wanted:
        # Skip router slots here too. A tick on `auto` predates the rule that
        # removed it, and resurrecting it through the keep path would be the exact
        # bug the rule exists to prevent.
        if _is_router_slot(model_id):
            continue
        meta = snapshot.get(model_id)
        if not isinstance(meta, dict):
            continue
        rows.append({
            # The snapshot speaks camelCase (`catalog._FIELDS`), so the fields
            # `_row_of` reads are spelled the way the snapshot stores them.
            "id": model_id,
            "name": meta.get("name") or model_id,
            "vendor": meta.get("vendor") or "",
            "maxInputTokens": meta.get("maxInputTokens") or 0,
            "maxOutputTokens": meta.get("maxOutputTokens") or 0,
            "credits": meta.get("credits") or "",
            "supportsImages": meta.get("supportsImages"),
            "supportsReasoning": meta.get("supportsReasoning"),
            "onlyReasoning": meta.get("onlyReasoning"),
            "effort": meta.get("effort") or "",
            "isDefault": meta.get("isDefault"),
            "tags": meta.get("tags") or [],
            "kept": True,
        })
    return rows


# ------------------------------------------------------------------- benefits


def benefits(refresh: bool = False) -> dict[str, Any]:
    """Campaigns each account can still claim, per the gateway's own verdict.

    Two read-only endpoints per account, cached {@link BENEFIT_TTL_SECONDS}:
    claim state only changes when the user acts elsewhere. A 404 means the
    campaign does not exist for this region — not an error worth showing.
    """
    import time

    now = time.time()
    if not refresh and _benefit_cache["value"] is not None and now - _benefit_cache["at"] < BENEFIT_TTL_SECONDS:
        return {**_benefit_cache["value"], "cached": True}
    accounts = accounts_view()
    if not accounts.get("ok"):
        return {"ok": False, "error": accounts.get("error") or "账号池不可读"}
    rows = []
    for row in accounts.get("accounts") or []:
        credential = _credential_for(row.get("id") or "")
        if credential is None:
            rows.append({"id": row.get("id"), "nickname": row.get("nickname"), "items": [], "error": "无凭证"})
            continue
        items = []
        for kind, path in (
            ("compensation", "/billing/meter/compensation-status"),
            ("gift", "/billing/meter/check-gift-claimed"),
        ):
            status, raw = _request(_billing_base(credential) + path, _base_headers(credential))
            if status == 404:
                continue
            document = _json(raw)
            view = _benefit_of(kind, document if isinstance(document, dict) else None)
            if view is not None:
                items.append(view)
        rows.append({
            "id": row.get("id"),
            "nickname": row.get("nickname"),
            "active": bool(row.get("active")),
            "items": items,
        })
    value = {"ok": True, "accounts": rows, "cached": False}
    _benefit_cache.update({"at": now, "value": value})
    return value


def _credential_for(account_id: str) -> dict[str, Any] | None:
    """A stored account's credential, by whichever id spelling the caller has.

    Two id systems coexist and must not be confused:

    * ``credentials.load()`` keys accounts by **Uin** (`100000000001`), because
      that is what the billing and chat APIs take as `X-User-Id`.
    * the bridge's account files are named by **hash** (`acct_3e8ec9b9…`).

    Callers hand us the first (from `accounts_view`), while this used to scan the
    second, so every per-account lookup silently returned None — balances showed
    as `None` for all four accounts even though the store was fine. Look in our
    own store first (that is the id we are given) and keep the file scan as a
    fallback for an account that only exists on the bridge side.
    """
    if not account_id:
        return active_credential()

    try:
        import credentials  # noqa: PLC0415 - lazy

        for entry in credentials.load():
            if str(entry.get("id") or "") != account_id:
                continue
            auth = entry.get("auth") or {}
            token = str(auth.get("accessToken") or "").strip()
            if not token:
                return None
            return {
                "id": account_id,
                "nickname": entry.get("nickname") or "",
                "uid": entry.get("uid") or "",
                "domain": entry.get("backend") or "domestic",
                "token": token,
            }
    except Exception:  # noqa: BLE001 - fall through to the file scan
        pass

    for candidate_id, _path, data in local_store.account_records():  # noqa: SLF001
        if candidate_id != account_id:
            continue
        token = ((data.get("auth") or {}).get("accessToken") or "").strip()
        if not token:
            return None
        account = data.get("account") or {}
        return {
            "id": account_id,
            "nickname": account.get("nickname") or "",
            "uid": account.get("uid") or "",
            "domain": data.get("backend") or "domestic",
            "token": token,
        }
    return None


def _benefit_of(kind: str, document: dict[str, Any] | None) -> dict[str, Any] | None:
    """One campaign, resolved the way the card needs it.

    Upstream nests the payload two levels deep and names the fields
    inconsistently between campaigns, so every read is a lookup across the
    spellings actually observed.
    """
    if not document:
        return None
    payload = document.get("data")
    if isinstance(payload, dict):
        payload = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(payload, dict):
        return None

    def pick(*names: str) -> Any:
        for name in names:
            if name in payload and payload[name] is not None:
                return payload[name]
        return None

    credit = pick("creditNum", "credits", "credit", "amount")
    try:
        credit_num = float(credit) if credit is not None else 0.0
    except (TypeError, ValueError):
        credit_num = 0.0
    claimed = bool(pick("claimed", "isClaimed", "hasClaimed"))
    active = pick("active", "isActive", "enabled")
    active = True if active is None else bool(active)
    ends = pick("endTime", "endsAt", "end_time")
    ends_at_ms = None
    if isinstance(ends, str) and ends:
        for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                moment = _dt.datetime.strptime(ends[:19], pattern)
                ends_at_ms = int(moment.replace(tzinfo=_dt.timezone(_dt.timedelta(hours=8))).timestamp() * 1000)
                break
            except ValueError:
                continue
    state = "claimed" if claimed else ("claimable" if active else "expired")
    days_left = None
    if ends_at_ms is not None:
        days_left = max(0, -(-(ends_at_ms - int(_now().timestamp() * 1000)) // 86_400_000))
    return {
        "kind": kind,
        "title": "模型服务异常补偿" if kind == "compensation" else "新人首月赠送",
        "state": state,
        "credits": credit_num,
        "ends_at": ends if isinstance(ends, str) else None,
        "days_left": days_left,
        "urgent": state == "claimable" and days_left is not None and days_left <= 3,
    }


def claim_benefit(kind: str) -> dict[str, Any]:
    """Claim one campaign on the active account. The only write in this module."""
    credential = active_credential()
    if credential is None:
        return {"ok": False, "error": "没有可用的账号凭证"}
    path = {
        "compensation": "/billing/meter/claim-compensation",
        "gift": "/billing/meter/claim-gift",
    }.get(kind)
    if path is None:
        return {"ok": False, "error": f"未知的活动类型：{kind}"}
    status, raw = _request(_billing_base(credential) + path, _base_headers(credential), method="POST", payload={})
    document = _json(raw)
    _benefit_cache["at"] = 0.0
    _credits_view_cache["at"] = 0.0  # claiming changes the balance
    code = None
    if isinstance(document, dict):
        code = document.get("code")
    ok = status == 200 and (code in (None, 0))
    return {
        "ok": ok,
        "status": status,
        "code": code,
        "message": (document or {}).get("msg") if isinstance(document, dict) else str(raw)[:200],
    }


# --------------------------------------------------------------------- probe


#: One pattern for both languages, with an OPTIONAL offset that may carry minutes.
#:
#: Two separate patterns had two separate bugs: the Chinese one required `UTC` and
#: took only `[+-]\d{1,2}`, so `UTC+5:30` parsed as `+05:00` — half an hour wrong,
#: which on a countdown is worse than saying nothing. The English one took no
#: offset at all and then hardcoded `+08:00`, inventing a timezone the upstream
#: never stated. A single pattern with an optional `(?:UTC|GMT)?([+-]H[:MM]?)?`
#: cannot drift from itself, and when no offset is present the answer is "unknown"
#: rather than a guess.
_RESET_STAMP = re.compile(
    r"(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})"
    r"(?:\s*(?:UTC|GMT)?\s*([+-]\d{1,2})(?::?(\d{2}))?)?",
    re.U | re.I,
)
#: A refusal that names a time is usually phrased one of these ways; matched first
#: so a bare timestamp elsewhere in the body is not mistaken for a reset time.
_RESET_LEAD = re.compile(
    r"(?:将在?\s*|(?:reset|resets|refresh|refreshes)\s+(?:at|on)\s+)",
    re.U | re.I,
)


def parse_retry_after(value: str | None) -> int | None:
    """RFC 9110 `Retry-After` in seconds from now, or None.

    Two legal forms, both handled: delay-seconds (`120`) and an HTTP-date
    (`Wed, 21 Oct 2026 07:28:00 GMT`). The header is authoritative when present —
    it is the server saying exactly when — so it is checked before the body text.

    Zero or a negative delay means "retry now" and is reported as None rather than
    0: a caller that renders `0s` as a countdown shows something that already
    passed, and "no stated wait" is the honest answer.
    """
    text = str(value or "").strip()
    if not text:
        return None
    if text.isdigit() or (text.startswith("-") and text[1:].isdigit()):
        try:
            seconds = int(text)
        except ValueError:
            return None
        return seconds if seconds > 0 else None
    # HTTP-date. `email.utils` parses every format RFC 9110 allows; doing it by
    # hand is how the obsolete formats get missed.
    try:
        import email.utils as _eu

        parsed = _eu.parsedate_to_datetime(text)
        if parsed is None:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=_dt.timezone.utc)
        delta = (parsed - _dt.datetime.now(_dt.timezone.utc)).total_seconds()
    except Exception:  # noqa: BLE001 - an unparsable header is simply no header
        return None
    return int(delta) if delta > 0 else None


def parse_reset_time(text: str) -> str | None:
    """The reset time an upstream refusal names in its BODY, as ISO-8601.

    The 429 carries no `Retry-After` and no `X-RateLimit-*`; the time is inside
    the message: `… 将在 2026-09-30 02:30:30 UTC+8 重置 …`. The declared offset is
    honoured rather than the host clock, because a card that renders a countdown
    in the wrong zone is worse than no countdown.

    When the body names a time but NO offset, this returns None rather than
    assuming one: `+08:00` was previously hardcoded here, which silently relabelled
    every English refusal as China time.

    Returns None when the body states no time. Callers must render that as
    "upstream did not say" — never invent one.
    """
    if not text:
        return None
    lead = _RESET_LEAD.search(text)
    if lead is not None:
        # The usual shape: "will reset at <stamp>". Search forward from the phrase
        # so a timestamp in an unrelated part of the body is not picked up.
        match = _RESET_STAMP.search(text, lead.start())
    else:
        # The other shape puts the stamp first and the verb after it
        # ("2026-11-22 20:00:00 UTC+8 重置"), so a forward-only search misses it.
        # Accept a stamp only when a reset verb FOLLOWS it, which keeps an
        # unrelated date (a plan start, a log line) out of the answer.
        match = None
        for candidate in _RESET_STAMP.finditer(text):
            tail = text[candidate.end():candidate.end() + 12]
            if re.search(r"重\s*置|resets?\b|refreshes?\b", tail, re.U | re.I):
                match = candidate
                break
    if not match:
        return None
    date, clock, hours, minutes = match.groups()
    if hours is None:
        # No offset stated: the instant is unknown, so do not fabricate a zone.
        return None
    try:
        delta = _dt.timedelta(hours=int(hours), minutes=int(minutes or 0))
        if hours.strip().startswith("-"):
            # `-5:30` must be -(5h + 30m), not -5h + 30m.
            delta = -(_dt.timedelta(hours=abs(int(hours)), minutes=int(minutes or 0)))
        moment = _dt.datetime.strptime(f"{date} {clock}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return moment.replace(tzinfo=_dt.timezone(delta)).isoformat()


def _code_of(document: Any) -> int | None:
    if isinstance(document, dict):
        for key in ("code", "errorCode", "errCode"):
            value = document.get(key)
            if isinstance(value, int):
                return value
            if isinstance(value, str) and value.isdigit():
                return int(value)
        error = document.get("error")
        if isinstance(error, dict):
            value = error.get("code")
            if isinstance(value, int):
                return value
    return None


#: The two sentences the upstream uses for the account-restriction member of the
#: `11140` family (issue #127). Kept as a closed list: the previous version matched the
#: bare word `restricted` anywhere in the body and the Chinese `异常`, so an ordinary
#: 500 saying 「服务异常」 — or a 403 saying `rate restricted` — was reported as "this
#: account is risk-controlled" and the pool benched a healthy credential.
ACCOUNT_RESTRICTED_MARKERS = ("账号存在异常行为", "restricted due to unusual activity")


def _verdict_text(document: Any, text: str) -> str:
    """The sentences an account verdict can be stated in: display fields, then `msg`.

    Read from the DECODED fields rather than the raw bytes: an upstream that escapes
    non-ASCII as `\\uXXXX` would never match the Chinese marker in the raw body.
    """
    if isinstance(document, dict):
        parts: list[str] = []
        for key in ("displayMsg", "displayTips", "msg"):
            value = document.get(key)
            if isinstance(value, str):
                parts.append(value)
            elif isinstance(value, dict):
                for language in ("zh", "en"):
                    picked = value.get(language)
                    if isinstance(picked, str):
                        parts.append(picked)
        if parts:
            return " ".join(parts)
    return text or ""


def _says_account_restricted(document: Any, text: str) -> bool:
    """The `11140` restriction member: BOTH the code and the wording must hold.

    Upstream requires the pair for the same reason it requires it on the `11128`
    family — a bare sentence can appear in any body. This verdict is the heaviest
    one there is: a restricted account is benched with no cooldown, so a 402 or a
    500 that merely quotes the phrase would take a healthy credential out of the
    pool for a condition about the wallet or the platform.
    """
    if _code_of(document) != CODE_POLICY:
        return False
    haystack = _verdict_text(document, text).lower()
    return any(marker.lower() in haystack for marker in ACCOUNT_RESTRICTED_MARKERS)


def _outcome_of(status: int, body: str) -> tuple[str, str]:
    """Map one refusal to the outcome the card shows, and a short reason.

    Order follows upstream's `outcomeOfFailure`, which is built on
    `classifyUpstreamError` — a probe and a real request must never disagree about
    what the same answer means.
    """
    document = _json(body)
    code = _code_of(document)
    text = body or ""
    if status == 200:
        return "ok", ""
    if status == 401 or status == 403:
        # Only two business answers survive a 401/403 with their own identity; every
        # other body here is the edge page that means "sign in again". Upstream
        # splits the same two, so a JSON content refusal does not get re-auth advice
        # that cannot help it.
        if _says_account_restricted(document, text):
            return "account-restricted", "账号被风控限制"
        if code == CODE_POLICY:
            return "policy-rejected", "内容策略拒绝（11140）"
        return "credential-rejected", "凭证被拒绝，可能需要重新登录"
    if code == CODE_RATE_LIMIT or status == 429:
        return "rate-limited", "被限流"
    if code == CODE_MODEL_BUSY:
        return "model-busy", "模型满载（所有账号都忙，不是本账号的问题）"
    if code == CODE_CONTEXT_TOO_LONG:
        # Not a credential problem and not a reason to wait: the request is simply
        # bigger than the window. `needs_wait()` must not bench the account for it.
        return "context-too-long", "上下文超出模型上限（11115）"
    if code == CODE_CHANNEL:
        return "channel-rejected", "被网关渠道校验拦截（11128）"
    if code == CODE_POLICY:
        # The `11140` family has two members sharing one `msg`; only the restriction
        # wording tells them apart. Split BEFORE the policy answer, because the two
        # need opposite advice: switching accounts is the only useful move for a
        # restricted account, while a content refusal is about the request and must
        # not teach the pool that the credential is unusable.
        if _says_account_restricted(document, text):
            return "account-restricted", "账号被风控限制"
        return "policy-rejected", "内容策略拒绝（11140）"
    if code == CODE_OUT_OF_CREDIT:
        return "out-of-credit", "额度用尽（14018）"
    if code in (CODE_TOOL_SCHEMA, CODE_TOOL_PARAMS):
        return "failed", f"工具定义/参数被拒（{code}）"
    if status == 404:
        return "not-found", "模型不存在"
    return "failed", f"HTTP {status}"


#: A speed measurement asks for a fixed, easily counted answer.
_TPS_SYSTEM = "You are a throughput test. Reply with exactly the number asked for, nothing else."
TPS_MAX_TOKENS = 256
TPS_INPUT_TOKENS = 35


def measure_tps(model_id: str, *, credential: dict[str, Any] | None = None,
                sample: str | None = None) -> dict[str, Any]:
    """Measure this model's real output speed, on demand.

    Upstream's `WORKBUDDY_TPS_PATH` sends a tiny request (~35 input tokens, output
    capped at 256) and times it. That is different from the `bps` in `/usage`,
    which is history from past traffic: a model whose *past* requests were short
    looks fast there, while this answers "how fast is it right now".

    Two numbers are reported because they answer different questions:

    * `tokens_per_second` — steady-state speed, output tokens over the streaming
      window (first byte to last). This is what a user waits through for a long
      answer.
    * `time_to_first_token_ms` — latency. A model with high throughput and a slow
      first token still feels sluggish.

    The token count comes from the upstream's own `usage` block when it sends one,
    and otherwise from the streamed text length, which is stated so a caller can
    tell a measured number from an estimated one.
    """
    chosen = credential or active_credential()
    if chosen is None:
        return {"ok": False, "error": "没有可用的账号凭证"}

    prompt = sample or "Count from 1 to 40 in one line, space separated."
    payload = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": _TPS_SYSTEM},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": TPS_MAX_TOKENS,
        "stream": True,
    }
    headers = _base_headers(chosen)
    headers["User-Agent"] = CLI_UA
    headers.update(_conversation_headers())

    started = time.monotonic()
    first_byte_at: float | None = None
    text_parts: list[str] = []
    usage_tokens: int | None = None
    status, raw = 0, ""
    try:
        url = _chat_base(chosen) + CHAT_PATH
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=120.0) as response:
            status = response.status
            for line in response:
                if first_byte_at is None:
                    first_byte_at = time.monotonic()
                chunk = line.decode("utf-8", "replace").strip()
                if not chunk.startswith("data:"):
                    continue
                data = chunk[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    parsed = json.loads(data)
                except ValueError:
                    continue
                for choice in parsed.get("choices") or []:
                    delta = (choice.get("delta") or {}).get("content")
                    if delta:
                        text_parts.append(delta)
                usage = parsed.get("usage")
                if isinstance(usage, dict) and usage.get("completion_tokens"):
                    usage_tokens = int(usage["completion_tokens"])
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read(400).decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001 - a speed test must not raise
        return {"ok": False, "model": model_id, "error": f"{type(exc).__name__}: {exc}"[:200]}

    finished = time.monotonic()
    text = "".join(text_parts)
    if status != 200:
        return {"ok": False, "model": model_id, "status": status,
                "error": (raw or "upstream refused")[:200]}

    # Prefer the upstream's own count; fall back to the streamed text, and say so.
    estimated = usage_tokens is None
    tokens = usage_tokens if usage_tokens is not None else max(1, len(text) // 4)
    window = (finished - first_byte_at) if first_byte_at is not None else (finished - started)
    # A zero window is not "0 tokens per second" and not an error: it means the
    # whole reply arrived inside one clock tick, so the *rate* is unmeasurable while
    # every other number here is still true. The caller gets `None` for the rate and
    # the raw counts, rather than a 0.0 that reads as a measured standstill.
    tps = (tokens / window) if window > 0 else None
    return {
        "ok": True,
        "model": model_id,
        "tokens": tokens,
        "tokens_estimated": estimated,
        "elapsed_ms": int((finished - started) * 1000),
        "time_to_first_token_ms": (int((first_byte_at - started) * 1000)
                                   if first_byte_at is not None else None),
        "tokens_per_second": round(tps, 1) if tps is not None else None,
        "rate_unmeasurable": tps is None,
        "sample_chars": len(text),
    }


def probe(model_id: str, input_tokens: int = DEFAULT_PROBE_INPUT_TOKENS, *,
          credential: dict[str, Any] | None = None) -> dict[str, Any]:
    """Ask the real question: can this model serve a request THIS big, right now?

    Sends one real chat request of the requested size (default 25k input
    tokens, the size the upstream's volume-based limiter starts refusing
    around) and reports the outcome plus the reset time when the upstream
    named one. Costs credits, which is why nothing calls it on a schedule.
    """
    chosen = credential or active_credential()
    if chosen is None:
        return {"ok": False, "error": "没有可用的账号凭证"}
    credential = chosen
    if input_tokens not in PROBE_INPUT_TOKEN_CHOICES:
        input_tokens = DEFAULT_PROBE_INPUT_TOKENS
    target_chars = int(input_tokens * _CHARS_PER_TOKEN)
    filler = _PROBE_FILLER * (target_chars // len(_PROBE_FILLER) + 1)
    payload = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": _PROBE_SYSTEM},
            {"role": "user", "content": f"{filler}Reply with a single word."},
        ],
        "max_tokens": _PROBE_MAX_TOKENS,
        # The upstream refuses non-streaming chat outright (business code
        # 11101, "Non-stream chat request is currently not supported"), so the
        # probe streams like every real request does.
        "stream": True,
    }
    headers = _base_headers(credential)
    headers["User-Agent"] = CLI_UA
    headers.update(_conversation_headers())
    started = _dt.datetime.now()
    status, raw, response_headers = request_with_headers(
        _chat_base(credential) + CHAT_PATH, headers,
        method="POST", payload=payload, timeout=120.0)
    elapsed_ms = int((_dt.datetime.now() - started).total_seconds() * 1000)
    outcome, reason = _outcome_of(status, raw)
    # Redact before this leaves the process: `reason` is upstream prose and can carry a
    # JWT-shaped value or a `refresh_token=` query fragment straight into the panel and the log.
    # 300 characters, matching upstream's cap.
    if reason:
        try:
            import shim as _shim

            reason = _shim.safe_message(reason, limit=300)
        except Exception:  # noqa: BLE001 - a redaction failure must not fail the probe
            pass

    # The header outranks the body: `Retry-After` is the server stating exactly when
    # a retry works, while the body is prose that has to be parsed. Both are
    # reported so a caller can tell a stated wait from an inferred one.
    waits = outcome in ("rate-limited", "model-busy", "out-of-credit")
    header_wait = parse_retry_after(response_headers.get("retry-after")) if waits else None
    body_wait = parse_reset_time(raw) if waits else None
    retry_in_seconds = header_wait
    if retry_in_seconds is None and body_wait:
        try:
            moment = _dt.datetime.fromisoformat(body_wait)
            delta = (moment - _dt.datetime.now(moment.tzinfo)).total_seconds()
            retry_in_seconds = int(delta) if delta > 0 else None
        except ValueError:
            retry_in_seconds = None
    return {
        "ok": outcome == "ok",
        "model": model_id,
        "outcome": outcome,
        "reason": reason,
        "status": status,
        "input_tokens": input_tokens,
        "elapsed_ms": elapsed_ms,
        "retry_at": body_wait,
        "retry_in_seconds": retry_in_seconds,
        # Where the wait came from, so a card can say "upstream said" versus
        # "derived from its message".
        "retry_source": ("header" if header_wait is not None
                         else ("body" if retry_in_seconds is not None else None)),
        "body": None if outcome == "ok" else raw[:400],
    }


def busy(model_ids: list[str]) -> dict[str, Any]:
    """How loaded each model is right now (the app's own read-only probe).

    Answers up to 50 ids at a time; the global gateway does not serve this
    route at all (404), which is reported as a soft failure rather than raised.
    """
    credential = active_credential()
    if credential is None:
        return {"ok": False, "error": "没有可用的账号凭证"}
    if _region(credential) == "global":
        return {"ok": False, "error": "国际版网关没有这个端点"}
    headers = _base_headers(credential)
    headers["User-Agent"] = CLI_UA
    status, raw = _request(
        _chat_base(credential) + BUSY_PATH,
        headers,
        method="POST",
        # The field is `models`, not `modelIds`: upstream answers
        # `{"code":400,"msg":"models is required"}` to anything else, and a
        # rejected probe is indistinguishable from "no load data" once the
        # caller falls back to guessing. Measured against the CN gateway.
        payload={"models": list(model_ids)[:50]},
        timeout=8.0,
    )
    document = _json(raw)
    if status != 200 or not isinstance(document, dict):
        return {"ok": False, "status": status, "error": f"HTTP {status}"}
    return {"ok": True, "data": document.get("data") or document}


# --------------------------------------------------------------------- media


IMAGE_TAG_TEXT_TO_IMAGE = "text-to-image"
IMAGE_TAG_IMAGE_TO_IMAGE = "image-to-image"
VIDEO_TAG_TEXT_TO_VIDEO = "text-to-video"
VIDEO_TAG_IMAGE_TO_VIDEO = "image-to-video"

IMAGE_GENERATIONS_PATH = "/v2/images/generations"
IMAGE_EDITS_PATH = "/v2/images/edits"
VIDEO_GENERATIONS_PATH = "/v2/videos/generations"
VIDEO_TASKS_PATH = "/v2/videos/tasks"

DEFAULT_IMAGE_SIZE = "1024x1024"

#: The sizes the upstream accepts, as `{width}x{height}`. A value outside this set is
#: refused by the endpoint AFTER the prompt has been sent, so validating first keeps a
#: bad call from costing anything. Kept as a set of strings rather than parsed integers:
#: the endpoint does not accept `1024X1024` or `1024*1024`, and a normalising parser
#: would quietly start accepting shapes the upstream rejects.
IMAGE_SIZES = frozenset({
    "1024x1024", "768x1024", "1024x768", "512x512",
    "1280x720", "720x1280", "2048x2048",
})
DEFAULT_VIDEO_SECONDS = 5
DEFAULT_VIDEO_ASPECT_RATIO = "16:9"
VIDEO_ASPECT_RATIOS = ("16:9", "9:16", "1:1")
DEFAULT_VIDEO_ENABLE_AUDIO = True
VIDEO_POLL_SECONDS = 3.0
VIDEO_TIMEOUT_SECONDS = 420.0


def media_dir() -> Path:
    """Where generated files land: next to the account store, never in temp."""
    root = Path(local_store.accounts_dir()).parent / "media"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _row_of(raw: dict[str, Any], by_model: dict[str, list[dict[str, Any]]],
            tier_by_model: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """One roster row, in the shape every surface reads.

    Split out of `roster()` because the media functions need the same shape for
    rows the picker does not show: the app's model *picker* lists 16 chat models
    and no image/video entries, but 生图 / 生视频 still work — they are driven
    from the media section, not from the picker. Building the row the same way in
    both places keeps a media row from silently losing its tags, which is the
    field `media_models` splits on.
    """
    model_id = str(raw["id"])
    reasoning = raw.get("reasoning") or {}
    return {
        "id": model_id,
        "name": raw.get("name") or model_id,
        "vendor": raw.get("vendor") or "",
        "context": raw.get("maxInputTokens") or raw.get("maxAllowedSize") or 0,
        "max_output": raw.get("maxOutputTokens") or 0,
        "credits": raw.get("credits") or "",
        # 平台标记不是模型能力（见 native_modality.py）：用它作默认值，
        # 同时给出"有没有据可查"，让界面能把未知显示成未核验而不是"能看图"。
        "supports_images": _native_image_default(model_id, raw),
        "supports_reasoning": bool(raw.get("supportsReasoning")),
        "only_reasoning": bool(raw.get("onlyReasoning")),
        "effort": reasoning.get("effort") or "",
        "default": bool(raw.get("isDefault")),
        "tags": raw.get("tags") or [],
        "promotions": by_model.get(model_id, []),
        "tier": tier_by_model.get(model_id),
        # True only for a row kept alive by `_kept_rows` because the roster stopped
        # listing it. Surfaces can say so; a roster row is simply absent-keyed.
        "kept": bool(raw.get("kept")),
    }


def media_models(refresh: bool = False) -> dict[str, Any]:
    """Image and video models, split by the tags the app's catalog publishes.

    Read from the raw config, NOT from `roster()`: `roster()` is the chat picker,
    built from the CLI agent's roster, and that roster contains no image or video
    entry. Sourcing media from the picker's roster meant 生图 / 生视频 silently
    emptied out, a feature regression that no chat-model test would have caught.

    The catalog entry carries no price — the upstream only reports the credit it
    actually charged, in the response — so nothing here quotes a cost up front.
    """
    document = config_document(refresh=refresh)
    if not document.get("ok"):
        return {"ok": False, "error": document.get("error")}
    images, videos = [], []
    for raw in document["data"].get("models") or []:
        if not isinstance(raw, dict) or not raw.get("id"):
            continue
        if _says_model_unavailable(raw):
            continue
        tags = set(raw.get("tags") or [])
        if not tags & {IMAGE_TAG_TEXT_TO_IMAGE, IMAGE_TAG_IMAGE_TO_IMAGE,
                       VIDEO_TAG_TEXT_TO_VIDEO, VIDEO_TAG_IMAGE_TO_VIDEO}:
            continue
        row = _row_of(raw, {}, {})
        if tags & {IMAGE_TAG_TEXT_TO_IMAGE, IMAGE_TAG_IMAGE_TO_IMAGE}:
            images.append(row)
        if tags & {VIDEO_TAG_TEXT_TO_VIDEO, VIDEO_TAG_IMAGE_TO_VIDEO}:
            videos.append(row)
    return {"ok": True, "images": images, "videos": videos}


def _first_with_tag(models: list[dict[str, Any]], tag: str) -> dict[str, Any] | None:
    for model in models:
        if tag in (model.get("tags") or []):
            return model
    return None


def _pick_media_model(kind: str, tag: str, model_id: str | None) -> tuple[dict[str, Any] | None, str | None]:
    listing = media_models()
    if not listing.get("ok"):
        return None, listing.get("error") or "读取媒体模型失败"
    group = listing["images"] if kind == "image" else listing["videos"]
    if model_id:
        for model in group:
            if model["id"] == model_id:
                return model, None
        return None, f"目录里没有 {model_id} 这个{'生图' if kind == 'image' else '生视频'}模型"
    chosen = _first_with_tag(group, tag)
    if chosen is None:
        return None, f"该区目录里没有带 {tag} 标签的模型"
    return chosen, None


def _download(url: str, suffix: str, out_dir: str | None) -> str:
    import time as _time
    from pathlib import Path

    target_dir = Path(out_dir) if out_dir else media_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    name = f"workbuddy-{_time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}{suffix}"
    path = target_dir / name
    # Media downloads come from COS and truncate the same way the billing
    # endpoint does, except here a lost chunk costs a 7MB re-download rather
    # than a retryable read. Stream to disk so a partial file can be resumed by
    # range, and retry from scratch when the transport dies.
    import http.client

    for attempt in range(3):
        request = urllib.request.Request(url, headers={"User-Agent": PRODUCT_UA})
        try:
            with urllib.request.urlopen(request, timeout=180) as response, path.open("wb") as handle:
                shutil.copyfileobj(response, handle, 1 << 16)
            if path.stat().st_size:
                return _settle_media(str(path))
        except (http.client.HTTPException, urllib.error.URLError, OSError, TimeoutError):
            if attempt == 2:
                raise
            continue
    return _settle_media(str(path))


def _settle_media(path: str) -> str:
    """Trim the directory AFTER the new file is on disk, then return its path.

    This used to call `temp_files.prune(target_dir)` BEFORE writing, which reads the
    directory to decide what to keep — so the file being written was not in the set
    it counted. Keeping "the newest N" then meant keeping the newest N *old* files,
    and the freshly generated one could be pruned by the very next generation.
    `prune_after_write` exists for exactly this and had no caller.

    Never raises: housekeeping must not turn a successful (paid) generation into an
    error the user sees.
    """
    try:
        import temp_files

        temp_files.prune_after_write(path)
    except Exception:  # noqa: BLE001 - housekeeping is best-effort
        pass
    return path


def _write_b64(payload: str, suffix: str, out_dir: str | None) -> str:
    import base64
    import time as _time
    from pathlib import Path

    target_dir = Path(out_dir) if out_dir else media_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"workbuddy-{_time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}{suffix}"
    path.write_bytes(base64.b64decode(payload))
    return _settle_media(str(path))


def image_generate(
    prompt: str,
    model: str | None = None,
    size: str = DEFAULT_IMAGE_SIZE,
    n: int = 1,
    image: str | None = None,
    out_dir: str | None = None,
) -> dict[str, Any]:
    """Text-to-image, or an EDIT of an existing image when `image` is given.

    The edit path is `/v2/images/edits` and carries the source image; everything else — model
    choice, size validation, response parsing, credit reporting, download and prune — is shared
    with generation. Returns the saved file path and the credit actually charged.

    Body shape follows the official CLI's `ImageService`: `hunyuan-*` models take
    `n`/`footnote`/`revise` and answer a signed COS URL, everything else takes
    `response_format: b64_json`. Both are handled.
    """
    chosen, error = _pick_media_model("image", IMAGE_TAG_TEXT_TO_IMAGE, model)
    if chosen is None:
        return {"ok": False, "error": error}
    credential = active_credential()
    if credential is None:
        return {"ok": False, "error": "没有可用的账号凭证"}
    model_id = chosen["id"]
    # Validate the size before sending: the endpoint refuses an unknown one only after
    # the prompt is on the wire, so a typo used to cost a round-trip to learn nothing.
    adjustments: list[str] = []
    wanted_size = str(size or DEFAULT_IMAGE_SIZE).strip()
    if wanted_size not in IMAGE_SIZES:
        adjustments.append(f"size {wanted_size} not supported")
        wanted_size = DEFAULT_IMAGE_SIZE
    payload: dict[str, Any] = {"model": model_id, "prompt": prompt, "size": wanted_size}
    if model_id.startswith("hunyuan-"):
        # `revise` / `footnote` are NOT sent: the endpoint unmarshals them into a
        # Go BoolWrapper and rejects a JSON bool outright (11101, "cannot
        # unmarshal bool into ... BoolWrapper"). Omitting them is accepted and
        # is what the working call looks like.
        payload.update({"n": max(1, int(n))})
    else:
        payload.update({"n": max(1, int(n)), "response_format": "b64_json"})
    headers = _base_headers(credential)
    headers.update(_conversation_headers())
    # An edit goes to /edits and carries the source image. Recorded here rather than in a
    # second function: every other step is identical, and a copy would drift.
    editing = bool(str(image or "").strip())
    if editing:
        payload["image"] = str(image).strip()
    endpoint = IMAGE_EDITS_PATH if editing else IMAGE_GENERATIONS_PATH
    # `attempts=1`: this call BILLS. A transport timeout does not mean the upstream
    # refused — it may have accepted and charged already — so the automatic retry
    # here bought a second image and a second charge for one click.
    status, raw = _request(_chat_base(credential) + endpoint, headers,
                           method="POST", payload=payload, timeout=180.0, attempts=1)
    document = _json(raw)
    if status != 200 or not isinstance(document, dict):
        return {"ok": False, "status": status, "error": str(raw)[:300], "model": model_id}
    data = document.get("data") or {}
    entries = data.get("data") or []
    if not entries:
        return {"ok": False, "status": status, "error": "上游没有返回图片", "model": model_id,
                "body": str(raw)[:300]}
    paths, urls = [], []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        # A failed save is a failed generation as far as the caller is concerned: the
        # image was paid for and is not on disk. Reported as `ok: False` with the reason
        # rather than escaping as a traceback, because both callers (`handle_image`, the
        # dashboard) render the sentence and neither catches.
        try:
            if entry.get("b64_json"):
                paths.append(_write_b64(entry["b64_json"], ".png", out_dir))
            elif entry.get("url"):
                urls.append(entry["url"])
                paths.append(_download(entry["url"], ".png", out_dir))
        except (OSError, ValueError, binascii.Error) as failed:
            return {"ok": False, "status": status, "model": model_id,
                    "error": f"图片已生成但保存失败：{failed}", "urls": urls}
    credits = ((data.get("usage") or {}).get("credit"))
    return {
        "ok": bool(paths),
        # Which call ran. A caller that asked to EDIT and cannot tell generate from edit has no
        # way to notice it got a brand-new image instead of a changed one.
        "mode": "edit" if editing else "generate",
        "model": model_id,
        "paths": paths,
        "urls": urls,
        "credits": credits,
        # The size actually requested, plus any correction: a caller that asked for an
        # unsupported size and silently got 1024x1024 cannot tell the two apart from the
        # image alone.
        "size": wanted_size,
        "adjustments": adjustments,
    }


def _find_url(node: Any) -> str | None:
    """Depth-first hunt for the first http URL in a task payload."""
    if isinstance(node, str):
        return node if node.startswith("http") else None
    if isinstance(node, dict):
        for key in ("url", "video_url", "videoUrl", "file_url", "download_url"):
            value = node.get(key)
            if isinstance(value, str) and value.startswith("http"):
                return value
        for value in node.values():
            found = _find_url(value)
            if found:
                return found
    if isinstance(node, list):
        for value in node:
            found = _find_url(value)
            if found:
                return found
    return None


def video_generate(
    prompt: str,
    model: str | None = None,
    seconds: int = DEFAULT_VIDEO_SECONDS,
    resolution: str | None = None,
    aspect_ratio: str = DEFAULT_VIDEO_ASPECT_RATIO,
    enable_audio: bool = DEFAULT_VIDEO_ENABLE_AUDIO,
    image_url: str | None = None,
    negative_prompt: str = "",
    out_dir: str | None = None,
) -> dict[str, Any]:
    """Text-to-video, or image-to-video when `image_url` is given.

    Two calls upstream: submit returns only a task id, then `POST /v2/videos/tasks`
    is polled until `data.status` is `completed` or `failed`. Video is slow by
    nature, so the poll budget is 7 minutes.
    """
    import time as _time

    tag = VIDEO_TAG_IMAGE_TO_VIDEO if image_url else VIDEO_TAG_TEXT_TO_VIDEO
    chosen, error = _pick_media_model("video", tag, model)
    if chosen is None:
        return {"ok": False, "error": error}
    credential = active_credential()
    if credential is None:
        return {"ok": False, "error": "没有可用的账号凭证"}
    model_id = chosen["id"]
    if aspect_ratio not in VIDEO_ASPECT_RATIOS:
        aspect_ratio = DEFAULT_VIDEO_ASPECT_RATIO

    # Clamp against what THIS model accepts, not a global guess. The catalog
    # publishes minSeconds/maxSeconds per model, and asking for 10s from a model
    # that tops out at 5 gets a refusal after the submit — by which point the
    # request may have been billed. Clamping first keeps the call valid; the
    # correction is reported so the caller is not silently given something else.
    adjustments: list[str] = []
    try:
        low = int(chosen.get("videoGeneration", {}).get("minSeconds") or 0)
    except (TypeError, ValueError):
        low = 0
    try:
        high = int(chosen.get("videoGeneration", {}).get("maxSeconds") or 0)
    except (TypeError, ValueError):
        high = 0
    wanted_seconds = max(1, int(seconds))
    if low and wanted_seconds < low:
        adjustments.append(f"seconds {wanted_seconds} < min {low}")
        wanted_seconds = low
    if high and wanted_seconds > high:
        adjustments.append(f"seconds {wanted_seconds} > max {high}")
        wanted_seconds = high

    # A resolution the model does not list falls back to its own default rather
    # than being sent through to be refused.
    allowed_resolutions = [str(item) for item in (chosen.get("videoGeneration", {}).get("resolutions") or [])]
    if resolution and allowed_resolutions and resolution not in allowed_resolutions:
        adjustments.append(f"resolution {resolution} not offered")
        resolution = allowed_resolutions[0]

    extra: dict[str, Any] = {"resolution": resolution or "", "enable_audio": bool(enable_audio)}
    if not image_url:
        extra["aspect_ratio"] = aspect_ratio
    payload: dict[str, Any] = {
        "prompt": prompt,
        "model": model_id,
        "seconds": wanted_seconds,
        "negative_prompt": str(negative_prompt or ""),
        "watermark": True,
        "extra_parameters": {key: value for key, value in extra.items() if value != ""},
    }
    if image_url:
        payload["image_url"] = image_url
    headers = _base_headers(credential)
    headers.update(_conversation_headers())
    base = _chat_base(credential)
    status, raw = _request(base + VIDEO_GENERATIONS_PATH, headers, method="POST",
                           payload=payload, timeout=90.0)
    document = _json(raw)
    if status != 200 or not isinstance(document, dict):
        return {"ok": False, "stage": "submit", "status": status, "error": str(raw)[:300], "model": model_id}
    task_id = (document.get("data") or {}).get("id") or (document.get("data") or {}).get("task_id")
    if not task_id:
        return {"ok": False, "stage": "submit", "error": "上游没有返回任务 id", "body": str(raw)[:300]}
    deadline = _time.time() + VIDEO_TIMEOUT_SECONDS
    last: Any = None
    while _time.time() < deadline:
        _time.sleep(VIDEO_POLL_SECONDS)
        status, raw = _request(base + VIDEO_TASKS_PATH, headers, method="POST",
                               payload={"task_id": task_id}, timeout=60.0)
        document = _json(raw)
        data = (document or {}).get("data") if isinstance(document, dict) else None
        if not isinstance(data, dict):
            continue
        last = data
        state = str(data.get("status") or "").lower()
        if state in ("completed", "succeeded", "success"):
            url = _find_url(data)
            if not url:
                return {"ok": False, "stage": "poll", "task_id": task_id,
                        "error": "任务完成但响应里没有下载地址", "body": str(data)[:300]}
            path = _download(url, ".mp4", out_dir)
            return {"ok": True, "model": model_id, "task_id": task_id, "path": path, "url": url,
                    "credits": (data.get("usage") or {}).get("credit"),
                    # The seconds actually requested, plus any correction made: a
                    # caller that asked for 10s and got 5 has to be able to see that.
                    "seconds": wanted_seconds, "adjustments": adjustments}
        if state in ("failed", "error", "cancelled"):
            return {"ok": False, "stage": "poll", "task_id": task_id,
                    "error": data.get("message") or data.get("error") or "任务失败",
                    "body": str(data)[:300]}
    return {"ok": False, "stage": "poll", "task_id": task_id, "timeout": True,
            "error": "等太久了（7 分钟），任务可能还在跑", "last": last}
