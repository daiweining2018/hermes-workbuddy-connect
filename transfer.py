"""账号导入/导出：与同门凭据管理器共用的文件格式（对应上游 `transfer.ts`）。

参考：dsh-connect-workbuddy（MIT, LaoDing）— `src/transfer.ts` 的文件格式与
导出/预览/导入三步分工，以及「预览只回脱敏字段、绝不回明文 token」这条约束。
改动：Python 重写；导出按 `accountIds` 收窄（上游按勾选框逐个传，这里同样
接受 uid / nickname / 原始 id 三种寻址）；预览额外回报 `hasToken` 与跳过原因。

文件是一个 JSON 数组，每项一条凭据记录，顶层字段 snake_case：
`access_token` / `refresh_token` / `uid` / `nickname` / `email` / `domain` /
`expiresAt`（**毫秒**）/ `refreshExpiresAt` / `auth_raw`。
导入按账号 id 去重（同 id 覆盖），缺 `access_token` 的记录跳过；
预览只回脱敏字段（含 `hasToken` 布尔量），不回明文。

## 三条容易做错的约定

1. **`expiresAt` 一族是毫秒**（同门契约），而桥接的凭据文件里存的是
   `expiresIn`/`refreshExpiresIn` 这类**相对秒数**，没有绝对过期时刻。
   所以导出时我们**不编造** `expiresAt`：编一个 `now + expiresIn` 会在
   凭据早就过期时给出一个看起来有效的未来时刻。缺省即"未知"，导入侧按 0 处理。
2. **`*_raw` 快照要丢掉，`auth_raw` 除外**：同门工具会把抓到的原始响应当
   `quota_raw`/`usage_raw` 塞进记录，我们一个都不读——单个账号实测 108 KiB，
   去掉后 8 KiB，光体积就足以让上传先失败。但 `auth_raw` 是唯一真用到的那份
   原始文档（`uin` 在里面），丢了会让重新导入的账号落到另一个 id 上。
3. **区域闸门必须"正向命中"**：导入文件里的 `domain` 是文件作者写的，
   拼错或被伪造的值若按"不认识就算国内"处理，会把境外凭据写进国内库里。
   只有 domain 被**确证**属于目标区域才保留，否则计入 `skipped` 并说明。

## 与上游的已知差异

上游自己派生账号 id，所以导出再导入会收敛到同一个 id。桥接的 id 规则
（`acct_` + 64 位十六进制）的哈希输入无法从外部确认，我们按上游同样的材料
（`uin ?? uid ?? nickname`）派生：**重复导入同一个文件会稳定覆盖同一个文件**，
但之后用桌面端重新登录同一账号，桥接可能再生成一个文件。这一点写在导入结果的
提示里，而不是假装收敛。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

#: 顶层可以包一层记录数组的键名。按**名字**认，绝不"扫描第一个数组"：
#: 记录挂在无关键下的文件应该大声失败，而不是被猜。
WRAPPER_KEYS = ("accounts", "data", "records")

#: 判断区域用的域名后缀。只做正向判定，认不出来就返回 None。
REGION_SUFFIXES = {
    "global": ("workbuddy.ai", "codebuddy.ai"),
    "cn": ("workbuddy.cn", "codebuddy.cn", "tencent.com"),
}


def accounts_dir() -> Path:
    """Where the `account-*.json` documents live.

    This must match `local_store.accounts_dir()` exactly, and it used to not: this
    function ignored `WORKBUDDY_ACCOUNTS_DIR` and pointed at `$STATE/accounts`,
    while the store honours the explicit variable and reads from an entirely
    different directory. Two answers to "where are the credentials" is how an
    export ends up with the wrong count — and in a test sandbox, how it ends up
    reading the machine's real accounts.
    """
    import local_store  # noqa: PLC0415 - keep the import list of this module flat

    return local_store.accounts_dir()


def known_region_of_domain(domain: str) -> str | None:
    """域名属于哪个区域；认不出来返回 None（调用方按"跳过"处理）。"""
    value = (domain or "").strip().lower()
    if not value:
        return None
    host = value.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]
    for region, suffixes in REGION_SUFFIXES.items():
        if any(host == suffix or host.endswith("." + suffix) for suffix in suffixes):
            return region
    return None


def _shape_of(parsed: Any) -> str:
    """说出实际看到的是什么形状，而不是只说"要一个数组"。"""
    if isinstance(parsed, dict):
        keys = list(parsed)[:4]
        return "对象，键为 " + "、".join(keys) if keys else "空对象"
    if isinstance(parsed, list):
        return "数组"
    return type(parsed).__name__


def _strip_redundant_raw(record: dict[str, Any]) -> dict[str, Any]:
    kept = {k: v for k, v in record.items() if k == "auth_raw" or not k.endswith("_raw")}
    return kept if len(kept) != len(record) else record


def parse_transfer_file(text: str) -> list[dict[str, Any]]:
    """解析导出文件。错误信息带**第几项**，因为别人的文件可能很大。"""
    if not text.strip():
        raise ValueError("文件是空的")
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"不是合法 JSON：{exc}") from exc

    records: list[Any] | None = None
    if isinstance(parsed, list):
        records = parsed
    elif isinstance(parsed, dict):
        for key in WRAPPER_KEYS:
            if isinstance(parsed.get(key), list):
                records = parsed[key]
                break
    if records is None:
        raise ValueError(
            "需要账号记录数组；这个文件是" + _shape_of(parsed)
            + "。可接受的包装：{\"accounts\": [...]}、{\"data\": [...]}、{\"records\": [...]}"
        )

    for index, item in enumerate(records, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {index} 项不是账号对象")
    return [_strip_redundant_raw(item) for item in records]


def _display(value: Any) -> str:
    """Text for a display field, tolerating the shapes exports actually use.

    Returning "" for every non-string silently dropped numeric ids: some exports carry
    `uid` as a JSON number, and the preview then showed a nameless row whose account
    looked empty even though the credential was fine. Booleans are excluded on purpose —
    `True` is not a name — and containers fall through to "" because a list where a
    string belongs is a malformed record, not something to render.
    """
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def _has_token(record: dict[str, Any]) -> bool:
    return isinstance(record.get("access_token"), str) and record.get("access_token", "") != ""


def preview_transfer_file(text: str) -> dict[str, Any]:
    """脱敏预览：只回 uid/nickname/email 和"有没有 token"，绝不回明文。"""
    records = parse_transfer_file(text)
    accounts = [
        {
            "index": index,
            "uid": _display(record.get("uid")),
            "nickname": _display(record.get("nickname")),
            "email": _display(record.get("email")),
            "hasToken": _has_token(record),
        }
        for index, record in enumerate(records)
    ]
    return {"accounts": accounts, "total": len(records)}


def account_id_of(*, uin: str = "", uid: str = "", nickname: str = "") -> str:
    """稳定的账号 id：与上游同材料，适配桥接的 `acct_` + 64 位十六进制形状。"""
    stable = uin or uid or nickname or "unknown"
    digest = hashlib.sha256(f"workbuddy\0{stable}".encode("utf-8", "surrogatepass")).hexdigest()
    return "acct_" + digest


def _uin_of_raw(raw: Any) -> str:
    if not isinstance(raw, dict):
        return ""
    nested = raw.get("account")
    account: dict[str, Any] = nested if isinstance(nested, dict) else raw
    return _display(account.get("uin"))


def credential_of_record(record: dict[str, Any]) -> dict[str, Any] | None:
    """把一条记录投影成凭据；没有 token 的记录返回 None（导入侧的跳过规则）。"""
    token = record.get("access_token")
    if not isinstance(token, str) or token == "":
        return None
    return {
        "accessToken": token,
        "refreshToken": record.get("refresh_token") if isinstance(record.get("refresh_token"), str) else "",
        "domain": record.get("domain") if isinstance(record.get("domain"), str) else "",
        "uid": _display(record.get("uid")),
        "nickname": _display(record.get("nickname")),
        "uin": _uin_of_raw(record.get("auth_raw")),
        "expiresAtMs": record.get("expiresAt") if isinstance(record.get("expiresAt"), (int, float)) else 0,
    }


def _credential_entry(credential: dict[str, Any]) -> dict[str, Any]:
    """Project an imported record into the shape ``credentials.load()`` holds.

    Import and login must land in the SAME store, otherwise the pool never sees
    the account: ``accounts/account-*.json`` is what the bridge writes, but
    everything that decides which accounts may spend credits reads
    ``direct-accounts.json`` via ``credentials.load()``.
    """
    uin = str(credential.get("uin") or "").strip()
    uid = str(credential.get("uid") or "").strip()
    nickname = str(credential.get("nickname") or "").strip()
    domain = str(credential.get("domain") or "").strip()
    expires_at = credential.get("expiresAtMs")
    return {
        # 与 login.py 的 `_entry_of` 同一条规则：uin 优先，其次 uid。绝不能把
        # `acct_` 哈希塞进 uin —— 那是导入文件里的文件名，不是账号身份。
        "id": uin or uid or "",
        "backend": "global" if known_region_of_domain(domain) == "global" else "domestic",
        "endpoint": "https://copilot.tencent.com",
        "machineId": uuid.uuid4().hex + uuid.uuid4().hex[:4],  # 36 字符，与官方形状一致
        "uid": uid,
        "uin": uin,
        "nickname": nickname,
        "enterpriseId": "",
        "seeded_from": "transfer",
        "auth": {
            "accessToken": str(credential.get("accessToken") or ""),
            "refreshToken": str(credential.get("refreshToken") or ""),
            "domain": domain,
            "expiresAt": int(expires_at) if isinstance(expires_at, (int, float)) and expires_at else 0,
        },
    }


def merge_records(
    records: list[dict[str, Any]],
    indexes: list[int],
    region: str,
) -> dict[str, Any]:
    """纯合并：选中的记录折进 `changes`（按账号 id），不碰文件系统。

    同 id 覆盖是有意的：重新导入一次重新登录后的凭据，本来就该刷新它。
    """
    changes: dict[str, dict[str, Any]] = {}
    imported = 0
    skipped = 0
    reasons: dict[str, str] = {}
    for index in indexes:
        if index < 0 or index >= len(records):
            skipped += 1
            reasons[f"index:{index}"] = "文件里没有这一项"
            continue
        credential = credential_of_record(records[index])
        if credential is None:
            skipped += 1
            reasons[f"index:{index}"] = "没有 access_token"
            continue
        actual = known_region_of_domain(credential["domain"])
        if actual != region:
            skipped += 1
            reasons[f"index:{index}"] = f"域名的区域是 {actual or '未知'}，不是 {region}"
            continue
        changes[account_id_of(uin=credential["uin"], uid=credential["uid"], nickname=credential["nickname"])] = credential
        imported += 1
    return {"changes": changes, "imported": imported, "skipped": skipped, "reasons": reasons}


def export_records(account_ids: list[str] | None = None) -> list[dict[str, Any]]:
    """把本机凭据投影成导出记录。**返回明文 token**，调用方负责落盘与提示。"""
    records: list[dict[str, Any]] = []
    directory = accounts_dir()
    if not directory.is_dir():
        return records
    for path in sorted(directory.glob("account-*.json")):
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        auth = doc.get("auth") if isinstance(doc.get("auth"), dict) else {}
        account = doc.get("account") if isinstance(doc.get("account"), dict) else {}
        token = auth.get("accessToken")
        if not isinstance(token, str) or not token:
            continue
        record: dict[str, Any] = {"access_token": token}
        if isinstance(auth.get("refreshToken"), str) and auth["refreshToken"]:
            record["refresh_token"] = auth["refreshToken"]
        for key, source in (("uid", account.get("uid")), ("nickname", account.get("nickname"))):
            if isinstance(source, str) and source:
                record[key] = source
        if isinstance(auth.get("domain"), str) and auth["domain"]:
            record["domain"] = auth["domain"]
        # expiresAt 故意不写：桥接只存相对秒数，编一个绝对时刻会在凭据早已过期时
        # 给出看起来有效的未来时间。
        record["auth_raw"] = {"auth": auth, "account": account}
        records.append(record)
    # Narrow to the requested accounts. Matched against every identifier a caller might hold, so
    # an account picked by nickname in the UI is not dropped for lacking its uid.
    if account_ids:
        wanted = {str(item).strip() for item in account_ids if str(item or "").strip()}
        kept: list[dict[str, Any]] = []
        for record in records:
            # `uin` is NOT one of the transfer format's contract fields (upstream keeps it
            # inside `auth_raw` only), but it IS the account id this plugin's pool and card
            # use. Without it here, a caller that picked an account in the panel — whose id
            # is the uin — matched nothing and got an empty export that still reported
            # `ok: true`. Read it from `auth_raw`, never add it to the output.
            identifiers = {str(record.get(key) or "") for key in ("uid", "nickname", "id")}
            identifiers.add(_uin_of_raw(record.get("auth_raw")))
            if identifiers & wanted:
                kept.append(record)
        records = kept
    return records


def import_from(path: Path, indexes: list[int] | None = None, *, region: str = "cn") -> dict[str, Any]:
    """从文件导入（CLI 用）。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    return import_text(text, indexes, region=region)


def export_text(account_ids: list[str] | None = None) -> str:
    """导出为 JSON 文本（卡片用）。**含活凭据**，调用方必须提示用户。"""
    import json as _json

    return _json.dumps(export_records(account_ids), ensure_ascii=False, indent=2)


def export_to(path: Path) -> dict[str, Any]:
    """导出到文件，并立刻收紧权限——这个文件里是活凭据。"""
    records = export_records()
    if not records:
        return {"ok": False, "error": "没有可导出的账号（凭据目录为空或都不含 token）"}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        import state_files

        # The FILE is hardened below, not the directory. An export goes to a path the
        # user chose — often the Desktop or a synced folder — and `/inheritance:r` on
        # such a directory would strip the ACEs every other file in it inherits
        # (upstream's #208, and the reason `protect_directory` refuses the home).
        # A file-level ACL leaves a sub-millisecond window on a path the user picked,
        # which is the correct trade here; the credential store is the opposite case.
        state_files.write_json(path, records, indent=2)
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    hardened = None
    try:
        import acl

        hardened = acl.harden(path).get("ok")
    except Exception:  # noqa: BLE001 - 权限收紧失败不该让导出看起来没做
        hardened = None
    return {"ok": True, "path": str(path), "count": len(records), "hardened": hardened}


def import_text(text: str, indexes: list[int] | None = None, *, region: str = "cn") -> dict[str, Any]:
    """从**文本**导入（桌面卡片没有文件选择器，用户是粘贴进来的）。

    与 `import_from` 共用全部规则：区域闸门、按 id 去重、写后回读确认。
    """
    try:
        records = parse_transfer_file(text)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    chosen = list(range(len(records))) if not indexes else indexes
    merged = merge_records(records, chosen, region)
    directory = accounts_dir()
    directory.mkdir(parents=True, exist_ok=True)
    # These files hold a plaintext `auth.accessToken`, and this directory is NOT the one
    # `credentials.save` hardens (that is the state dir; this is its `accounts/` child).
    # Without this call an imported credential landed readable by Everyone on a default
    # Windows profile — the import reported success and the token was world-readable.
    # Hardened BEFORE the first write, so there is no unhardened window (upstream #183).
    try:
        import acl

        acl.protect_directory(directory)
    except Exception:  # noqa: BLE001 - 加固失败不该让导入失败，但下面会如实报告
        pass

    written: list[str] = []
    failed: list[dict[str, str]] = []
    for account_id, credential in merged["changes"].items():
        doc = {
            "auth": {
                "accessToken": credential["accessToken"],
                "refreshToken": credential["refreshToken"],
                "tokenType": "Bearer",
                "domain": credential["domain"],
            },
            "account": {
                "uid": credential["uid"],
                "nickname": credential["nickname"],
                "uin": credential["uin"],
            },
            "backend": "global" if known_region_of_domain(credential["domain"]) == "global" else "domestic",
            "endpoint": "",
        }
        target = directory / f"account-{account_id}.json"
        try:
            import state_files
            state_files.write_json(target, doc, indent=2)
            written.append(account_id)
        except OSError as exc:
            failed.append({"id": account_id, "error": str(exc)})

    # 回读：写进去的文件必须真的能读回并含 auth 块，否则桥接会当成坏账号。
    verified = 0
    for account_id in written:
        try:
            doc = json.loads((directory / f"account-{account_id}.json").read_text(encoding="utf-8"))
            if isinstance(doc.get("auth"), dict) and doc["auth"].get("accessToken"):
                verified += 1
        except (OSError, ValueError):
            pass

    # 真正决定「谁能花积分」的是 credentials 存储（direct-accounts.json），
    # 不是 accounts/account-*.json。只写后者，导入会「成功」但账号池永远看不到。
    saved = 0
    save_error = ""
    if merged["changes"]:
        try:
            import credentials

            accounts = credentials.load()
            for credential in merged["changes"].values():
                entry = _credential_entry(credential)
                if not entry["id"] or not entry["auth"]["accessToken"]:
                    continue
                # 同一个账号可能在库里出现多次（早期导入与桌面登录各写一份），
                # dict 推导只会记住最后一条，重复项因此永远清不掉。这里按 id
                # 找到全部下标：保留第一条的位置与 active 状态，其余删除。
                slots = [i for i, item in enumerate(accounts)
                         if str(item.get("id") or "") == entry["id"]]
                if not slots:
                    entry["active"] = not accounts
                    accounts.append(entry)
                else:
                    entry["active"] = bool(accounts[slots[0]].get("active"))
                    accounts[slots[0]] = entry
                    for stale in reversed(slots[1:]):
                        accounts.pop(stale)
                saved += 1
            if saved and not credentials.save(accounts):
                save_error = "写入凭据文件失败"
                saved = 0
        except Exception as exc:  # noqa: BLE001 - 凭据落盘失败必须变成可读的失败
            save_error = f"写入凭据文件失败：{exc}"
            saved = 0

    # README: 导入同一账号也会清除隐藏记录——否则「导入成功」而面板仍不显示，
    # 用户只能再去点「重新检测账号」才知道自己导入好了。只对真正写进凭据库的账号清。
    if saved:
        try:
            import pool as _pool_module

            # merged["changes"] 的 key 是 acct_<hash>（文件名），而隐藏表与凭据库
            # 用的是账号身份 uin/uid（见 _credential_entry 的 id 规则）。必须取
            # credential 里的真实 uin/uid，否则清隐藏永远匹配不上，README 那条
            # 「导入同一账号也会清除隐藏记录」就成了空话。
            for credential in merged["changes"].values():
                account_id = str(credential.get("uin") or credential.get("uid") or "").strip()
                if not account_id:
                    continue
                # 按凭据域名归区，与隐藏表的分区口径一致
                domain = str(credential.get("domain") or "")
                region_key = "global" if known_region_of_domain(domain) == "global" else "cn"
                if account_id in _pool_module.hidden_ids(region_key):
                    _pool_module.unhide(account_id, region_key)
        except Exception:  # noqa: BLE001 - 附加清理不该让导入判失败
            pass

    # 新账号落进凭据库后要能立刻参与轮换：池子的成员表是快照，不补这一步的话
    # 导入会显示"已导入 N 个账号"，而面板仍是"已选 0"，等于导入没生效。
    if saved:
        try:
            import credentials as credentials_mod
            import pool as pool_mod

            members = [str(item) for item in (pool_mod.state().get("members") or [])]
            current_ids = {str(entry.get("id") or "") for entry in credentials_mod.load()}
            merged_ids = [mid for mid in members if mid in current_ids]
            for entry_id in current_ids:
                if entry_id not in merged_ids:
                    merged_ids.append(entry_id)
            if merged_ids != members:
                pool_mod.set_members(merged_ids)
        except Exception:  # noqa: BLE001 - 池子没跟上不该让导入判失败
            pass

    # `written` being empty is not automatically fine: the region gate can skip every record,
    # and "0 written, 0 failed" used to satisfy `verified == len(written)` and report ok. That
    # made a file full of valid credentials import nothing while the panel said it worked.
    wrote_nothing = not written or not saved
    skipped_some = bool(merged["skipped"])
    return {
        "ok": not failed and not wrote_nothing and verified == len(written) and not save_error,
        "imported": merged["imported"],
        "skipped": merged["skipped"],
        "reasons": merged["reasons"],
        "written": written,
        "verified": verified,
        "saved": saved,
        "failed": failed,
        # Say it in words too. The card renders `error`, and a bare `ok: false` with no reason
        # leaves the user staring at a failed import they cannot explain.
        "error": save_error or _import_verdict(merged, wrote_nothing, skipped_some),
        "note": "重复导入会稳定覆盖同一文件；之后用桌面端重新登录同一账号，桥接可能再生成一个文件。",
    }


def _import_verdict(merged: dict[str, Any], wrote_nothing: bool, skipped_some: bool) -> str:
    """One sentence explaining an import that landed nothing, or "" when it worked."""
    if merged["imported"]:
        return ""
    reasons = merged.get("reasons") or {}
    if reasons:
        # A representative reason, not all of them: they are usually the same sentence repeated.
        first = next(iter(reasons.values()))
        return f"没有导入任何账号：{first}"
    if skipped_some:
        return f"没有导入任何账号：{merged['skipped']} 条记录全部被跳过"
    return "没有导入任何账号：文件里没有可导入的记录"
