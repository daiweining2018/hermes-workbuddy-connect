"""The account pool: which accounts are in play, in what order, and what may be done to them.

Two small files, both in ``~/.workbuddy2api`` next to the bridge's own store,
because that directory is the one place the plugin, the bridge and the desktop
app already agree on::

    pool.json         {"enabled": false, "members": [], "order": "available"}
    pool-hidden.json  {"hidden": ["acct_..."]}

``members`` starts empty on purpose: having a login on this machine is not the
same decision as spending that account's credits. ``hidden`` is a view, never a
deletion — no credential file is ever touched from here.

Every function is safe to call when the bridge is down: reads degrade to an
empty pool, writes still land in the two JSON files above.

Stdlib only, like the rest of the Python half.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import time
from pathlib import Path
from typing import Any, Iterable

import daily_done
import upstream

ORDERS = ("available", "expiring", "credits", "newest")
DEFAULT_ORDER = "available"


# ── paths & tiny JSON store ───────────────────────────────────────────────────

import local_store

def root() -> Path:
    """The bridge's home: where its account store already lives.

    ``WORKBUDDY_STATE_DIR`` wins, like every other module in this repo. Without it a
    test sandbox that redirects ``credentials`` and ``transfer`` still wrote *this*
    module's files into the user's real ``~/.workbuddy2api`` — that is how fabricated
    accounts ended up in the live pool and the panel showed accounts that never existed.
    """
    override = os.environ.get("WORKBUDDY_STATE_DIR")
    if override:
        return Path(override)
    return Path.home() / ".workbuddy2api"


#: The two upstream regions. Each has its own pool: the accounts behind them are
#: different upstream stacks, so a member list shared between them would tick an
#: account into a pool whose models it cannot serve.
REGIONS = ("cn", "global")
DEFAULT_REGION = "cn"


def normalize_region(value: Any) -> str:
    """Any spelling of a region to one of :data:`REGIONS`; unknown reads as ``cn``.

    A card posts ``"domestic"``, an older client posts ``""``, the shim header
    says ``"global"``. Mapping them here keeps one canonical name in the files and
    stops a stray value from creating a third, empty pool.
    """
    text = str(value or "").strip().lower()
    return "global" if text in ("global", "intl", "international", "overseas") else DEFAULT_REGION


def state_path(region: Any = None) -> Path:
    """Pool settings file for one region.

    Called with no region it answers the default region's file. A region-aware caller
    passes one and gets its own file, so ticking an account in the domestic pool can
    never move the international one.

    The pre-region code kept everything in a single ``pool.json``. That file is adopted
    by the default region on first read — see ``_adopt_legacy``. Without that step a
    user who had the pool ON before this change would find it OFF afterwards, with
    their member list silently gone: the settings would appear to have been reset by
    an upgrade that was only supposed to add a region split.
    """
    return root() / f"pool-{normalize_region(region)}.json"


def _adopt_legacy(region: Any = None) -> None:
    """Move a pre-region ``pool.json`` into the default region's file, once.

    Only the default region adopts it: the legacy file describes the domestic pool
    (the only one that existed), so copying it into the international pool would
    invent members that region never had. The legacy file is left in place as a
    backup rather than deleted — a silent data loss is worse than a stale file.
    """
    if normalize_region(region) != DEFAULT_REGION:
        return
    legacy = root() / "pool.json"
    target = state_path(DEFAULT_REGION)
    try:
        if not legacy.exists():
            return
        payload = _load(legacy)
        # A target that exists but carries no members is not a real configuration —
        # it is the empty file an earlier run left behind. Refusing to adopt in that
        # case strands the user's actual member list in the legacy file forever: the
        # pool reads as enabled-but-empty, so failover silently never engages, which
        # is exactly what "I ticked the accounts and nothing happened" looked like.
        if target.exists():
            existing = _load(target)
            if isinstance(existing, dict) and _clean_ids(existing.get("members") or []):
                return
            if not isinstance(payload, dict) or not _clean_ids(payload.get("members") or []):
                return
        if not isinstance(payload, dict) or not payload:
            return
        # Through `_store`, not `write_text`: the card and the CLI can both write this
        # file, and a plain write is not atomic. The adoption is a real save, so it goes
        # through the same path every other save uses.
        #
        # Only the member list is adopted onto an existing file. The legacy file's
        # `enabled` describes the pool as it was when that file was written; copying it
        # over would turn a pool the user has since switched ON back OFF, which is the
        # same silent-disable bug in the other direction.
        if target.exists() and isinstance(existing, dict):
            merged = dict(existing)
            merged["members"] = _clean_ids(payload.get("members") or [])
            payload = merged
        _store(target, payload)
    except Exception:  # noqa: BLE001 - a failed adoption must not break reading
        return


def hidden_path(region: Any = None) -> Path:
    """Hidden-account list, kept apart so a reset of one never clears the other."""
    return root() / f"pool-hidden-{normalize_region(region)}.json"


#: Measured probe facts per account. Separate file from the settings on purpose:
#: a measurement is an observation, not a decision, so saving preferences must
#: never overwrite it and vice versa. Upstream keeps the same split
#: (`.workbuddy-pool.<region>.json` beside the settings).
PROBE_FORMAT = 1


def probes_path(region: Any = None) -> Path:
    """Recorded measurements, per region.

    Kept per region for the same reason the members are: a 429 measured against the
    domestic upstream says nothing about the international one, and sharing the file
    would bench an account that never failed.
    """
    return root() / f"pool-probes-{normalize_region(region)}.json"


def _load_probes(region: Any = None) -> dict[str, dict[str, Any]]:
    raw = _load(probes_path(region))
    accounts = raw.get("accounts")
    return accounts if isinstance(accounts, dict) else {}


def is_transport_failure(result: Any) -> bool:
    """Whether this row says more about our connection than about the account.

    `status == 0` is what `urllib` leaves when the request never reached a server; an
    unreadable credential is local too. Neither is evidence that the account is bad, and
    treating them as failures makes one network blip bench a healthy account for the whole
    cooldown.
    """
    if not isinstance(result, dict):
        return False
    # An explicit flag wins: the caller that knows (a request-path failure) states it,
    # and a caller that does not (a probe result with no status) must not be guessed at.
    if isinstance(result.get("transport"), bool):
        return bool(result["transport"])
    status = result.get("status")
    if status == 0:
        return True
    reason = str(result.get("reason") or result.get("error") or "").lower()
    if any(word in reason for word in ("timed out", "timeout", "connection", "unreachable")):
        return True
    if status is None and not reason:
        # Nothing to go on at all: no status, no reason. That is not evidence of a
        # network problem either, but it is also not evidence against the account, and
        # benching on no information is the worse mistake. The real request path always
        # states `transport` explicitly, so this branch only covers unknown callers.
        return True
    # A status-less failure that names a reason IS a real failure. Treating every
    # status-less result as transport meant a 429 recorded from the request path never
    # benched the account, so the cooldown silently never applied.
    return False


def record_probe(account_id: str, result: dict[str, Any], *, source: str = "test",
                 region: Any = None) -> dict[str, Any]:
    """Remember one probe outcome so later reads do not have to re-measure.

    The card shows a probe line long after the request that produced it, and
    `rank()`/`suggest()` want to demote an account that just failed — both need
    the result to outlive the HTTP call. Nothing here is a token or a balance:
    outcome, when, why, and the retry time if the upstream stated one.

    A later success clears a recorded cooldown, but a stale success must not erase
    a fresh failure: when both carry a timestamp, the newer one wins.
    """
    import time as _time

    account_key = str(account_id or "").strip()
    if not account_key:
        return {}
    store = _load_probes(region)
    previous = store.get(account_key)
    if not isinstance(previous, dict):
        previous = {}
    now = _time.time()

    outcome = "ok" if result.get("ok") else "fail"
    retry_at = result.get("retry_at") or result.get("retryAt")
    transport = is_transport_failure(result)
    record = {
        "outcome": outcome,
        "at": int(now),
        "source": source,
        # Kept so a later reader does not have to re-derive it from the status.
        "transport": transport,
        "reason": result.get("reason") or result.get("error") or "",
        "retry_at": retry_at or None,
        "model": result.get("model") or "",
    }
    # A SUCCESS owns no cooldown. Upstream's `mergePoolProbe` is explicit about this:
    # a success never inherits an older record's `retry_atMs`, and any time it carries
    # is dropped too, because "a success is not waiting for anything". The previous
    # rule here was the reverse — a success arriving within 60 s of a failure was
    # thrown away — so an account that had recovered stayed benched until the old
    # retry time passed, which is exactly the stale "之后可再用" this must not show.
    if outcome == "ok":
        record["retry_at"] = None
    elif not record["retry_at"] and previous.get("outcome") == "fail":
        # A failure that states no time inherits a still-FUTURE one from the record it
        # replaces: the absence of a time is not a statement that the cooldown is over.
        inherited = previous.get("retry_at")
        if isinstance(inherited, (int, float)) and float(inherited) > now:
            record["retry_at"] = inherited
    store[account_key] = record
    _store(probes_path(region), {"version": PROBE_FORMAT, "accounts": store})
    return record


def probes(region: Any = None) -> dict[str, dict[str, Any]]:
    """Every recorded probe fact for one region, keyed by account id (empty when none)."""
    return _load_probes(region)


def _load(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _store(path: Path, data: dict[str, Any]) -> None:
    """Write through a unique sibling temp file: the card and the CLI may both write.

    A FIXED `<name>.tmp` sibling is not safe for that: two writers collide on the same temp
    name, so one can replace the destination with the other's bytes — a lost update that
    looks like a successful write. `state_files.write_json` uses `mkstemp` (a unique name),
    `fsync`s before the rename, and removes its temp file on failure, so the last writer
    wins with ITS own content rather than with somebody else's.
    """
    import state_files

    state_files.write_json(path, data, indent=1)


def _clean_ids(values: Iterable[Any]) -> list[str]:
    """Strings only, no blanks, no duplicates, the caller's order kept."""
    out: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in out:
            out.append(text)
    return out


# ── membership & settings ─────────────────────────────────────────────────────

def state(region: Any = None) -> dict[str, Any]:
    """The persisted settings for one region, always in canonical shape (never raises)."""
    _adopt_legacy(region)
    raw = _load(state_path(region))
    members = raw.get("members")
    order = raw.get("order")
    manual = raw.get("orderAccountIds")
    return {
        "enabled": bool(raw.get("enabled")),
        "members": _clean_ids(members if isinstance(members, list) else []),
        # 空成员表有两种含义，文件里必须能分开：「用户从没表态过」和「用户明确
        # 一个都不要」。只凭 `members: []` 无法区分——安装时写下的默认值是空数组，
        # 用户点「全不选」写下的也是空数组，于是面板永远显示"已选 0 / N"，而
        # 批量报到和轮换全部拒绝，用户根本走不到能勾选的那一步。
        # 标记只在用户真的动过勾选时置位；缺键/False 一律按"没表态"处理。
        "membersDecided": bool(raw.get("membersDecided")),
        "order": order if order in ORDERS else DEFAULT_ORDER,
        # Empty means "let the policy decide"; non-empty is the user's explicit
        # priority. Kept beside `order` rather than replacing it.
        "orderAccountIds": _clean_ids(manual if isinstance(manual, list) else []),
        # Which account the user picked by hand. Only consulted while the pool is
        # OFF: with the pool on the ranking decides, and a dropdown that changes
        # nothing is worse than no dropdown at all.
        "selected": str(raw.get("selected") or ""),
    }


def set_members(ids: Iterable[Any], region: Any = None) -> dict[str, Any]:
    """Replace the member list. Membership is a decision, not a discovery.

    This is the ONLY writer of ``membersDecided``: reaching it means a human
    ticked or unticked something, so an empty list here really is "none of them".
    """
    current = state(region)
    current["members"] = _clean_ids(ids)
    current["membersDecided"] = True
    _store(state_path(region), current)
    return current


def set_selected(account_id: Any, region: Any = None) -> dict[str, Any]:
    """Remember the account the user chose by hand, for the pool-off path.

    Never consulted while the pool is on: that path is decided by :func:`rank`.
    The choice is also written back to the credential store, so a request that
    never looks at the pool still lands on it.
    """
    current = state(region)
    wanted = str(account_id or "").strip()
    current["selected"] = wanted
    _store(state_path(region), current)
    if wanted:
        try:
            upstream.activate_account(wanted)
        except Exception:  # noqa: BLE001 - keeping the saved choice still matters
            pass
    return current


def set_order(order: str, region: Any = None) -> dict[str, Any]:
    """Set the sort key; anything unrecognised falls back to ``available``."""
    current = state(region)
    current["order"] = order if order in ORDERS else DEFAULT_ORDER
    _store(state_path(region), current)
    return current


def set_enabled(enabled: bool, region: Any = None) -> dict[str, Any]:
    """Turn the pool on or off — the switch the card's batch buttons read."""
    current = state(region)
    current["enabled"] = bool(enabled)
    _store(state_path(region), current)
    return current


def set_manual_order(ids: Iterable[Any], region: Any = None) -> dict[str, Any]:
    """Persist the user's explicit priority order; empty hands ordering back.

    Upstream carries this as `orderAccountIds` and it must not be confused with
    `order` (the automatic policy: available/expiring/credits/newest). Both can
    exist at once — an explicit order wins while it is non-empty, and clearing it
    returns the pool to the policy. Storing them in one field is what made the
    earlier design unable to express "manual" at all.
    """
    current = state(region)
    current["orderAccountIds"] = _clean_ids(ids)
    _store(state_path(region), current)
    return current


def manual_order(region: Any = None) -> list[str]:
    """The saved explicit order, or an empty list when the policy decides."""
    raw = _load(state_path(region)).get("orderAccountIds")
    return _clean_ids(raw if isinstance(raw, list) else [])


def apply_manual_order(rows: list[dict[str, Any]], region: Any = None) -> list[dict[str, Any]]:
    """Sort *rows* by the saved order, keeping unlisted rows after the listed ones.

    An account that has been ordered keeps that slot even while it is unlisted
    today (it may be temporarily hidden); rows the user never placed follow in
    their existing order, so adding an account never reshuffles the rest.
    """
    order = manual_order(region)
    if not order:
        return rows
    rank = {account_id: index for index, account_id in enumerate(order)}
    fallback = len(order)
    return sorted(rows, key=lambda row: rank.get(str(row.get("id") or ""), fallback))


# ── hiding (delete = hide) ────────────────────────────────────────────────────

def reconcile(region: Any = None) -> dict[str, Any]:
    """把成员表对齐到当前账号 id，并如实报告丢了什么。

    桥接时代成员记的是 `acct_<sha256>` 形式的 id；直连之后我们的 id 是 `uin`
    （见 credentials.py）。两套 id 之间没有可推导的映射，所以**不能猜**：
    认不出来的成员直接丢掉，并在返回值里说明——否则池子会永远"有成员但谁都不匹配"，
    表现为"勾了却不参与轮换"。

    `region` 必须跟随调用方。此前这里全程硬编码默认区域：状态文件读的是国内版的，
    凭据表读的也是国内版的，于是国际版面板拿国内版的 8 个成员去比国际版账号，
    一个都对不上，整批渲染成「失效成员」——用户看到的是 8 个假阳性，点「移出」
    又只能一个个删，删的其实是国内版成员表在国际版界面上的投影。分区之后，
    每个区域只和自己区域比。
    """
    current = state(region)
    members = [str(item) for item in current.get("members") or []]
    known: set[str] = set()
    try:
        import credentials

        # Region-matched, but NOT filtered on a live token. `accounts_for` applies both,
        # and the token half is wrong for this question: reconcile asks "does this id
        # still exist here", not "is it currently able to serve". An account whose token
        # is being refreshed, or which is momentarily unauthorised, is still an account —
        # dropping it from the member list would silently unsubscribe a user because of a
        # transient auth state, and they would never learn it happened.
        #
        # The region half is what fixes the false 「失效成员」 on the international card:
        # before, the domestic store was compared against international rows.
        backend = "global" if region == "global" else "domestic"
        known = {str(entry.get("id") or "") for entry in credentials.load()
                 if str(entry.get("backend") or "domestic") == backend}
    except Exception:  # noqa: BLE001
        known = set()

    # 缺键时全选，是给老版本文件补默认值；而"有键但空"要不要保留，取决于
    # `membersDecided`：用户点了全不选 → 尊重；从没动过勾选 → 补齐。
    # 过去只看键存在与否，于是安装默认写下的空数组被当成用户的明确决定，
    # 面板恒显示"已选 0 / N"，用户又没有可点的入口走出来。
    if not members:
        if not current.get("membersDecided") and known:
            seeded = sorted(known)
            # 这里**不能**走 `set_members`：那个函数是"人类动过勾选"的唯一入口，
            # 会置 `membersDecided`。自动补齐若借它落盘，就等于把系统的决定
            # 记成用户的决定，用户下次点"全不选"又会被当成没表态重新填满。
            current["members"] = seeded
            _store(state_path(region), current)
            return {"ok": True, "changed": True, "members": seeded,
                    "note": "首次使用：已默认勾选账号池里的全部账号"}

    if not members:
        return {"ok": True, "changed": False, "members": []}
    if not known:
        return {"ok": True, "changed": False, "members": members, "note": "读不到自有凭据，暂不对齐"}
    kept = [member for member in members if member in known]
    dropped = [member for member in members if member not in known]
    if dropped:
        # 同样绕开 `set_members`：删掉对不上号的旧 id 是整理，不是用户改主意。
        current["members"] = kept
        _store(state_path(region), current)
    return {"ok": True, "changed": bool(dropped), "members": kept, "dropped": dropped,
            "note": "旧成员 id 无法对应到当前账号，已移除；请在面板重新勾选" if dropped else ""}


def hidden_ids(region: Any = None) -> list[str]:
    """Account ids currently hidden from every pool surface.

    `hidden_path` has been per-region for a while, but this read was not: it always
    opened the default region's file. Hiding an account in one region therefore
    appeared to hide it in the other — and worse, the two cards reported the same list
    while only one of them was rewriting it.
    """
    raw = _load(hidden_path(region))
    hidden = raw.get("hidden")
    return _clean_ids(hidden if isinstance(hidden, list) else [])


def hide(account_id: str, region: Any = None) -> list[str]:
    """Hide one account. The bridge's credential file stays exactly where it is.

    Deleting the login would also delete it from the desktop app, which is a
    different (and much harder to undo) decision than "don't show this here".
    """
    ids = hidden_ids(region)
    text = str(account_id or "").strip()
    if text and text not in ids:
        ids.append(text)
        _store(hidden_path(region), {"hidden": ids})
    return ids


def unhide(account_id: str, region: Any = None) -> list[str]:
    """Bring a hidden account back into view."""
    text = str(account_id or "").strip()
    ids = [item for item in hidden_ids(region) if item != text]
    _store(hidden_path(region), {"hidden": ids})
    return ids


def _all_rows() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The account payload plus its rows as dicts — bridge-free.

    `upstream.accounts_view()` projects our own credential store into the same
    shape `upstream.accounts_view()` used to answer, so the pool works with the bridge
    process stopped (which is the point: DSH's plugin never spawns one).
    """
    try:
        payload = upstream.accounts_view()
    except Exception as exc:  # noqa: BLE001 - an unreadable store is an error payload, not a crash
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, []
    if not isinstance(payload, dict):
        return {"ok": False, "error": "账号池不可读"}, []
    rows = [row for row in payload.get("accounts") or [] if isinstance(row, dict)]
    return payload, rows


def _annotate(rows: list[dict[str, Any]], *, with_credits: bool = False) -> list[dict[str, Any]]:
    """Enrich account rows with what the ranking actually reads.

    Routing and display MUST go through this same function. `rank()` decides by
    credits and expiry, but `upstream.accounts_view()` does not publish either —
    it only projects the credential store. Feeding raw rows to `rank()` therefore
    sorted by nothing but account id, and the pool spent the wrong account's
    credits while the card appeared to show a ranking. One enricher, one answer.
    """
    balances = _credit_rows(refresh=with_credits)
    annotated: list[dict[str, Any]] = []
    for row in rows:
        account_id = str(row.get("id") or "")
        balance = balances.get(account_id)
        if not isinstance(balance, dict):
            annotated.append(row)
            continue
        # 账本值只在行本身没有这个键时才补上，不能盖掉已有的读数。
        # 平台会随账号列表一起下发 `live_remaining`（哪来的就是哪来的，比如
        # `upstream.accounts_view()` 刚查过一遍）；账本是另一个来源，缓存可能比它旧。
        # 无条件覆盖的后果是：两个来源不一致时，更新的那个被更旧的那个顶掉，而页面
        # 上完全看不出来——数字变了，来源没变。测试也踩到过同一条：夹具里写
        # `live_remaining: 10`，被账本缓存里同 id 的真实余额盖成别的值，排序就翻页了。
        extra: dict[str, Any] = {}
        if "live_remaining" not in row:
            extra["live_remaining"] = balance.get("live_remaining")
        expiry = _pick(balance, "nearest_expiry", "nearest_expiry_at", "nearestExpiry")
        if "nearest_expiry" not in row:
            extra["nearest_expiry"] = expiry
            extra["nearest_expiry_at"] = _moment(expiry)
        package_rows = balance.get("package_rows")
        if isinstance(package_rows, list) and "package_rows" not in row:
            extra["package_rows"] = package_rows
        # WHEN the ledger said so. The balance alone cannot be ranked safely: a number
        # read an hour ago may describe an account that has since been drained, and
        # spending it puts the request on the wrong account with no error anywhere.
        # `_credit_is_fresh` refuses the vote; this stamp is what it reads. The row's own
        # `at` wins over the process-wide mark, because a caller may hand over a snapshot
        # it read at its own time (the dashboard caches one).
        stamp = _pick(balance, "at", "read_at", "readAt") or _CREDIT_READING["at"]
        if stamp is not None:
            extra["credits_read_at"] = float(stamp)
        annotated.append({**row, **extra})
    return annotated


def visible_accounts(*, with_credits: bool = False,
                     region: Any = None) -> dict[str, Any]:
    """``upstream.accounts_view()`` minus the hidden ones, ready to rank.

    Rows come back annotated with the ledger reading (``live_remaining``,
    ``nearest_expiry``) because every caller of this function ranks them, and a
    ranking that cannot see the balance is not a ranking.

    ``region`` decides WHICH region's hide list applies. Omitting it used to read the
    default region's list no matter which pool asked, so an account hidden in the
    domestic pool also vanished from the international one's rotation while that
    panel still listed it — the split this function exists to respect.
    """
    payload, rows = _all_rows()
    try:
        hidden = set(hidden_ids(region))
    except TypeError:
        # A caller (a fixture, an older shim) may have replaced `hidden_ids` with a
        # zero-argument stub. Calling it with a region is still the correct call —
        # swallowing the signature mismatch keeps this function's contract ("drop what
        # is hidden for that region") while tolerating the stub's narrower one.
        hidden = set(hidden_ids())
    kept = [row for row in rows if str(row.get("id") or "") not in hidden]
    return {**payload, "accounts": _annotate(kept, with_credits=with_credits)}


def visible_accounts_for(region: Any = None) -> dict[str, Any]:
    """``visible_accounts`` bound to one region, tolerating a narrow stub.

    The callers that rank (rotation, `suggest`) must pass a region: the hide list is
    per region, and reading the default one for the international pool hides the wrong
    account. A fixture or an older shim may have replaced the function with a
    zero-argument stub, so a signature mismatch falls back to the un-scoped call
    instead of raising — the fallback keeps a real narrow stub working, and a real
    function never takes it.
    """
    try:
        return visible_accounts(region=region)
    except TypeError:
        return visible_accounts()


# ── what may be written on an account ─────────────────────────────────────────

def _nonempty(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return bool(value)


def is_enterprise(account: dict[str, Any]) -> bool:
    """Whether this is an enterprise/education seat.

    Upstream answers every write endpoint for those members with 10001 while its
    read endpoints still list the campaigns as claimable, so "we can see it" must
    never be read as "we can claim it". Accepts both the bridge's flat row and a
    credential file's ``{"account": {...}}`` block.
    """
    if not isinstance(account, dict):
        return False
    for block in (account.get("account"), account):
        if not isinstance(block, dict):
            continue
        for key in ("enterpriseId", "enterprise_id"):
            if _nonempty(block.get(key)):
                return True
    return False


def capabilities(account: dict[str, Any]) -> dict[str, bool]:
    """Which write actions this account can actually complete."""
    enterprise = is_enterprise(account)
    return {"checkin": not enterprise, "benefits": not enterprise}


# ── ordering ──────────────────────────────────────────────────────────────────

_FAR = float("inf")


def _pick(row: dict[str, Any], *keys: str) -> Any:
    """First present, non-None value among several spellings upstream uses."""
    for key in keys:
        if key in row and row[key] is not None:
            return row[key]
    return None


def _moment(value: Any) -> float | None:
    """Epoch seconds from the shapes upstream publishes, or None when unreadable."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if number <= 0:
            return None
        return number / 1000.0 if number > 1e11 else number
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("T", " ")[:19]
    for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return _dt.datetime.strptime(text, pattern).timestamp()
        except ValueError:
            continue
    return None


_INVALID_STATES = {
    "expired", "invalid", "disabled", "revoked", "rate-limited", "rate_limited",
    "cooldown", "cooling",
}


#: Why an account is not usable. A CLOSED vocabulary: the card switches on these, and an
#: unrecognised code must not become a sentence — a caller that does not know the code should show
#: nothing rather than invent a reason.
EXCLUSION_CODES = {
    "credential-invalid": "凭据失效",
    "rate-limited": "被限流",
    "model-cooldown": "模型冷却中",
    "awaiting-retry": "等待重试",
    "status-invalid": "状态无效",
    "refused": "最近请求被拒",
}


def exclusion_text(code: str | None) -> str:
    """The sentence for a code. An unknown code answers "" — not a guess.

    An unknown code reaching the UI as raw text is how a panel ends up showing `status-invalid` to a
    user; showing nothing is the honest failure for a vocabulary this code does not know.
    """
    return EXCLUSION_CODES.get(str(code or "").strip(), "")


def _excluded_reason(row: dict[str, Any], account_id: str, region: Any = None) -> str | None:
    """The exclusion CODE for this account, or None when it is usable.

    A code rather than a sentence: the sentence was a Chinese literal here, so an English card showed
    Chinese, and a free-text reason gives a caller nothing to switch on. `exclusion_text` maps a code
    to its sentence at render time.

    Order matters — the first condition found is the one the user should act on, and a dead credential
    outranks a rate limit because waiting out a limit does not fix a credential.
    """
    if _pick(row, "token_valid", "tokenValid") is False:
        return "credential-invalid"
    if _pick(row, "rate_limited", "rateLimited") is True:
        return "rate-limited"
    if _pick(row, "model_cooldowns", "modelCooldowns"):
        return "model-cooldown"
    if _pick(row, "retry_at", "rate_limited_until", "rateLimitedUntil"):
        return "awaiting-retry"
    status = str(_pick(row, "status", "state") or "").strip().lower()
    if status in _INVALID_STATES:
        return "status-invalid"
    recorded = _load_probes(region).get(account_id) or {}
    if recorded.get("outcome") == "fail":
        if recorded.get("transport"):
            return None  # a network failure says nothing about the account
        return "refused"
    return None



#: How long a recorded failure keeps an account out when the upstream stated no reset time. Fifteen
#: minutes is the shortest interval a rate limiter typically quotes, so it is a floor rather than a
#: guess; a stated retry time always wins.
DEFAULT_FAILURE_COOLDOWN_SECONDS = 900


def _failure_until(recorded: dict[str, Any]) -> float | None:
    """When a recorded failure stops counting, as an epoch second.

    A stated 
etry_at wins: the upstream said when, and replacing a stated time with a fixed
    interval would keep an account out past its own reset.
    """
    stated = recorded.get("retry_at") or recorded.get("retryAt")
    if isinstance(stated, (int, float)) and stated > 0:
        return float(stated)
    started = recorded.get("at")
    if not isinstance(started, (int, float)):
        return None
    return float(started) + DEFAULT_FAILURE_COOLDOWN_SECONDS


def _now() -> float:
    import time as _time

    return _time.time()


def _is_limited(row: dict[str, Any], region: Any = None) -> bool:
    """Whether upstream is refusing this account right now.

    A recorded probe failure counts, because `record_probe` is what an actual request learned.
    A TRANSPORT failure does not: `status == 0` or a timeout says our connection failed, not
    that the account is refused, and treating it as a bench would drop a healthy account from
    the pool for the whole cooldown on the strength of one network blip (upstream's
    `isTransportFailure` draws the same line).
    """
    if _pick(row, "rate_limited", "rateLimited") is True:
        return True
    if _pick(row, "token_valid", "tokenValid") is False:
        return True
    if _pick(row, "model_cooldowns", "modelCooldowns"):
        return True
    if _pick(row, "retry_at", "rate_limited_until", "rateLimitedUntil"):
        return True
    status = str(_pick(row, "status", "state") or "").strip().lower()
    if status in _INVALID_STATES:
        return True
    # A measured refusal from a real request, unless the measurement was about the network.
    account_id = str(_pick(row, "id", "account_id") or "")
    if account_id:
        # The REGION matters: probes are stored per region, so reading the default
        # region's file meant a cooldown recorded against the international upstream
        # was written and then never seen — the account kept serving.
        recorded = _load_probes(region).get(account_id) or {}
        if recorded.get("outcome") == "fail" and not recorded.get("transport"):
            # A failure must EXPIRE. Without this, one probe benched an account for ever: the only
            # escape was a later success replacing the record, and the pool had stopped offering the
            # account, so no later success could arrive.
            until = _failure_until(recorded)
            if until is not None and _now() < until:
                return True

    return False


def _credit_of(row: dict[str, Any]) -> float | None:
    value = _pick(row, "live_remaining", "liveRemaining", "credits_remaining", "remaining", "credits")
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        try:
            value = float(value.replace(",", "").strip())
        except ValueError:
            return None
    if not isinstance(value, (int, float)):
        return None
    return float(value)


def _mtimes() -> dict[str, float]:
    """Credential file mtime per account — the only honest "how new is this login"."""
    try:
        files = local_store.account_records()  # noqa: SLF001 - same package, one source of truth
    except Exception:  # noqa: BLE001 - no mtimes just means "unknown age", not a failure
        return {}
    out: dict[str, float] = {}
    for account_id, path, _data in files:
        try:
            out[str(account_id)] = float(Path(path).stat().st_mtime)
        except OSError:
            continue
    return out


#: Credits expiring within this window are treated as "about to be wasted". Three
#: days is the window upstream quotes in its own rule, and the point of the rule is
#: to spend a balance before it lapses — a month out is not urgent.
EXPIRING_WINDOW_SECONDS = 3 * 24 * 3600

#: A credit reading older than this is not evidence. Upstream only refreshes a
#: balance when the card polls, a batch runs or a save happens, so a number from an
#: hour ago may describe an account that has since been drained by someone else.
CREDIT_READING_TTL_SECONDS = 600

#: When the ledger row currently in hand was read, as epoch seconds. Written by
#: `_credit_rows` after a successful read; `_annotate` stamps every row with it so the
#: ranking can tell a fresh number from a remembered one. `None` before the first read
#: of this process, which is not the same as "old" — see `_credit_is_fresh`.
_CREDIT_READING: dict[str, float | None] = {"at": None}


def _credit_is_fresh(row: dict[str, Any]) -> bool:
    """Whether this row's balance is recent enough to rank by.

    Upstream's own rule (排序规则 3) says a balance only participates while the
    reading is fresh — roughly ten minutes — because a stale number describes an
    account somebody else may have drained since. Ranking on it spends the wrong
    account's credits with no error anywhere, which is the worst kind of wrong.

    An UNSTAMPED row counts as fresh: `credits_read_at` is only absent when the row was
    built by hand (a fixture, a caller passing its own accounts) or when no read has
    happened in this process yet. Refusing those would silently disable the credit
    rule for every such caller and put the id-collation bug back.
    """
    stamp = _pick(row, "credits_read_at", "creditsReadAt")
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or stamp <= 0:
        return True
    return _now() - float(stamp) <= CREDIT_READING_TTL_SECONDS


def _expiring_credit_of(row: dict[str, Any]) -> float:
    """How much of this account's balance actually lapses inside the expiring window.

    Uses the per-package detail when the ledger carries it, and sums only the packages
    whose own deadline falls inside the window. That distinction is the whole point of
    the rule: an account with 9000 credits where 50 expire tomorrow should be spent for
    those 50, not ranked as if all 9000 were about to vanish — which would send the
    user's spend at the wrong pile and let a small expiring balance lapse while a large
    safe one was consumed first.

    Falls back to the whole balance only when no package detail exists but a nearest
    deadline does, because then the balance IS the amount tied to that deadline. An
    unknown deadline answers 0.0: a missing date is not "nothing expires", but claiming
    a number would be worse than leaving the account in the ordinary "richest first"
    group.
    """
    rows = _package_rows(row)
    if rows:
        lapsing = 0.0
        for package in rows:
            moment = _moment(_pick(package, "expires_at", "expiresAt", "nearest_expiry_at"))
            if moment is None or moment - _now() > EXPIRING_WINDOW_SECONDS:
                continue
            try:
                lapsing += float(_pick(package, "remaining", "remain") or 0.0)
            except (TypeError, ValueError):
                continue
        return round(lapsing, 2)
    moment = _moment(_pick(row, "nearest_expiry_at", "nearest_expiry", "nearestExpiry"))
    if moment is None or moment - _now() > EXPIRING_WINDOW_SECONDS:
        return 0.0
    value = _credit_of(row)
    return value if value is not None else 0.0


def _package_rows(row: dict[str, Any]) -> list[dict[str, Any]]:
    """The per-package ledger rows on this account, when the payload carried them."""
    raw = _pick(row, "package_rows", "packages_detail", "packages")
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    return []


def _expiring_credit_deadline(row: dict[str, Any]) -> float | None:
    """When the soonest lapsing credit on this account lapses, or None when nothing does.

    The companion to `_expiring_credit_of`, which answers HOW MUCH lapses inside the window
    but not WHEN. Ranking needs both: the rule is "spend what expires first, and among
    equally-urgent accounts spend the bigger pile first". With only the amount, an account
    with 900 credits lapsing at the far end of the window outranked one with 500 lapsing
    tomorrow — the 500 was the pile that could actually be lost first, and the rule meant
    to protect it never fired.

    Returns the earliest deadline among the packages that fall inside the window, so the
    key stays a real "soonest first". A row whose only deadline sits outside the window
    answers None: it has no lapsing credit, and claiming a date would put it in the urgent
    group where it does not belong.
    """
    soonest: float | None = None
    for package in _package_rows(row):
        moment = _moment(_pick(package, "expires_at", "expiresAt", "nearest_expiry_at"))
        if moment is None or moment - _now() > EXPIRING_WINDOW_SECONDS:
            continue
        try:
            if float(_pick(package, "remaining", "remain") or 0.0) <= 0:
                continue
        except (TypeError, ValueError):
            continue
        if soonest is None or moment < soonest:
            soonest = moment
    if soonest is not None:
        return soonest
    # No package detail: the row's own nearest deadline IS the deadline for its balance,
    # which is the same fallback `_expiring_credit_of` makes. Together the two answer
    # "how much" and "when" for exactly the same set of rows.
    moment = _moment(_pick(row, "nearest_expiry_at", "nearest_expiry", "nearestExpiry"))
    if moment is None or moment - _now() > EXPIRING_WINDOW_SECONDS:
        return None
    return moment


def _credential_stamp(row: dict[str, Any]) -> float | None:
    """When this login was written, as an epoch second, or None when unknown."""
    stamp = _pick(row, "credential_mtime", "credentialMtime", "login_at", "loginAt")
    if isinstance(stamp, (int, float)) and stamp > 0:
        return float(stamp)
    account_id = str(_pick(row, "id", "account_id") or "")
    return _mtimes().get(account_id) if account_id else None


def rank(accounts: list[dict[str, Any]], region: Any = None) -> list[dict[str, Any]]:
    """Sort a copy of ``accounts`` by the pool's ordering; the input is never touched.

    The order is the one upstream documents, and each key exists because the naive
    alternative wastes credits the user already paid for:

    1. **usable first** — a request that lands on a rate-limited account is a
       request paid for and thrown away;
    2. **credits about to lapse first** — credits that expire are money spent and
       never used, so the deadline outranks the balance. Sooner first, then more;
    3. **richest first** — among accounts with nothing lapsing, and only while the
       balance reading is fresh (upstream's rule: 10 分钟有效). A stale number is not
       evidence — the account may have been drained since — so such a row falls
       through to the credential age instead of winning on a memory;
    4. **newest credential first** — a fresh login is the one most likely to still
       be valid;
    5. **account id** — a total order, so the same inputs always rank the same way
       and the panel does not reshuffle between renders.

    This is a COMPOUND order, not a choice between four modes. It used to be the
    latter, which meant "expiring" and "credits" could never both apply — and the
    rule that protects credits from lapsing was the one users lost by picking the
    other. ``state()["order"]`` still exists and, when a user sets it explicitly,
    it replaces steps 2–4 with that single key: an explicit choice outranks a
    default. The default is the compound order.

    Rows whose data is missing sort last rather than posing as the cheapest or the
    oldest, and ties keep the caller's order (``sorted`` is stable).
    """
    rows = list(accounts)
    # A manual order outranks everything: the user placed these by hand, and
    # silently applying a credit ranking on top would move the row they just
    # pinned. Empty manual order = the policy decides.
    manual = manual_order(region)
    if manual:
        return apply_manual_order(rows)
    settings = state(region)
    order = settings["order"]
    if order == "expiring":
        def key(row: dict[str, Any]) -> tuple[int, float, float, float, float]:
            moment = _moment(_pick(row, "nearest_expiry_at", "nearest_expiry", "nearestExpiry"))
            return (0 if moment is not None else 1,
                    moment if moment is not None else _FAR, 0.0, 0.0, 0.0)
    elif order == "credits":
        def key(row: dict[str, Any]) -> tuple[int, float, float, float, float]:
            value = _credit_of(row) if _credit_is_fresh(row) else None
            return (0 if value is not None else 1, -(value or 0.0), 0.0, 0.0, 0.0)
    elif order == "newest":
        def key(row: dict[str, Any]) -> tuple[int, float, float, float, float]:
            stamp = _credential_stamp(row)
            return (0 if stamp else 1, -(stamp or 0.0), 0.0, 0.0, 0.0)
    else:
        def key(row: dict[str, Any]) -> tuple[int, int, float, float, float, float]:
            # 1. usable first.
            blocked = 1 if _is_limited(row, region) else 0
            # 2. credits that lapse soonest — the DEADLINE first, then the amount.
            #    Two keys, in this order, because the rule is "spend what expires first,
            #    and among equally-urgent accounts spend the bigger pile first". Amount-only
            #    (which is what this was) let 900 credits lapsing at the far end of the
            #    window outrank 500 lapsing tomorrow: the amount that could actually be lost
            #    first never got to the front, so the rule guarding it never fired.
            lapsing = _expiring_credit_of(row)
            deadline = _expiring_credit_deadline(row)
            # `deadline is None` is normalised to _FAR here rather than carried as None:
            # a key of mixed float/None cannot be compared, and _FAR already means "no
            # deadline", which is exactly what a None says.
            lapsing_rank = (0, deadline if deadline is not None else _FAR, -lapsing) \
                if (lapsing or deadline is not None) else (1, _FAR, 0.0)
            # 3. then the biggest balance; unknown balances sort after known ones, and
            #    a STALE reading is unknown — upstream only lets a fresh one vote.
            credits = _credit_of(row) if _credit_is_fresh(row) else None
            credit_rank = -(credits or 0.0) if credits is not None else _FAR
            # 4. then the freshest credential.
            stamp = _credential_stamp(row)
            stamp_rank = -(stamp or 0.0) if stamp else _FAR
            return (blocked, lapsing_rank[0], lapsing_rank[1], lapsing_rank[2],
                    credit_rank, stamp_rank)
    # 5. A total order: the account id breaks whatever remains, so two renders of the
    #    same data cannot disagree about who is first. It goes INSIDE the key rather
    #    than in a second sort — a final `sorted(..., key=id)` would reorder by name
    #    and silently discard every rule above it.
    return sorted(rows, key=lambda row: (key(row), str(_pick(row, "id", "account_id") or "")))


# ── batch actions ─────────────────────────────────────────────────────────────

def _accounts_by_id() -> dict[str, dict[str, Any]]:
    """Account rows keyed by id; empty when the bridge cannot answer."""
    _payload, rows = _all_rows()
    return {str(row.get("id") or ""): row for row in rows}


def _name_of(row: dict[str, Any], account_id: str) -> str:
    return str(row.get("nickname") or row.get("uid") or account_id)


def _daily_dir() -> Path:
    """Where the daily-done store lives: beside the pool's own files.

    One directory, one decision — so a redirected pool (a test sandbox, a
    relocated state dir) carries the store with it instead of leaving today's
    marks in the real file for the next run to read back.
    """
    return state_path().parent


_CHECKED_FLAGS = (
    "today_checked_in", "checked_in_today", "checkin_today", "checkedInToday",
    "checkin_done_today",
)


def _already_checked(row: dict[str, Any], active_status: dict[str, Any] | None) -> bool:
    """Whether today's check-in already happened for this account.

    A per-account flag is authoritative when the bridge publishes one. For the
    account the bridge is currently serving, ``/v1/checkin-status`` is the second
    source. For any other account the answer is simply unknown — and unknown must
    not become a silent skip, because the write request is what settles it.
    """
    for key in _CHECKED_FLAGS:
        if key in row and row[key] is not None:
            return bool(row[key])
    if active_status and row.get("active"):
        return bool(active_status.get("today_checked_in"))
    return False


def _failure_text(result: Any) -> str:
    if not isinstance(result, dict):
        return "上游没有返回结果"
    body = result.get("body")
    if isinstance(body, dict):
        for key in ("detail", "error", "msg", "message"):
            if body.get(key):
                return str(body[key])[:200]
    if result.get("status") == 0:
        return "桥接未运行或无法连接"
    return f"HTTP {result.get('status')}"


_ALREADY_WORDS = ("已签到", "已签", "重复签到", "已经签到")


def _says_already_signed(result: Any) -> bool:
    """Whether upstream answered "this account already signed in today".

    The bridge reports that as a failure (the write did not happen), but the day's
    points are still earned — so it belongs in the local record, not in the
    failure column.
    """
    texts: list[str] = []
    if isinstance(result, dict):
        body = result.get("body")
        blocks = [body, body.get("data") if isinstance(body, dict) else None]
        for block in blocks:
            if not isinstance(block, dict):
                continue
            for key in ("detail", "error", "msg", "message", "reason"):
                if block.get(key):
                    texts.append(str(block[key]))
    for text in texts:
        lowered = text.lower()
        if any(word in text for word in _ALREADY_WORDS) or "already" in lowered:
            return True
    return False


def _emit(rows: list[dict[str, Any]], row: dict[str, Any],
          on_step: Any = None) -> dict[str, Any]:
    """Append one outcome and, when a callback is watching, report it.

    Kept as one function so a new outcome branch cannot forget the reporting: the
    batch builds rows through here rather than appending directly.
    """
    rows.append(row)
    if on_step is not None:
        try:
            on_step(row)
        except Exception:  # noqa: BLE001 - an observer must never fail a batch
            pass
    return row


#: Gap between accounts in a batch, in seconds. Upstream uses 400 ms for the same reason: the
#: volume limiter is per-IP as well as per-credential, so back-to-back probes read as one burst and
#: the later rows fail on the limiter rather than on their own credential.
BATCH_ACCOUNT_GAP_SECONDS = 0.4


def _refuse_empty_pool(region: Any = None,
                       account_ids: Iterable[Any] | None = None) -> dict[str, Any] | None:
    """A refusal when the pool is on but names no member, else None.

    Ticking nobody and pressing a batch button must NOT mean "then do it for every
    account": that interpretation spends credits on accounts the user never
    authorised, and it is the single most expensive way to misread an empty list.

    ``account_ids`` is the batch's own list. When it is EMPTY the batch has nothing to
    do and must answer normally ("done, zero rows") — refusing there would report a
    configuration problem for a request that asked for no work. The refusal is only
    for the dangerous case: the caller named accounts AND the pool is empty, which is
    where "fall back to everyone" could be read in.
    """
    if account_ids is not None:
        named = [item for item in account_ids if str(item or "").strip()]
        if not named:
            return None
    settings = state(region)
    if settings.get("enabled") and not settings.get("members"):
        return {
            "ok": False,
            "refused": "empty-pool",
            "message": "账号池已开启但没有勾选任何账号；批量操作一律拒绝，不会退化成全部账号。",
            "rows": [],
        }
    return None


def batch_checkin(account_ids: Iterable[Any], on_step: Any = None,
                  region: Any = None) -> dict[str, Any]:
    """Check in each account in turn: one row per account, the batch never aborts.

    Per account the order is: enterprise seat → ``skipped`` (upstream answers
    10001 to every write); a local mark for today → ``already`` without touching
    the bridge at all; already signed today by upstream's own answer →
    ``already``; otherwise one ``POST /admin/api/accounts/{id}/checkin``.

    Every outcome that means "the day's points are earned" — a success, an
    upstream "already signed", or a row that already said so — is written to
    ``daily_done``, so a second batch on the same day sends no request at all.
    A failure is recorded on its own row and the loop continues, because one
    expired login must not cost the user every other account's points.
    """
    refusal = _refuse_empty_pool(region, account_ids)
    if refusal is not None:
        return refusal
    rows: list[dict[str, Any]] = []
    known = _accounts_by_id()
    cache: dict[str, Any] = {}

    def active_status() -> dict[str, Any] | None:
        if "value" not in cache:
            try:
                cache["value"] = upstream.checkin_status()
            except Exception:  # noqa: BLE001 - a failed checkin probe becomes "unknown", cached once
                cache["value"] = None
        return cache["value"]

    for raw_id in account_ids:
        account_id = str(raw_id or "").strip()
        if not account_id:
            continue
        row = known.get(account_id) or {}
        name = _name_of(row, account_id)
        if is_enterprise(row):
            _emit(rows, {
                "account_id": account_id, "name": name, "status": "skipped",
                "detail": "企业版/教育版账号：上游写接口一律返回 10001，活动读到「未领」也不代表能领",
            }, on_step)
            continue
        # A record from earlier today is the same answer as upstream's, minus the
        # round-trip: the write already happened, so nothing is asked.
        if daily_done.is_done("checkin", account_id, at=_daily_dir()):
            _emit(rows, {
                "account_id": account_id, "name": name, "status": "already",
                "detail": "今天已签到（本地记录），未再请求上游",
            }, on_step)
            continue
        if _already_checked(row, active_status() if row.get("active") else None):
            daily_done.mark_done("checkin", account_id, at=_daily_dir())
            _emit(rows, {
                "account_id": account_id, "name": name, "status": "already",
                "detail": "今天已签到，未重复发送请求",
            }, on_step)
            continue
        try:
            result = upstream.checkin_account(account_id)
        except Exception as exc:  # noqa: BLE001 - one bad account is a row, not a dead batch
            _emit(rows, {
                "account_id": account_id, "name": name, "status": "failed",
                "detail": f"{type(exc).__name__}: {exc}"[:200],
            }, on_step)
            continue
        if isinstance(result, dict) and result.get("ok"):
            daily_done.mark_done("checkin", account_id, at=_daily_dir())
            raw_body = result.get("body")
            body: dict[str, Any] = raw_body if isinstance(raw_body, dict) else {}
            credit = body.get("today_credit") or result.get("today_credit")
            _emit(rows, {
                "account_id": account_id, "name": name, "status": "checked",
                "detail": f"签到成功，今日 +{credit}" if credit else "签到成功",
            }, on_step)
        elif _says_already_signed(result):
            # The points are earned even though this request wrote nothing.
            daily_done.mark_done("checkin", account_id, at=_daily_dir())
            _emit(rows, {
                "account_id": account_id, "name": name, "status": "already",
                "detail": "上游回复今天已签到，已记入本地记录",
            }, on_step)
        else:
            _emit(rows, {
                "account_id": account_id, "name": name, "status": "failed",
                "detail": _failure_text(result),
            }, on_step)
    return {"ok": True, "rows": rows}


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _probe_detail(result: Any) -> str:
    if not isinstance(result, dict):
        return "上游没有返回结果"
    if result.get("ok"):
        return "可用"
    return str(result.get("reason") or result.get("error") or f"HTTP {result.get('status')}")[:200]


def _decorate_probe(rows: list[dict[str, Any]], source: str = "test-batch") -> list[dict[str, Any]]:
    """Add what turns "an unexpected value" into an answerable question.

    Upstream keeps the age and the writer next to each measurement because two sites
    write them for the same account (a test batch, and a live request that failed) and
    they overwrite each other. Without those two facts the honest reading of a changed
    row is "the pool went back to an older value", which is a plausible bug report.
    """
    import probe_state

    now = time.time() * 1000
    for row in rows:
        measured = row.get("measuredAtMs") or row.get("measured_at_ms")
        if isinstance(measured, (int, float)) and measured > 0:
            row["ageText"] = probe_state.probe_age_text(measured, now)
            row["ageMs"] = int(now - measured)
        row["source"] = source
        row["sourceText"] = probe_state.probe_source_text(source) or "来源未知"
        row["reason"] = probe_state.inline_probe_reason(
            str(row.get("outcome") or row.get("state") or ""), row.get("message"))
    return rows


def free_probe_target(region: Any = None) -> str:
    """The cheapest model to spend a probe on: the region's zero-multiplier one.

    Read from the live catalog rather than hardcoded. The free model changes with the
    upstream's roster (it is `hy3` domestically today), so naming one here would go
    stale silently and start charging for what the user believes is a free test. An
    empty answer means no free model is known, and the caller must ask for one.
    """
    try:
        import catalog

        for model_id in catalog.chat_models():
            # `multiplier()` returns the display form ("x0.00 credits", "×0.29"), so the
            # unit suffix has to go before the number can be parsed. Stripping only the
            # "x" left "0.00 credits", float() raised, and the loop skipped every free
            # model — the guard silently reported "no free model" and the batch default
            # fell back to a paid one.
            reading = str(catalog.multiplier(str(model_id)) or "")
            digits = reading.replace("x", "").replace("×", "").strip()
            for suffix in ("credits", "credit"):
                if digits.lower().endswith(suffix):
                    digits = digits[: -len(suffix)].strip()
            try:
                if digits and float(digits) == 0.0:
                    return str(model_id)
            except ValueError:
                continue
    except Exception:  # noqa: BLE001 - no catalog means no default
        return ""
    return ""


def batch_probe(account_ids: Iterable[Any], model: str = "", on_step: Any = None,
                input_tokens: int = 0, region: Any = None) -> dict[str, Any]:
    """Probe one model on each account, one row per account, failures included.

    ``upstream.probe`` spends real credits (25k input tokens per call by default)
    and always runs as the bridge's ACTIVE account, so each row first switches
    the bridge to that account. Nothing calls this on import, on a timer, or from
    any other path: it runs only when a user asks for it, and it leaves the last
    probed account active.
    """
    rows: list[dict[str, Any]] = []
    known = _accounts_by_id()
    # Materialise once: `account_ids` may be a generator, and the loop needs its length to know
    # when the last account has been probed (no point sleeping after it).
    refusal = _refuse_empty_pool(region)
    if refusal is not None:
        return refusal
    # Default to the free model instead of demanding a name: a batch probe spends 25k
    # input tokens PER ACCOUNT, and picking a paid model by hand is how a test becomes
    # an expense. The catalog decides, so the default follows the roster.
    if not str(model or "").strip():
        model = free_probe_target(region)
        if not model:
            return {"ok": False, "refused": "no-free-model",
                    "message": "找不到倍率为 0 的免费模型，请显式指定 model。", "rows": []}
    wanted = [str(raw or "").strip() for raw in account_ids]
    wanted = [item for item in wanted if item]
    remaining = len(wanted)
    seen = 0
    for account_id in wanted:
        if not account_id:
            continue
        seen += 1
        row = known.get(account_id) or {}
        name = _name_of(row, account_id)
        started = time.monotonic()
        try:
            if not row.get("active"):
                switched = upstream.activate_account(account_id)
                if isinstance(switched, dict) and not switched.get("ok"):
                    _emit(rows, {
                        "account_id": account_id, "name": name, "ok": False,
                        "detail": f"无法切换到该账号（HTTP {switched.get('status')}）",
                        "ms": _elapsed_ms(started),
                    }, on_step)
                    continue
            # The size is a real choice: a 25k probe answers "can it serve MY request",
            # but a user chasing a smaller refusal needs to test a smaller body.
            result = (upstream.probe(model_id=model, input_tokens=input_tokens)
                      if input_tokens else upstream.probe(model_id=model))
        except Exception as exc:  # noqa: BLE001 - a failed probe is a row, not a dead sweep
            _emit(rows, {
                "account_id": account_id, "name": name, "ok": False,
                "detail": f"{type(exc).__name__}: {exc}"[:200],
                "ms": _elapsed_ms(started),
            }, on_step)
            continue
        reported = result.get("elapsed_ms") if isinstance(result, dict) else None
        ok = bool(isinstance(result, dict) and result.get("ok"))
        _emit(rows, {
            "account_id": account_id,
            "name": name,
            "ok": ok,
            "detail": _probe_detail(result),
            "ms": int(reported) if isinstance(reported, (int, float)) else _elapsed_ms(started),
        }, on_step)
        # Persist the measurement: the card keeps showing it long after this
        # request ends, and rank()/suggest() demote an account that just failed.
        try:
            record_probe(account_id, result if isinstance(result, dict) else {"ok": ok},
                         source="test")
        except Exception:  # noqa: BLE001 - a full disk must not fail the probe
            pass
        # The limiter is per-IP as well as per-credential, so back-to-back probes
        # read as one burst. Skipped after the last account: that wait helps nobody.
        # Counting the ROW index rather than `len(rows)` matters: a failed probe appends a
        # row too, so comparing row count against remaining would stop sleeping one account
        # early on any failure.
        if seen < remaining:
            time.sleep(BATCH_ACCOUNT_GAP_SECONDS)
    return {"ok": True, "rows": rows}


# ── credential health: refused is not the same as signed out ──────────────────

_REJECTED_STATES = {
    "rejected", "unauthorized", "forbidden", "invalid", "revoked", "expired",
    "refresh_rejected", "refresh-rejected", "invalid_grant",
}

_REJECT_TEXT = (
    "401", "403", "unauthorized", "forbidden", "invalid_grant", "invalid token",
    "refresh rejected", "refresh_rejected", "token rejected", "rejected",
    "凭据", "重新登录", "登录已失效", "登录失效",
)

_ROW_ERROR_FIELDS = (
    "error", "last_error", "lastError", "auth_error", "authError",
    "message", "detail", "reason",
)

_OK_STATES = {"ok", "active", "valid", "ready", "online"}


def _token_presence() -> dict[str, bool] | None:
    """Which accounts still hold an access token on disk; None when unreadable.

    The bridge's own credential files are the honest source: a row with no token
    is a login that is gone, not a login upstream refused. When the store cannot
    be read, presence is unknown and no account may be called signed out.
    """
    try:
        files = local_store.account_records()  # noqa: SLF001 - same package, one source of truth
    except Exception:  # noqa: BLE001 - an unreadable store means "unknown", not a crash
        return None
    out: dict[str, bool] = {}
    for account_id, _path, data in files:
        auth = data.get("auth") if isinstance(data, dict) else None
        token = ""
        if isinstance(auth, dict):
            token = str(auth.get("accessToken") or auth.get("access_token") or "").strip()
        out[str(account_id)] = bool(token)
    return out


def _row_health(row: dict[str, Any], present: bool | None) -> str:
    """``rejected`` | ``signed_out`` | ``ok`` | ``unknown`` for one bridge row.

    Only fields the bridge really publishes are read — the same ``token_valid``
    and ``status`` the ordering already uses, plus an error string when the row
    carries one. A row that says nothing at all is ``unknown``, never
    ``rejected``: guessing here would tell the user to re-login a working
    account.
    """
    if _pick(row, "token_valid", "tokenValid", "credential_valid", "credentialValid") is False:
        return "rejected"
    status = str(_pick(row, "status", "state") or "").strip().lower()
    if status in _REJECTED_STATES:
        return "rejected"
    for key in _ROW_ERROR_FIELDS:
        text = row.get(key)
        if isinstance(text, str) and text.strip():
            lowered = text.lower()
            if any(word in lowered for word in _REJECT_TEXT):
                return "rejected"
    if present is False:
        return "signed_out"
    if _pick(row, "token_valid", "tokenValid") is True:
        return "ok"
    if _pick(row, "authenticated", "logged_in", "loggedIn") is True:
        return "ok"
    if status in _OK_STATES:
        return "ok"
    return "unknown"


def _recovery_text(total: int, rejected: list[str], signed_out: bool,
                   unknown: list[str]) -> str:
    """One sentence the card can show verbatim: what to do next, in Chinese."""
    if total == 0:
        return "还没有登录任何账号：点「添加账号」走一次设备登录即可。"
    if rejected:
        rest = total - len(rejected)
        if rest > 0:
            return (f"{len(rejected)} 个账号的凭据被上游拒绝（401/403 或 refresh 被拒），"
                    f"其余 {rest} 个不受影响：只把这几个账号重新登录一次即可，不必动其它账号。")
        return (f"全部 {len(rejected)} 个账号的凭据都被上游拒绝（401/403 或 refresh 被拒）："
                "登录已失效，逐个重新登录一次即可恢复，账号里的积分不会丢。")
    if signed_out:
        return "本机没有可用凭据：去登录一次就能恢复（这是未登录，不是凭据被拒）。"
    if unknown:
        return "有账号的凭据状态桥接没有报告：先刷新一次；仍然未知时切换一次账号，让桥接重新校验。"
    return "凭据正常。"


def credential_health() -> dict[str, Any]:
    """Whether a credential is being refused upstream, or there is simply no login.

    The two look identical in a status dot but call for different actions: one
    needs a login from scratch, the other only needs the affected accounts
    re-authenticated while every other account keeps working. So nothing here
    removes an account from view — it answers the narrower question.
    """
    payload, rows = _all_rows()
    if not payload.get("ok"):
        return {
            "ok": False,
            "error": payload.get("error") or "账号池不可读",
            "rejected": [], "signed_out": False, "unknown": [], "total": 0,
            "recovery": "桥接没在运行或账号池读不到：先启动桥接，再判断是凭据被拒还是没登录。",
        }
    presence = _token_presence()
    rejected: list[str] = []
    unknown: list[str] = []
    total = 0
    without_credential = 0
    for row in rows:
        account_id = str(row.get("id") or "").strip()
        if not account_id:
            continue
        total += 1
        state = _row_health(row, presence.get(account_id) if presence is not None else None)
        if state == "rejected":
            rejected.append(account_id)
        elif state == "signed_out":
            without_credential += 1
        elif state == "unknown":
            unknown.append(account_id)
    signed_out = total == 0 or without_credential == total
    return {
        "ok": True,
        "rejected": rejected,
        "signed_out": signed_out,
        "unknown": unknown,
        "total": total,
        "recovery": _recovery_text(total, rejected, signed_out, unknown),
    }


# ── one call for the UI ───────────────────────────────────────────────────────

def _credit_rows(*, refresh: bool = False) -> dict[str, dict[str, Any]]:
    """Balances per account: cached when fresh unless a refresh is forced.

    `credit_balances` caches internally and only goes upstream when its TTL has
    lapsed, so this MUST call it either way. Skipping the call when
    `refresh=False` left the dict empty on the default path, which silently
    disarmed the whole compound order: `summary()` then annotated every row with
    `live_remaining=None`, the "richest first" key sorted nothing, and the pool
    fell back to account-id order — so routing picked the first id alphabetically
    instead of the account with the most credits. That is the bug this fixes.
    """
    try:
        payload = upstream.credit_balances(refresh=refresh)
    except Exception:  # noqa: BLE001 - an unreadable ledger must not break the pool
        payload = None
    if not isinstance(payload, dict) or not payload.get("ok"):
        return {}
    rows = payload.get("accounts")
    # Remember WHEN this reading happened, so `rank()` can refuse to vote on a number
    # that has gone stale. `credit_balances` publishes `at` for exactly this reason;
    # falling back to "now" keeps a caller-supplied payload (a fixture) rankable.
    _CREDIT_READING["at"] = float(payload.get("at") or _now())
    return {str(row.get("id")): row for row in rows or [] if isinstance(row, dict)}


def summary(*, with_credits: bool = False,
            accounts: list[dict[str, Any]] | None = None,
            region: Any = None) -> dict[str, Any]:
    """Everything the pool surface needs in one read.

    ``accounts`` lets a caller supply an already-narrowed set (a single region's
    rows). When omitted the whole store is read, which is the previous behaviour.

    Hidden accounts are kept out of ``accounts`` and listed as ``hidden_accounts``
    (id + name) so the card can offer a restore without reading the hidden file.

    ``with_credits`` is off by default: enriching from the ledger costs one
    upstream round-trip per account. Without it the newest cached ledger is used
    when one exists, which is enough for the ``credits``/``expiring`` orders to
    sort by real numbers instead of guessing.
    """
    settings = state(region)
    if accounts is None:
        payload, rows = _all_rows()
    else:
        payload, rows = {"ok": True, "accounts": accounts}, list(accounts)
    # 隐藏表是按区的：`hidden_ids()` 不带区时只读默认(cn)那一份，于是国际版账号
    # 在 global 表里被隐藏却仍然出现（或反过来被 cn 表误伤）。单区读取直接用该区；
    # 无区读取（面板/CLI 的汇总）按每行自己的 backend 判断，和
    # plugin_api._hidden_ids_for_rows 的口径一致。
    def _hidden_for(region_key: Any) -> list:
        # 单测/旧调用方可能把 hidden_ids 换成零参数 stub；真实函数按区读取。
        try:
            return list(hidden_ids(region_key))
        except TypeError:
            return list(hidden_ids())

    if region:
        hidden = set(_hidden_for(region))
    else:
        hidden = set()
        for region_key in REGIONS:
            hidden |= set(_hidden_for(region_key))
    # One enricher for routing and display: the same rows `rotation` ranks.
    enriched = {str(r.get("id") or ""): r
                for r in _annotate(list(rows), with_credits=with_credits)}
    annotated: list[dict[str, Any]] = []
    for row in rows:
        account_id = str(row.get("id") or "")
        if account_id in hidden:
            continue
        enriched_row = enriched.get(account_id) or row
        extra: dict[str, Any] = {
            # A label, always: an account row is a thing the user picks by name,
            # and the card/CLI both fall back to a 64-char hash without one.
            "name": _name_of(row, account_id),
            "enterprise": is_enterprise(row),
            "capabilities": capabilities(row),
            "member": account_id in settings["members"],
        }
        # Carry the ledger reading through under the keys `rank()` reads.
        for key in ("live_remaining", "nearest_expiry", "nearest_expiry_at",
                    "package_rows", "credits_read_at"):
            if key in enriched_row:
                extra[key] = enriched_row[key]
        # WHY an account is not usable, on the row itself. Without it the card can only say
        # "benched" and the user cannot tell a rate limit from a dead credential from a lapsed
        # token — three problems with three different remedies. `None` means usable.
        extra["excludedBy"] = _excluded_reason(row, account_id, region)
        annotated.append({**row, **extra})
    ordered = rank(annotated, region)
    for index, row in enumerate(ordered):
        row["rank"] = index
    # WHO actually serves the next request, stated explicitly. With the pool on this is
    # the ranking's answer and may differ from the account the user picked — the card
    # must say so rather than implying the dropdown is in charge, because a user who
    # sees "A" selected while requests are paid for by "B" has been misled about where
    # their credits go.
    if settings["enabled"]:
        # MEMBERS ONLY. `ordered` holds every visible account, and taking its front
        # would answer a non-member — spending credits the user never ticked in, which
        # is the one thing an empty pool must never degrade into.
        members = set(settings["members"])
        usable = [row for row in ordered
                  if str(row.get("id") or "") in members and not _is_limited(row, region)]
        serving = str(usable[0].get("id") or "") if usable else ""
        serving_name = _name_of(usable[0], serving) if usable else ""
    else:
        serving = str(settings.get("selected") or "")
        match = next((row for row in ordered if str(row.get("id") or "") == serving), None)
        serving_name = _name_of(match, serving) if match else ""
    result: dict[str, Any] = {
        "ok": True,
        "state": settings,
        # The account that serves the next request, and why it is that one. `by` is
        # "pool" when the ranking decided and "manual" when the user did.
        "serving": serving,
        "serving_name": serving_name,
        "serving_by": "pool" if settings["enabled"] else "manual",
        "hidden": sorted(hidden),
        "members": settings["members"],
        "accounts": ordered,
        # Same trap as the fast path in `status_fields`: `rows` has already had the
        # hidden accounts removed, so filtering it for hidden ids always yields nothing.
        # The names have to come from the credential store, otherwise this list reports
        # 「已隐藏 0」 the instant after a successful hide.
        "hidden_accounts": _hidden_account_rows(sorted(hidden)),
        "count": len(ordered),
        # Member ids with no local sign-in behind them. They are listed rather
        # than silently dropped: a user who ticked an account and sees it vanish
        # has no way to tell "removed here" from "that sign-in is gone".
        "ghost_members": _ghost_members(rows, settings["members"], region),
    }
    if not payload.get("ok"):
        result["ok"] = False
        result["error"] = payload.get("error") or "账号池不可读"
    # Why a batch/rotation would find nobody, stated in the terms the user can act
    # on. Two different problems, two different fixes, so they are not merged into
    # one vague "unavailable": no member at all vs every member benched.
    warning = _pool_warning(settings, ordered)
    if warning:
        result["warning"] = warning
    return result


def _hidden_account_rows(account_ids: list[str]) -> list[dict[str, str]]:
    """Name hidden accounts from the credential store, never from the visible rows.

    Hidden accounts are by definition absent from `rows`, so any attempt to name them by
    filtering `rows` returns an empty list and the card renders 「已隐藏 0」 right after a
    hide succeeded — the user then presses 删除 again, sees nothing change, and reports
    that the button does not work. It does; the report of it was what broke.
    """
    if not account_ids:
        return []
    wanted = {str(item) for item in account_ids}
    names: dict[str, str] = {}
    try:
        import credentials

        for entry in credentials.load():
            account_id = str(entry.get("id") or "")
            if account_id in wanted:
                names[account_id] = str(entry.get("nickname") or account_id)
    except Exception:  # noqa: BLE001
        pass
    return [{"id": account_id, "name": names.get(account_id, account_id)}
            for account_id in account_ids]


def _ghost_members(rows: list[dict[str, Any]], members: list[str],
                   region: Any = None) -> list[dict[str, str]]:
    """Member ids that resolve to no account we can serve, with whatever name we know.

    Two things must NOT count as ghosts, and both did:

    * A **hidden** account. Hiding is a display decision ("don't list this here"); the
      credential is untouched and the account is perfectly able to serve. Judging by
      `rows` alone called it orphaned, so the panel offered "remove from pool" for an
      account whose only sin was being hidden — and removing it would have quietly
      dropped a working credential from rotation.
    * **Nothing at all**, which happens when the account list failed to load or has not
      loaded yet. An empty `rows` makes every member a non-match, so the whole pool
      rendered as 「失效成员」 — a full batch of false positives produced by a read
      failure, precisely when the user is least able to tell.

    So: ghosts are members that are neither listed, nor hidden, nor present in this
    region's credential store. When we cannot read the store we report nothing rather
    than guess — a false "all your members are broken" is worse than silence.
    """
    if not rows:
        return []
    known = {str(row.get("id") or "") for row in rows}
    try:
        hidden = set(hidden_ids(region))
    except Exception:  # noqa: BLE001
        hidden = set()
    try:
        import credentials

        # Same reasoning as `reconcile`: region-matched, not token-filtered. A member
        # holding a stored credential exists, whether or not that credential is usable
        # this second; calling it 「失效」 would send the user to re-add an account they
        # still have.
        backend = "global" if region == "global" else "domestic"
        stored = {str(entry.get("id") or "") for entry in credentials.load()
                  if str(entry.get("backend") or "domestic") == backend}
    except Exception:  # noqa: BLE001
        stored = set()
    ghosts = []
    for member_id in members:
        if member_id in known or member_id in hidden or member_id in stored:
            continue
        ghosts.append({"id": member_id, "name": member_id})
    return ghosts


def _pool_warning(settings: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A warning object when the pool cannot serve, else None.

    `no-candidate` means the pool is on but names no usable member — the user has
    to pick one. `all-busy` means members exist and every one is benched — waiting
    or adding capacity is the fix. Collapsing them would send someone to the wrong
    screen.
    """
    if not settings.get("enabled"):
        return None
    members = settings.get("members") or []
    if not members:
        return {
            "kind": "no-candidate",
            "message": "账号池已开启，但没有勾选任何账号；批量操作与轮换都无从下手。",
        }
    usable = [
        row for row in rows
        if str(row.get("id") or "") in members and not row.get("excludedBy")
    ]
    if usable:
        return None
    return {
        "kind": "all-busy",
        "message": "账号池里的账号当前都被限流或不可用；等冷却结束或再加一个账号。",
        "members": len(members),
    }


def suggest(accounts: list[dict[str, Any]] | None = None, region: Any = None) -> dict[str, Any]:
    """Which account to move to when the current one stops working.

    A dead credential is only half the problem — the other half is that the user
    is mid-conversation and needs one actionable name, not a list to think about.
    So this picks one: the first usable member in the pool's own order, preferring
    one that still has credits. It never switches anything by itself; switching
    is the caller's decision, and silently moving spend to another account is
    exactly the kind of surprise this module exists to avoid.
    """
    if accounts is None:
        accounts = [row for row in (visible_accounts_for(region).get("accounts") or [])
                    if isinstance(row, dict)]
    members = set(state(region).get("members") or [])
    pool_rows = [row for row in accounts if not members or str(_pick(row, "id", "account_id") or "") in members]
    ranked = rank(pool_rows, region)
    failed = [
        {"id": str(_pick(row, "id", "account_id") or ""), "name": _name_of(row, ""),
         "detail": _failure_text(row) if "None" not in _failure_text(row) else "被限流或凭据失效"}
        for row in ranked
        if _is_limited(row, region)
    ]
    usable = [row for row in ranked if not _is_limited(row, region)]
    if usable:
        funded = [row for row in usable if (_credit_of(row) or 0) > 0]
        pick = (funded or usable)[0]
        if funded:
            reason = "还有积分"
        elif any(_credit_of(row) is not None for row in usable):
            reason = "可用但没有余额，用之前先确认"
        else:
            reason = "可用（余额还没取到）"
        chosen = {
            "id": str(_pick(pick, "id", "account_id") or ""),
            "name": _name_of(pick, ""),
            "credits": _credit_of(pick),
            "reason": reason,
        }
    else:
        chosen = None
        reason = "池里没有可用账号" if pool_rows else "池是空的，先登录一个"
    return {"ok": True, "failed": failed, "suggest": chosen, "reason": reason}

