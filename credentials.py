"""自己的凭据：直连 WorkBuddy，不再依赖外部桥接。

## 为什么要有这个模块

桥接（`codebuddy_proxy`）替我们做三件事：把桌面端的加密凭据解开、把 token 放在
`~/.workbuddy2api/accounts/*.json`、过期时续期。聊天请求我们早就直连上游了，所以
**唯一真依赖就是"token 从哪来、过期怎么续"**。这个模块把它拿回来。

## 契约从哪来

不是猜的。桥接的源码在本机（`~/.workbuddy2api/src-wo2a/src/codebuddy_proxy/`），
续期就是一次 POST（`codebuddy_client_demo.py:_refresh_locked`）：

    POST {endpoint}/v2/plugin/auth/token/refresh
    X-Product-Code: codebuddy / X-IDE-Type: vscode / X-IDE-Version: 1.70.2
    X-Product-Version: 4.10.33259736 / X-Machine-Id / X-User-Id
    X-Refresh-Token: <refreshToken> / X-Domain / X-Auth-Refresh-Source: plugin
    body: {}

应答是 `{data: {data: {accessToken, refreshToken, expiresIn, ...}}}`（双层 data，
`_unwrap` 就是这个意思）。国内端点 `https://copilot.tencent.com`，国际
`https://www.codebuddy.ai`，两边 `auth_prefix` 都是 `/plugin`。

## 三条设计约束

1. **先种子、后自持**：首次运行从桥接已经解好的文件复制一份（只读一次），之后
   只认自己的文件。桥接被卸载/停掉都不影响。
2. **不按时间猜有效性**：桥接文件里只有 `expiresIn`（相对秒数），没有绝对过期时刻，
   所以种子时按 `now + expiresIn` 估算，但真正的判据是 **401 就续期再重试一次**。
   时间估算只用来提前续期，避免把一次 401 浪费在用户面前。
3. **token 永不入日志**：本模块所有对外返回值、异常信息、日志行都不含 token 内容，
   只出现账号 id、状态码和过期时间。

## 失败姿态

续期失败**不抛**：返回 `None` 并记下原因，调用方照旧用旧 token 去请求。一次续期
失败不该让整个会话报错——上游会给出真实的 401，那时再报。
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

#: 续期端点前缀，与桥接的 `BackendProfile` 一致。
AUTH_PREFIX = "/plugin"
REFRESH_SUFFIX = "/auth/token/refresh"

#: 客户端身份头：上游按这套头认"这是官方插件在续期"。
CLIENT_HEADERS = {
    "X-Product-Code": "codebuddy",
    "X-IDE-Type": "vscode",
    "X-IDE-Name": "Visual Studio Code",
    "X-IDE-Version": "1.70.2",
    "X-Product-Version": "4.10.33259736",
}

ENDPOINTS = {
    "domestic": "https://copilot.tencent.com",
    "global": "https://www.codebuddy.ai",
}

#: 提前多久续期（秒）。太激进会无谓刷新，太晚会在长会话里撞 401。
REFRESH_AHEAD_SECONDS = 300


def _dict_of(value: Any) -> dict[str, Any]:
    """`value` 是 dict 就原样返回，否则空 dict —— 让"字段可能缺失"只有一种写法。"""
    return value if isinstance(value, dict) else {}


def state_dir() -> Path:
    root = os.environ.get("WORKBUDDY_STATE_DIR")
    return Path(root) if root else Path.home() / ".workbuddy2api"


def store_path() -> Path:
    return state_dir() / "direct-accounts.json"


def bridge_accounts_dir() -> Path:
    return state_dir() / "accounts"


# --------------------------------------------------------------------- store


def _identity_keys(entry: dict[str, Any]) -> list[str]:
    """一个账号可能被认出的所有身份键，按可靠度排列。

    同一个账号在库里有两份，是因为写入方不止一个：桌面登录、导入、桥接种子各写过。
    它们挑的身份字段不一致，只比其中一个总会漏：

    - 正常条目 `uin == id == "100000000001"`
    - 早期导入把文件名 `acct_<hash>` 写进了 `uin`，只能用 `uid` 认出它
    - `账号A` 这类没有 uin 的，`id` 就是 `uid`

    所以收集全部可用键，任意一个命中就算同一人。`acct_` 是文件名不是身份，不能参与，
    否则同一账号的脏记录会被当成新人，重复行永远消不掉。
    """
    keys: list[str] = []
    for key in ("uin", "uid", "id"):
        value = str(entry.get(key) or "").strip()
        if not value or value == "unknown" or value.startswith("acct_"):
            continue
        if value not in keys:
            keys.append(value)
    return keys


def _clean_identity(entry: dict[str, Any]) -> str:
    """`uin` 优先，其次 `uid`，最后 `id`——用于把脏 uin 修回真值。"""
    keys = _identity_keys(entry)
    for key in ("uin", "uid", "id"):
        value = str(entry.get(key) or "").strip()
        if value in keys:
            return value
    return keys[0] if keys else ""


def _better(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """两份同账号记录里挑更值得保留的那份，并把另一份的有效信息补进来。"""
    def rank(entry: dict[str, Any]) -> tuple[int, int, int]:
        auth = _dict_of(entry.get("auth"))
        return (
            1 if entry.get("active") else 0,          # 活动账号的标记最不能丢
            1 if str(auth.get("accessToken") or "") else 0,
            int(entry.get("logged_in_at") or entry.get("refreshed_at") or 0),
        )

    winner, loser = (a, b) if rank(a) >= rank(b) else (b, a)
    merged = dict(winner)
    # 身份字段先按可靠性择一，再补空。否则如果赢家是脏记录，`uin` 会一直
    # 停在 `acct_` 上，下次读取又认不出来，去重等于白做。
    for key in ("uin", "uid", "id", "nickname", "enterpriseId", "machineId"):
        mine = str(merged.get(key) or "").strip()
        theirs = str(loser.get(key) or "").strip()
        if not mine or mine.startswith("acct_"):
            if theirs and not theirs.startswith("acct_"):
                merged[key] = theirs
            elif not mine:
                merged[key] = theirs
    identity = _clean_identity(merged)
    if identity:
        merged["id"] = identity
    auth = dict(_dict_of(merged.get("auth")))
    other = _dict_of(loser.get("auth"))
    for key in ("accessToken", "refreshToken", "domain"):
        if not str(auth.get(key) or "").strip() and str(other.get(key) or "").strip():
            auth[key] = other[key]
    auth["expiresAt"] = max(int(auth.get("expiresAt") or 0), int(other.get("expiresAt") or 0))
    merged["auth"] = auth
    return merged


def collapse(accounts: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """按身份合并重复项，返回 `(去重后的列表, 删掉的条数)`，保持原有顺序。"""
    out: list[dict[str, Any]] = []
    owner: dict[str, int] = {}   # 任一身份键 -> 它在 out 里的位置
    removed = 0
    for entry in accounts:
        keys = _identity_keys(entry)
        hit = next((owner[key] for key in keys if key in owner), None)
        if hit is None:
            index = len(out)
            out.append(entry)
            for key in keys:
                owner.setdefault(key, index)
            continue
        out[hit] = _better(out[hit], entry)
        removed += 1
        # 合并后的记录带着两边的键，全部指回同一条，后续重复才能继续并进这一条。
        for key in _identity_keys(out[hit]):
            owner.setdefault(key, hit)
    return out, removed


def load() -> list[dict[str, Any]]:
    """读自己的凭据文件；不存在就返回空（由 `seed()` 决定要不要从桥接导入）。

    读的时候就把重复项合并掉并写回。重复的来源不止一处（桌面登录、导入、
    桥接种子），只在某一个入口去重总会漏，于是面板会反复冒出重复行；这里
    让「读到的就是干净的」，任何写入方留下的重都能自动收敛。
    """
    try:
        data = json.loads(store_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    accounts = data.get("accounts") if isinstance(data, dict) else None
    entries = [item for item in accounts if isinstance(item, dict)] if isinstance(accounts, list) else []
    clean, removed = collapse(entries)
    if removed:
        # 写回失败不该让读取失败：返回干净的结果，下次读再试。
        try:
            save(clean)
        except Exception:  # noqa: BLE001
            pass
    return clean


def save(accounts: list[dict[str, Any]]) -> bool:
    """原子写 + 立刻收紧权限。文件里是活凭据。"""
    import state_files

    path = store_path()
    payload = {"version": 1, "updated_at": int(time.time()), "accounts": accounts}
    try:
        # Harden the DIRECTORY before the file exists, not the file afterwards: the
        # atomic write commits by renaming a fresh temp file into place, so a file
        # ACL applied after the rename leaves the pre-rename window open (and a crash
        # between the two leaves a plaintext token unhardened). Upstream issue #183.
        try:
            import acl

            acl.protect_directory(path.parent)
        except Exception:  # noqa: BLE001 - 加固是纵深防御，不该让保存失败
            pass
        # `state_files.write_json`, not a fixed `<name>.tmp`: the card, the CLI and a
        # refresh thread can all write this file, and a shared temp name lets one
        # writer publish another's bytes. It also fsyncs before the rename, so a
        # crash cannot leave the credential store empty.
        state_files.write_json(path, payload, indent=2)
    except (OSError, TypeError, ValueError):
        # `TypeError`/`ValueError` mean the payload itself is unserialisable; the
        # caller must still get a plain `False` rather than an exception escaping
        # from a function whose whole contract is a boolean.
        return False
    try:
        import acl

        acl.harden(path)
    except Exception:  # noqa: BLE001 - 权限收紧失败不该让保存失败
        pass
    return True


def _entry_from_bridge(doc: dict[str, Any]) -> dict[str, Any] | None:
    """把桥接的一份凭据文件投影成我们的条目（只读，不改源文件）。"""
    auth = _dict_of(doc.get("auth"))
    account = _dict_of(doc.get("account"))
    token = auth.get("accessToken")
    if not isinstance(token, str) or not token:
        return None
    backend = "global" if str(doc.get("backend") or "").lower() in {"global", "intl", "international"} else "domestic"
    expires_in = auth.get("expiresIn")
    expires_at = int(time.time()) + int(expires_in) if isinstance(expires_in, (int, float)) and expires_in else 0
    return {
        "id": account.get("uin") or account.get("uid") or account.get("nickname") or "unknown",
        "backend": backend,
        "endpoint": str(doc.get("endpoint") or ENDPOINTS[backend]),
        "machineId": str(doc.get("machineId") or ""),
        "uid": str(account.get("uid") or ""),
        "uin": str(account.get("uin") or ""),
        "nickname": str(account.get("nickname") or ""),
        "enterpriseId": str(account.get("enterpriseId") or ""),
        "auth": {
            "accessToken": token,
            "refreshToken": str(auth.get("refreshToken") or ""),
            "domain": str(auth.get("domain") or ""),
            "expiresAt": expires_at,
        },
        "seeded_from": "bridge",
    }


#: 官方 CLI 写的明文会话文件（国内 / 国际）。这是"不用登录也能导入"的第二条来源：
#: 桌面端那份是加密的（需要 DPAPI，上游 `at-rest.ts` 干的就是这个），而 CLI 这份
#: 本来就是明文——读它不需要解密，也不需要逆向任何厂商存储格式。
SESSION_FILES = (
    (".codebuddy-session.json", "domestic"),
    (".codebuddy-global-session.json", "global"),
)


def import_from_session(*, dry_run: bool = False) -> dict[str, Any]:
    """从官方 CLI 的会话文件导入凭据（明文，无需解密）。"""
    found: list[dict[str, Any]] = []
    for name, backend in SESSION_FILES:
        path = Path.home() / name
        if not path.is_file():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        auth = _dict_of(doc.get("auth"))
        if not str(auth.get("accessToken") or ""):
            continue
        entry = {
            "id": str((_dict_of(doc.get("account")).get("uin")
                       or _dict_of(doc.get("account")).get("uid") or "unknown")),
            "backend": backend,
            "endpoint": ENDPOINTS[backend],
            "machineId": "",
            "uid": str(_dict_of(doc.get("account")).get("uid") or ""),
            "uin": str(_dict_of(doc.get("account")).get("uin") or ""),
            "nickname": str(_dict_of(doc.get("account")).get("nickname") or ""),
            "enterpriseId": str(_dict_of(doc.get("account")).get("enterpriseId") or ""),
            "auth": {
                "accessToken": str(auth.get("accessToken")),
                "refreshToken": str(auth.get("refreshToken") or ""),
                "domain": str(auth.get("domain") or ""),
                "expiresAt": int(time.time()) + int(auth.get("expiresIn") or 0)
                if isinstance(auth.get("expiresIn"), (int, float)) and auth.get("expiresIn") else 0,
            },
            "imported_from": str(path.name),
        }
        found.append(entry)

    if not found:
        return {"ok": False, "imported": 0, "reason": "没有可读的 CLI 会话文件"}
    if dry_run:
        return {"ok": True, "dry_run": True, "imported": 0,
                "candidates": [{"id": e["id"], "backend": e["backend"], "from": e["imported_from"]}
                               for e in found]}

    accounts = load()
    imported = 0
    for entry in found:
        for index, existing in enumerate(accounts):
            if existing.get("id") == entry["id"]:
                # 保留更晚的到期时间：CLI 的 token 可能比我们手里的旧。
                current = _dict_of(existing.get("auth")).get("expiresAt") or 0
                if int(entry["auth"]["expiresAt"] or 0) >= int(current):
                    entry["active"] = bool(existing.get("active"))
                    accounts[index] = entry
                    imported += 1
                break
        else:
            entry["active"] = not accounts
            accounts.append(entry)
            imported += 1
    if imported and not save(accounts):
        return {"ok": False, "imported": 0, "reason": "写入凭据文件失败"}
    return {"ok": True, "imported": imported, "total": len(accounts),
            "sources": [e["imported_from"] for e in found]}


def seed(*, force: bool = False) -> dict[str, Any]:
    """首次运行：从桥接已经解好的文件导入一份。之后只认自己的文件。"""
    existing = load()
    if existing and not force:
        return {"ok": True, "seeded": 0, "reason": "store already has accounts", "count": len(existing)}
    directory = bridge_accounts_dir()
    if not directory.is_dir():
        # 没有桥接：退回到官方 CLI 的明文会话文件（不需要解密、不需要登录）。
        return import_from_session()

    entries: list[dict[str, Any]] = []
    skipped = 0
    for path in sorted(directory.glob("account-*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            skipped += 1
            continue
        entry = _entry_from_bridge(doc) if isinstance(doc, dict) else None
        if entry is None:
            skipped += 1
            continue
        entries.append(entry)
    if not entries:
        return import_from_session()
    if not save(entries):
        return {"ok": False, "seeded": 0, "reason": "写入自己的凭据文件失败"}
    return {"ok": True, "seeded": len(entries), "skipped": skipped, "path": str(store_path())}


# ------------------------------------------------------------------- refresh


def _unwrap(payload: Any) -> Any:
    """上游应答是 `{data: {data: ...}}`（与桥接 `_unwrap` 同义）。"""
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        nested = payload["data"]
        if isinstance(nested.get("data"), dict):
            return nested["data"]
        return nested
    return payload


def refresh(entry: dict[str, Any], *, timeout: float = 20.0) -> dict[str, Any] | None:
    """续期一个账号。成功返回新的 auth 块；失败返回 None 并带 `last_error`。"""
    auth = _dict_of(entry.get("auth"))
    refresh_token = str(auth.get("refreshToken") or "")
    if not refresh_token:
        entry["last_error"] = "没有 refreshToken"
        return None

    backend = str(entry.get("backend") or "domestic")
    endpoint = str(entry.get("endpoint") or ENDPOINTS.get(backend) or ENDPOINTS["domestic"]).rstrip("/")
    url = f"{endpoint}/v2{AUTH_PREFIX}{REFRESH_SUFFIX}"
    headers = {
        **CLIENT_HEADERS,
        "Content-Type": "application/json",
        "X-Refresh-Token": refresh_token,
        "X-Auth-Refresh-Source": "plugin",
    }
    if entry.get("machineId"):
        headers["X-Machine-Id"] = str(entry["machineId"])
    if entry.get("uid"):
        headers["X-User-Id"] = str(entry["uid"])
    if auth.get("domain"):
        headers["X-Domain"] = str(auth["domain"])
    if entry.get("enterpriseId"):
        headers["X-Enterprise-Id"] = str(entry["enterpriseId"])

    request = urllib.request.Request(url, data=b"{}", headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
            status = response.status
    except urllib.error.HTTPError as exc:
        entry["last_error"] = f"HTTP {exc.code}"
        entry["last_refresh_status"] = exc.code
        return None
    except (urllib.error.URLError, OSError, ValueError) as exc:
        entry["last_error"] = f"连接失败：{type(exc).__name__}"
        return None

    try:
        payload = _unwrap(json.loads(raw))
    except ValueError:
        entry["last_error"] = "应答不是 JSON"
        return None
    if not isinstance(payload, dict) or not payload.get("accessToken"):
        entry["last_error"] = "应答里没有 accessToken"
        entry["last_refresh_status"] = status
        return None

    expires_in = payload.get("expiresIn")
    new_auth = {
        "accessToken": payload["accessToken"],
        "refreshToken": str(payload.get("refreshToken") or refresh_token),
        "domain": str(payload.get("domain") or auth.get("domain") or ""),
        "expiresAt": int(time.time()) + int(expires_in) if isinstance(expires_in, (int, float)) and expires_in else 0,
    }
    entry["auth"] = new_auth
    entry["refreshed_at"] = int(time.time())
    entry.pop("last_error", None)
    entry["last_refresh_status"] = status
    return new_auth


def needs_refresh(entry: dict[str, Any], *, ahead: int = REFRESH_AHEAD_SECONDS) -> bool:
    """到期时间只用来**提前**续期；真正的判据是 401。"""
    auth = _dict_of(entry.get("auth"))
    expires_at = auth.get("expiresAt")
    if not isinstance(expires_at, (int, float)) or not expires_at:
        return False
    return expires_at - ahead <= time.time()


def refresh_and_save(entry: dict[str, Any]) -> bool:
    """续期并把整个存储写回；失败**保留旧 token 但记录原因**。

    失败也要落盘：`describe()` 读的是存储，只在内存里记错误等于没人看得见。
    `refresh()` 只在成功时改 `auth`，所以这里保存不会把好 token 换成坏的。
    """
    ok = refresh(entry) is not None
    accounts = load()
    for index, item in enumerate(accounts):
        if item.get("id") == entry.get("id"):
            accounts[index] = entry
            break
    else:
        accounts.append(entry)
    save(accounts)
    return ok


# -------------------------------------------------------------------- lookup


def accounts_for(region: str) -> list[dict[str, Any]]:
    backend = "global" if region == "global" else "domestic"
    return [item for item in load() if str(item.get("backend")) == backend and _has_token(item)]


def _has_token(entry: dict[str, Any]) -> bool:
    auth = _dict_of(entry.get("auth"))
    return bool(str(auth.get("accessToken") or ""))


def set_active(account_id: str) -> bool:
    """标记"用哪个账号"。存在自己的存储里，桥接不在也能切换。"""
    accounts = load()
    hit = False
    for entry in accounts:
        entry["active"] = entry.get("id") == account_id
        hit = hit or entry["active"]
    if not hit:
        return False
    return save(accounts)


def active_id() -> str:
    for entry in load():
        if entry.get("active"):
            return str(entry.get("id") or "")
    return ""


def active(region: str | None = None) -> dict[str, Any] | None:
    """挑一个可用账号：优先已登录、且尽量先续期到期的那个。"""
    entries = load()
    if not entries:
        result = seed()
        if result.get("ok"):
            entries = load()
    if region:
        entries = [item for item in entries if str(item.get("backend")) == ("global" if region == "global" else "domestic")]
    entries = [item for item in entries if _has_token(item)]
    if not entries:
        return None
    marked = [item for item in entries if item.get("active")]
    if marked:
        entries = marked + [item for item in entries if not item.get("active")]
    for entry in entries:
        if needs_refresh(entry):
            refresh_and_save(entry)
            break
    return entries[0]


def describe() -> str:
    """一行状态：几个账号、哪个区域、最近一次续期结果。不带 token。"""
    entries = load()
    if not entries:
        return "自有凭据：空（尚未从桥接导入）"
    cn = sum(1 for item in entries if item.get("backend") != "global")
    gl = len(entries) - cn
    refreshed = max((int(item.get("refreshed_at") or 0) for item in entries), default=0)
    when = time.strftime("%m-%d %H:%M", time.localtime(refreshed)) if refreshed else "从未"
    errors = [item for item in entries if item.get("last_error")]
    tail = f"，最近失败 {len(errors)} 个（{errors[0].get('last_error')}）" if errors else ""
    return f"自有凭据：国内 {cn} 个 / 国际 {gl} 个，最近续期 {when}{tail}"


def delete_account(account_id: str) -> dict[str, Any]:
    """Remove one account from the store. Returns {ok, removed, error?}.

    This was `bridge.delete_account` — an HTTP call to the 8790 proxy so IT could forget the account.
    The store is ours now, so removing an account is a local write. The answer keeps the shape the
    route wraps: ody carries the detail, ok the verdict.
    """
    key = str(account_id or "").strip()
    if not key:
        return {"ok": False, "error": "accountId is required", "body": {"error": "accountId is required"}}
    accounts = load()
    kept = [entry for entry in accounts if str(entry.get("id") or "") != key]
    if len(kept) == len(accounts):
        return {"ok": False, "removed": 0,
                "error": f"no account {key}", "body": {"error": f"no account {key}"}}
    if not save(kept):
        return {"ok": False, "removed": 0, "error": "the store could not be written",
                "body": {"error": "the store could not be written"}}
    # Clearing the active mark matters: leaving it pointing at a removed id makes the next read
    # report an account that no longer exists.
    if active_id() == key:
        try:
            set_active("")
        except Exception:  # noqa: BLE001 - a stale active mark is better than a failed delete
            pass
    return {"ok": True, "removed": 1, "body": {"removed": 1, "id": key}}
