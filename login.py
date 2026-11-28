"""自己的登录：浏览器授权 + 轮询，不再依赖桥接的 device flow。

## 契约从哪来

不是猜的。桥接源码在本机（`~/.workbuddy2api/src-wo2a/src/codebuddy_proxy/`），
登录是三步（`codebuddy_client_demo.py:begin_login` / `complete_login`）：

    1) POST {endpoint}/v2/plugin/auth/state?platform=VSCode
       → {data:{data:{authUrl, state}}}          把 authUrl 给用户打开

    2) GET  {endpoint}/v2/plugin/auth/token?state=<state>
       → {data:{data:{accessToken, refreshToken, expiresIn, domain, ...}}}
       用户还没授权时这个接口会报错/空，所以是"轮询直到拿到 token"

    3) GET  {endpoint}/v2/plugin/login/account?state=<state>
       Authorization: Bearer <刚拿到的 accessToken>
       → {data:{data:{uid, uin, nickname, ...}}}  拿到带 uid 的账号才算成功

三步都带 `X-Domain`（企业头）与 `X-No-Authorization/X-No-User-Id/X-No-Enterprise-Id/
X-No-Department-Info: true`——前者标识租户域，后者告诉服务端"这次请求本身不需要鉴权"。

## 三条设计约束

1. **一个截止时间覆盖两个轮询阶段**：token 和 account 共用同一个 deadline，避免
   "token 拿到了但账号还在转"时无限等待。
2. **没有 uid 不算登录成功**：只有 token 没有账号信息时，凭据落盘也只是一份没法
   用的 token（账单和对话都要 uid）。所以这里要求两者齐备才写。
3. **写入走 `credentials.save()`**：与续期共用同一个存储和同一套权限收紧，
   不存在第二份凭据文件。
"""

from __future__ import annotations

import json
import base64
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable

#: 与桥接 `CodeBuddyClient(platform=...)` 的默认值一致。
#:
#: Every request is already sent with the WorkBuddy client's own User-Agent and
#: `X-Product` (see `_base_headers`), so declaring `platform=VSCode` in the sign-in
#: URL describes a different client than the one making the call. The upstream's
#: own plugin uses `workbuddy` here. Kept overridable because a future host may
#: require its own value.

PLATFORM = "workbuddy"

#: Called with `platform=VSCode` by the legacy bridge; a caller that needs the old
#: value can pass it explicitly rather than us guessing.

ENDPOINTS = {
    # CN sign-in / billing host. `upstream.ts` keeps chat on
    # `copilot.tencent.com` (CN_CHAT_BASE) but signs in on `www.codebuddy.cn`
    # (CN_BILLING_BASE) — the two are different hosts on the CN side, and this
    # module issues sign-ins, so it belongs on the billing host.
    "domestic": "https://www.codebuddy.cn",
    # International gateway. This was `https://www.codebuddy.ai`, which is a
    # different product on a different domain: it happily issues a state and an
    # authUrl, so nothing failed loudly — the panel simply drew a QR code for
    # codebuddy.ai while the user expected the workbuddy.ai sign-in page. The
    # upstream default for this region is `https://www.workbuddy.ai` (the desktop
    # app's own gateway), and a token minted at one international host is refused
    # by the other, so the base is not a cosmetic choice.
    "global": "https://www.workbuddy.ai",
}

#: "这次请求本身不需要鉴权"——登录阶段必须带，否则服务端会先要求 token。
NO_AUTH_HEADERS = {
    "X-No-Authorization": "true",
    "X-No-User-Id": "true",
    "X-No-Enterprise-Id": "true",
    "X-No-Department-Info": "true",
}

STATE_PATH = "/v2/plugin/auth/state"
TOKEN_PATH = "/v2/plugin/auth/token"
#: `/account` first: the legacy `/login/account` now answers `12151 not choose
#: login account` with an empty `data` for EVERY credential, which made every
#: OAuth account hash to the same id and display as 未命名账号. Kept as a fallback
#: for hosts that still serve only the old path.
ACCOUNT_PATHS = ("/v2/plugin/account", "/v2/plugin/login/account")
ACCOUNT_PATH = ACCOUNT_PATHS[0]


def _endpoint(backend: str) -> str:
    return ENDPOINTS["global" if backend == "global" else "domestic"]


def _unwrap(payload: Any) -> Any:
    """上游应答是 `{data:{data:...}}`（与桥接 `_unwrap` 同义）。"""
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        nested = payload["data"]
        if isinstance(nested.get("data"), dict):
            return nested["data"]
        return nested
    return payload


def _call(method: str, url: str, headers: dict[str, str], *, timeout: float = 20.0,
          body: bytes | None = None) -> tuple[int, Any]:
    """返回 (状态码, 解析后的 JSON 或原始文本)。从不抛网络异常。"""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            raw = ""
        return exc.code, raw
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return 0, f"{type(exc).__name__}: {exc}"
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


def _sign_in_url(endpoint: str, state: str, *, backend: str,
                 upstream_auth_url: str = "") -> str:
    """The URL the user opens — upstream's own, verbatim whenever it gave one.

    Both channels are the SAME flow. Upstream (`src/oauth.ts:oauthStart`) does exactly
    this: take `authUrl` / `auth_url` / `url` / `Url` from the `/auth/state` reply, and
    only synthesise `/login?state=…` when the reply carried none. It never rewrites a
    URL the server handed it, because the server is the side that knows how to bind the
    browser session to the issued `state`.

    This function used to rewrite the global URL into
    `/login/?platform=website&state=…&redirect_uri=<root>&product=workbuddy`. The
    justification was that the two URLs serve byte-identical HTML (23207 B), which was
    true and beside the point: identical HTML does not mean identical behaviour. That
    entry point signs the browser in as `platform=website`, while `/v2/plugin/auth/token`
    only releases a token for the `platform=workbuddy` state it issued — so the user
    finished signing in, the browser said so, and the poll answered `11217 login ing...`
    until it timed out. "The page renders" is not "the flow completes".

    CN never needed a rewrite (`/login?platform=workbuddy&state=…` is upstream's own
    shape) and global does not either. Keep the server's answer.
    """
    if upstream_auth_url:
        # Pass-through, with the one check that pass-through can still get wrong: the URL
        # must belong to the channel whose `state` we hold. A reply naming another host
        # would send the browser somewhere that cannot complete THIS sign-in, so it is
        # treated as no URL at all and rebuilt on the channel we asked.
        if urllib.parse.urlsplit(upstream_auth_url).netloc == urllib.parse.urlsplit(endpoint).netloc:
            return upstream_auth_url
    # No URL from the server: synthesise the shape upstream falls back to. CN keeps its
    # `platform` parameter because that is the entry point the CN host documents.
    if backend == "global":
        return f"{endpoint}/login?state={urllib.parse.quote(state, safe='')}"
    return (f"{endpoint}/login?platform={urllib.parse.quote(PLATFORM)}"
            f"&state={urllib.parse.quote(state, safe='')}")


def begin(backend: str = "domestic") -> dict[str, Any]:
    """第一步：拿授权链接与 state。"""
    endpoint = _endpoint(backend)
    domain = urllib.parse.urlsplit(endpoint).netloc
    url = f"{endpoint}{STATE_PATH}?platform={urllib.parse.quote(PLATFORM)}"
    status, payload = _call("POST", url, {
        "X-Domain": domain,
        "Content-Type": "application/json",
        **NO_AUTH_HEADERS,
    }, body=b"{}")
    if status != 200:
        return {"ok": False, "error": f"HTTP {status}", "detail": str(payload)[:200]}
    data = _unwrap(payload)
    if not isinstance(data, dict):
        return {"ok": False, "error": "应答里没有 authUrl/state", "detail": str(data)[:200]}
    # Upstream's `firstString` accepts four spellings (`authUrl`/`auth_url`/`url`/`Url`).
    # Gating on `authUrl` alone rejected a reply that named the URL as `url` — a working
    # sign-in refused over its field name.
    upstream_auth_url = str(
        _either(data, "authUrl", "auth_url") or data.get("url") or data.get("Url") or ""
    )
    if not upstream_auth_url or not data.get("state"):
        return {"ok": False, "error": "应答里没有 authUrl/state", "detail": str(data)[:200]}
    issued_state = str(_either(data, "state"))
    return {
        "ok": True,
        "backend": backend,
        "endpoint": endpoint,
        "auth_url": _sign_in_url(endpoint, issued_state, backend=backend,
                                 upstream_auth_url=upstream_auth_url),
        "upstream_auth_url": upstream_auth_url,
        "state": str(_either(data, "state")),
    }


def _poll_token(state: str, backend: str, deadline: float, interval: float,
                sleep: Callable[[float], None]) -> tuple[dict[str, Any] | None, str]:
    """轮询到 token。返回 `(token, 最后一次拒绝的说明)`。

    **A refusal is not a failure here.** While the QR code is still unscanned the backend answers
    with a business error code — upstream's own test drives `{code: 401, msg: 'pending'}` and
    expects the poll to keep going (`oauth.ts`: "Pending states answer with a business error; only
    code 0 / 200 carry data"). So a refusal must be gated out of the success path and then polled
    again, not turned into an immediate failure: returning early would abort every ordinary
    sign-in the moment the browser tab opened.

    The refusal sentence is still worth keeping — it is what `wait()` reports when the deadline
    finally passes, so "timed out" comes with the backend's own reason instead of a bare sentence.
    """
    endpoint = _endpoint(backend)
    domain = urllib.parse.urlsplit(endpoint).netloc
    url = f"{endpoint}{TOKEN_PATH}?state={urllib.parse.quote(state, safe='')}"
    last_refusal = ""
    while time.monotonic() < deadline:
        status, payload = _call("GET", url, {"X-Domain": domain, **NO_AUTH_HEADERS}, timeout=15.0)
        # Gate on the envelope BEFORE reading the token: `{code: 12151, data: null}` is a refusal
        # wearing a 200, and accepting it hands back a login that was never signed in.
        if status == 200 and not envelope_ok(payload):
            last_refusal = error_text(payload) or ""
            sleep(interval)
            continue
        data = _unwrap(payload)
        token = _either(data, "accessToken", "access_token") if isinstance(data, dict) else None
        if status == 200 and token:
            if isinstance(data, dict):
                data.setdefault("accessToken", token)
            return data, last_refusal
        sleep(interval)
    return None, last_refusal


#: Envelope codes that mean success. The CN backend answers 0, the global one 200; anything else
#: is a refusal wearing a 200, which the old code accepted as a login.
OK_ENVELOPE_CODES = frozenset({0, 200})


def _either(data: Any, *names: str) -> Any:
    """The first present, non-empty value under any of `names`.

    The two backends disagree on camelCase vs snake_case for the same field. Reading one spelling
    makes the other backend's success look like a failure.
    """
    if not isinstance(data, dict):
        return None
    for name in names:
        value = data.get(name)
        if value not in (None, "", [], {}):
            return value
    return None


def envelope_ok(payload: Any) -> bool:
    """Whether the envelope says success.

    A body with no `code` at all is accepted: some answers are bare data and inventing a failure
    from a missing field would refuse a working backend. A PRESENT code that is not in the accepted
    set is a refusal.
    """
    if not isinstance(payload, dict):
        return False
    if "code" not in payload:
        return True
    try:
        return int(payload["code"]) in OK_ENVELOPE_CODES
    except (TypeError, ValueError):
        return False


def error_text(payload: Any) -> str:
    """The refusal sentence from an envelope, for the caller to show."""
    if not isinstance(payload, dict):
        return ""
    for key in ("message", "msg", "errorMsg", "error", "detail"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:300]
    code = payload.get("code")
    return f"上游返回 code={code}" if code is not None else ""


def jwt_identity_of(token: str) -> dict[str, str]:
    """Read identity claims from the token's own payload, as a last resort.

    NOT authentication: the token was already accepted by `/auth/token`, and every
    byte here is attacker-controlled. Only non-empty strings are used, and only as
    display metadata plus a stable account-id seed — never as a permission.

    This exists because `/login/account` answers `12151` with empty data for every
    credential: without a fallback, every OAuth account hashed to the same id and
    showed as 未命名账号.
    """
    empty = {"sub": "", "nickname": "", "uin": "", "preferred_username": ""}
    if not isinstance(token, str):
        return empty
    parts = token.split(".")
    if len(parts) < 2:
        return empty
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        decoded = base64.urlsafe_b64decode(padded).decode("utf-8", "replace")
        parsed = json.loads(decoded)
    except Exception:  # noqa: BLE001 - a malformed token simply has no claims
        return empty
    if not isinstance(parsed, dict):
        return empty

    def pick(*keys: str) -> str:
        for key in keys:
            value = parsed.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    return {
        "sub": pick("sub", "Sub"),
        "nickname": pick("nickname", "NickName"),
        "uin": pick("uin", "Uin"),
        "preferred_username": pick("preferred_username", "preferredUsername", "PreferredUsername"),
    }


def _profile_has_identity(profile: Any) -> bool:
    """Whether a profile carries the one field every real identity must have."""
    if not isinstance(profile, dict):
        return False
    for key in ("uid", "Uid", "userId", "UserID"):
        value = profile.get(key)
        if isinstance(value, (str, int)) and str(value).strip():
            return True
    return False


def _poll_account(state: str, backend: str, token: str, deadline: float, interval: float,
                  sleep: Callable[[float], None]) -> dict[str, Any] | None:
    """Fetch the profile, trying `/account` before the legacy path.

    No `state` parameter: the profile endpoint is bearer-authenticated, and the
    upstream's own implementation sends none. A response is only accepted when it
    actually names a uid — taking an empty profile at face value is what produced
    the duplicate-id bug upstream fixed in #267/#268/#269.
    """
    endpoint = _endpoint(backend)
    domain = urllib.parse.urlsplit(endpoint).netloc
    headers = {
        "X-Domain": domain,
        "Authorization": f"Bearer {token}",
        "X-No-User-Id": "true",
        "X-No-Enterprise-Id": "true",
        "X-No-Department-Info": "true",
    }
    while time.monotonic() < deadline:
        for path in ACCOUNT_PATHS:
            status, payload = _call("GET", f"{endpoint}{path}", headers, timeout=15.0)
            if status != 200:
                continue
            data = _unwrap(payload)
            if _profile_has_identity(data):
                return data
        sleep(interval)
    return None


def _identity_from_token(token: str) -> dict[str, Any] | None:
    """A profile-shaped dict built from the token, or None when it names nobody."""
    claims = jwt_identity_of(token)
    seed = claims["uin"] or claims["sub"] or claims["preferred_username"]
    if not seed:
        return None
    return {
        "uid": seed,
        "uin": claims["uin"] or seed,
        "nickname": claims["nickname"] or claims["preferred_username"],
        "source": "token-claims",
        # Stated so a caller can tell a profile read from an inferred one.
        "identity_source": "jwt",
    }


def wait(state: str, backend: str, *, timeout: float = 300.0, interval: float = 1.0,
         sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """第二、三步：轮询到 token，再轮询到带 uid 的账号。共用一个截止时间。"""
    deadline = time.monotonic() + max(1.0, timeout)
    token, last_refusal = _poll_token(state, backend, deadline, interval, sleep)
    if token is None:
        # The deadline is what ends a login that was never confirmed. Say what the backend kept
        # answering, so "timed out" is not the only clue the user gets.
        if last_refusal:
            return {"ok": False,
                    "error": f"等待授权超时：{last_refusal}（还没在浏览器里确认登录）"}
        return {"ok": False, "error": "等待授权超时（还没在浏览器里确认）"}
    access = str(token.get("accessToken") or "")
    if not access:
        return {"ok": False, "error": "后端回了回应，但里面没有 accessToken"}
    account = _poll_account(state, backend, access, deadline, interval, sleep)
    if account is None:
        # Neither profile endpoint named a uid. Fall back to the token's own claims
        # rather than failing the login: the credential is already valid, and
        # refusing it over a missing display name would throw away a working sign-in.
        account = _identity_from_token(access)
        if account is None:
            return {"ok": False,
                    "error": "已授权，但没拿到账号信息（缺 uid，不能落盘）",
                    "detail": {"profilesTried": list(ACCOUNT_PATHS)}}
    return {"ok": True, "auth": token, "account": account}


def _entry_of(backend: str, auth: dict[str, Any], account: dict[str, Any]) -> dict[str, Any]:
    expires_in = auth.get("expiresIn")
    expires_at = int(time.time()) + int(expires_in) if isinstance(expires_in, (int, float)) and expires_in else 0
    return {
        "id": str(account.get("uin") or account.get("uid") or "unknown"),
        "backend": "global" if backend == "global" else "domestic",
        "endpoint": _endpoint(backend),
        "machineId": uuid.uuid4().hex + uuid.uuid4().hex[:4],  # 36 字符，与官方形状一致
        "uid": str(account.get("uid") or ""),
        "uin": str(account.get("uin") or ""),
        "nickname": str(account.get("nickname") or ""),
        "enterpriseId": str(account.get("enterpriseId") or ""),
        "auth": {
            "accessToken": str(auth.get("accessToken") or ""),
            "refreshToken": str(auth.get("refreshToken") or ""),
            "domain": str(auth.get("domain") or ""),
            "expiresAt": expires_at,
        },
        "logged_in_at": int(time.time()),
    }


def save(backend: str, auth: dict[str, Any], account: dict[str, Any]) -> dict[str, Any]:
    """把登录结果并入自有凭据存储（同一个文件、同一套权限收紧）。"""
    import credentials

    entry = _entry_of(backend, auth, account)
    if not entry["auth"]["accessToken"]:
        return {"ok": False, "error": "没有 accessToken，未写入"}
    accounts = credentials.load()
    for index, item in enumerate(accounts):
        if item.get("id") == entry["id"]:
            entry["active"] = bool(item.get("active"))
            accounts[index] = entry
            break
    else:
        entry["active"] = not accounts
        accounts.append(entry)
    if not credentials.save(accounts):
        return {"ok": False, "error": "写入凭据文件失败"}
    # 重新登录同一个账号 = 用户明确要重新用它，所以顺手解除它的隐藏。
    #
    # README 承诺的找回路径有两条：「点重新检测账号」和「重新登录或导入同一账号」。
    # 少了这一步，后者是空头支票：账号明明已经重新出现在凭据库里，面板却因为隐藏
    # 记录还在而继续不显示它，用户只能再把「重新检测账号」按一次才知道自己登录成功了。
    #
    # 只在登录确实成功之后清除，且失败不影响登录本身的成功状态——隐藏记录读不到
    # 不该让一次真实登录变成失败。
    try:
        import pool

        if entry["id"] in pool.hidden_ids(entry["backend"]):
            pool.unhide(entry["id"], entry["backend"])
    except Exception:  # noqa: BLE001 - 清理隐藏是附加动作，不该拖垮登录
        pass
    return {"ok": True, "id": entry["id"], "backend": entry["backend"],
            "nickname": entry["nickname"], "count": len(accounts)}


def login(backend: str = "domestic", *, timeout: float = 300.0,
          on_url: Callable[[str], None] | None = None,
          interval: float = 1.0) -> dict[str, Any]:
    """一步到位：发起 → 回调链接 → 等待 → 落盘。"""
    started = begin(backend)
    if not started.get("ok"):
        return started
    if on_url:
        on_url(started["auth_url"])
    finished = wait(started["state"], backend, timeout=timeout, interval=interval)
    if not finished.get("ok"):
        return finished
    saved = save(backend, finished["auth"], finished["account"])
    if not saved.get("ok"):
        return saved
    return {**saved, "auth_url": started["auth_url"], "account": finished["account"]}
