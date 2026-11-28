"""Probe reason/age/source, manual order and new-model badges — the last four blocks.

Ported against the upstream modules, whose doc headers state the rule each exists for:
`probe-reason.ts` (a wall of JSON where the row's point should be), `probe-age.ts`
(which writer produced the measurement, and when), `manual-order.ts` (a saved order
that survives a refresh), `new-model-ids.ts` (one normaliser, two surfaces).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

# ── probe reason ──────────────────────────────────────────────────────────────

#: Outcomes whose own label already says everything; an inline reason would repeat it.
#: `ok` is here because a successful probe has nothing to explain. The other three are
#: the upstream's own list (`probe-reason.ts`): each label states the finding AND its
#: remedy, while the recorded body is the same quota/busy envelope — printing it in a
#: 72-character cell buries the sentence the label was written to translate. In
#: particular `out-of-credit`'s body says "credits exhausted" and `account-restricted`'s
#: says "request illegal", which asserts a different subject than the label does.
SELF_EXPLANATORY = {"ok", "rate-limited", "model-busy", "out-of-credit", "account-restricted"}
REASON_LIMIT = 72


def human_sentence_of(message: str) -> str | None:
    """`{"code":6004,"msg":"…","requestId":"…"}` → the `msg` sentence."""
    if not message.startswith("{"):
        return None
    try:
        parsed = json.loads(message)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    msg = parsed.get("msg")
    return msg if isinstance(msg, str) and msg else None


def strip_transport_prefix(message: str) -> str:
    prefix = "transport error:"
    return message[len(prefix):].lstrip() if message.startswith(prefix) else message


def inline_probe_reason(outcome: str, message: str | None) -> str | None:
    """The short inline reason for one measurement, or None when it adds nothing."""
    if not message:
        return None
    if outcome in SELF_EXPLANATORY:
        return None
    text = (human_sentence_of(message) or strip_transport_prefix(message)).strip()
    if not text:
        return None
    return text if len(text) <= REASON_LIMIT else text[: REASON_LIMIT - 1] + "…"


# ── probe age / source ────────────────────────────────────────────────────────

MINUTE_MS = 60_000
HOUR_MS = 3_600_000
DAY_MS = 86_400_000


def probe_age_text(at_ms: float, now_ms: float | None = None) -> str:
    """How old a measurement is. Never prints a negative age."""
    now = now_ms if now_ms is not None else time.time() * 1000
    age = max(0.0, now - float(at_ms or 0))
    if age < MINUTE_MS:
        return "刚刚"
    if age < HOUR_MS:
        return f"{round(age / MINUTE_MS)} 分钟前"
    if age < 2 * DAY_MS:
        return f"{round(age / HOUR_MS)} 小时前"
    return f"{round(age / DAY_MS)} 天前"


def probe_source_text(source: str | None) -> str | None:
    """Who wrote the measurement; None when the record predates the field.

    None is a real answer, rendered as 来源未知 — guessing the likelier of the two
    would put a confident wrong label on the one row the user is asking about.
    """
    if source == "test-batch":
        return "由测试写入"
    if source == "live-request":
        return "由实时请求写入"
    return None


# ── manual order ──────────────────────────────────────────────────────────────


def settings_path() -> Path:
    root = os.environ.get("WORKBUDDY_STATE_DIR")
    base = Path(root) if root else Path.home() / ".workbuddy2api"
    return base / "plugin-settings.json"


def read_pref(key: str) -> Any:
    """One preference out of `plugin-settings.json`, or None.

    Pool preferences (target model, probe size) live in the SAME document as the
    manual order because they are one "what the pool should do" surface: the card
    saves them together behind one Save button, and two files would let a
    half-finished save leave the pool with one new value and one old.
    """
    return _settings().get(key)


def write_prefs(patch: dict[str, Any]) -> dict[str, Any]:
    """Merge `patch` into the settings document and write it atomically.

    Read-modify-write, not overwrite: `regions`, `orderAccountIds` and the
    switches share this file, and a blind write would silently drop whichever of
    them the caller did not happen to send.
    """
    data = _settings()
    data.update(patch)
    return _save(data, "settings")


def _save(data: dict[str, Any], field: str) -> dict[str, Any]:
    """Persist the shared settings document through the repo's atomic writer.

    A fixed ``plugin-settings.json.tmp`` was the bug: the card, the CLI and the
    auto-check-in switch can all write this one file, and two writers using the
    same temp name let one rename the other's half-written copy into place.
    """
    try:
        import state_files

        state_files.write_json(settings_path(), data, indent=2)
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, field: data.get(field) if field != "settings" else data}


def _settings() -> dict[str, Any]:
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_order_account_ids() -> list[str]:
    order = _settings().get("orderAccountIds")
    if not isinstance(order, list):
        return []
    return [str(item).strip() for item in order if isinstance(item, str) and str(item).strip()]


def write_order_account_ids(ids: list[str]) -> dict[str, Any]:
    """Persist the manual order. Unknown ids are kept — they may come back."""
    data = _settings()
    data["orderAccountIds"] = [str(item).strip() for item in ids if str(item).strip()]
    result = _save(data, "orderAccountIds")
    if not result.get("ok"):
        return result
    return {"ok": True, "orderAccountIds": data["orderAccountIds"]}


def apply_manual_order(rows: list[dict[str, Any]], ids: list[str] | None = None) -> list[dict[str, Any]]:
    """Rows in the saved order; anything not in the order keeps its place at the end."""
    order = ids if ids is not None else read_order_account_ids()
    if not order:
        return list(rows)
    rank = {account_id: index for index, account_id in enumerate(order)}
    known = [row for row in rows if str(row.get("id")) in rank]
    known.sort(key=lambda row: rank[str(row.get("id"))])
    rest = [row for row in rows if str(row.get("id")) not in rank]
    return known + rest


# ── new-model ids ─────────────────────────────────────────────────────────────


def normalize_new_model_ids(raw: Any) -> list[str]:
    """The ids a document reports as first seen by this machine.

    Three filters, none optional: not-a-list answers [] (a missing field means
    "nothing to show", never an error); non-strings and blank ids are dropped;
    duplicates collapse, first occurrence wins.
    """
    if not isinstance(raw, list):
        return []
    seen: set[str] = set()
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        value = item.strip()
        if not value or value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out
