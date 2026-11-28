"""When each model first appeared, so "新模型" is a recorded fact.

The roster comes from the upstream and its order changes without notice. A model
that was added overnight looks exactly like one that was there for a month, and
a badge that guesses from position is wrong the first time the order shifts.

So we write the first sighting down. A model is "new" while its first sighting
is inside the window — not only on the single refresh that happened to see it
appear, which would make the badge vanish before anyone reads it.

Storage is one small JSON file under the bridge dir, keyed by model id. Nothing
here is sent anywhere.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Iterable

DEFAULT_WINDOW_DAYS = 7

#: Over this many ids in one roster, the reading is SHAPE DRIFT, not an arrival.
#: A whole-site list coming back by accident would otherwise stamp hundreds of ids
#: as "new this week" and teach the user to ignore the badge. Over the cap nothing
#: is written and nothing is announced; the old map stays and self-heals.
MAX_IDS = 200

REGIONS = ("cn", "global")


def _region(name: Any) -> str:
    text = str(name or "").strip().lower()
    return text if text in REGIONS else "cn"


def root() -> Path:
    """The state home. `WORKBUDDY_STATE_DIR` wins so a sandbox carries this file too.

    Hard-coding `$HOME` here was the bug: a test run wrote first-sighting stamps into
    the user's real store, so the *next* run saw a populated baseline and could never
    reproduce the first-run case.
    """
    override = os.environ.get("WORKBUDDY_STATE_DIR")
    return Path(override) if override else Path.home() / ".workbuddy2api"


def path(region: str | None = None) -> Path:
    """One file per region: the CN and global rosters are separate lists.

    A shared file let a global refresh stamp ids that only exist in the CN catalog
    (and the reverse), so "new model" was reported for the wrong region — the same
    leak the pool and daily-done stores already guard against.
    """
    slug = _region(region)
    if slug == "cn":
        return root() / "roster-seen.json"
    return root() / f"roster-seen.{slug}.json"


def load(at: Path | None = None) -> dict[str, int]:
    """Model id -> first sighting (epoch seconds). Corrupt file means empty."""
    try:
        data = json.loads((at or path()).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, int] = {}
    for key, value in data.items():
        if isinstance(key, str) and isinstance(value, int):
            out[key] = value
    return out


def record(ids: Iterable[str], at: Path | None = None, *, now: int | None = None) -> dict[str, int]:
    """Note these ids as seen. Returns only the ones that were NEW this call."""
    stamp = int(now if now is not None else time.time())
    wanted = [item for item in ids if isinstance(item, str) and item]
    # Over the cap this is shape drift, not an arrival (see MAX_IDS). Refusing the
    # whole round — rather than keeping the first 200 — is what stops the count
    # oscillating: evicting by "keep the newest" re-stamps and re-announces ids that
    # are still in the catalog, so the badge grows every round instead of settling.
    if len(wanted) > MAX_IDS:
        return {}
    store = load(at)
    # First run is a baseline, not an arrival: marking the whole catalogue "new"
    # for a week teaches the user to ignore the badge.
    baseline = not store
    fresh: dict[str, int] = {}
    changed = False
    for model_id in wanted:
        if model_id in store:
            continue
        # 0 = "was already here when we started looking". Not a date, and never
        # inside the window, so a baseline cannot masquerade as an arrival.
        store[model_id] = 0 if baseline else stamp
        if not baseline:
            fresh[model_id] = stamp
        changed = True
    if changed:
        target = at or path()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            import state_files as _sf

            _sf.write_json(target, store, indent=2)
        except OSError:
            pass
    return fresh


def recent(
    days: int = DEFAULT_WINDOW_DAYS,
    at: Path | None = None,
    *,
    now: int | None = None,
) -> dict[str, int]:
    """Ids first seen within `days`, OLDEST first.

    Ascending on purpose (upstream `freshIdsOf` does the same): the callers show
    only the first few names, and the ones seen EARLIEST are the ones closest to
    expiring — and the ones the reader most likely already met, so they are the
    ones that need "it really only just appeared" said about them.

    The window is exclusive at the far edge: a stamp exactly `days` old is no
    longer new. `>=` made a 7-day-old model new for one extra second, which the
    upstream's `<` comparison does not.
    """
    stamp = int(now if now is not None else time.time())
    cutoff = stamp - days * 86400
    store = load(at)
    fresh = {k: v for k, v in store.items() if v > 0 and v > cutoff}
    return dict(sorted(fresh.items(), key=lambda kv: kv[1]))


def mark(
    rows: list[dict[str, Any]],
    *,
    days: int = DEFAULT_WINDOW_DAYS,
    at: Path | None = None,
    region: str | None = None,
    record_now: bool = True,
) -> list[dict[str, Any]]:
    """Add `first_seen` and `new` to roster rows, in place and returned.

    `record_now` is what makes the first call meaningful: the very first refresh
    after install would otherwise mark every model as new, which is true once
    and noise forever. Callers that only want to annotate pass False.

    `region` picks that roster's own history file — a CN sighting says nothing
    about the global catalog, and one shared table reported the wrong region's
    arrivals.
    """
    target = at if at is not None else path(region)
    ids = [row.get("id") for row in rows if isinstance(row, dict) and row.get("id")]
    if record_now:
        record([i for i in ids if isinstance(i, str)], target)
    store = load(target)
    window = recent(days, target)
    for row in rows:
        if not isinstance(row, dict):
            continue
        model_id = row.get("id")
        first = store.get(model_id) if isinstance(model_id, str) else None
        if isinstance(first, int) and first > 0:
            row["first_seen"] = first
        row["new"] = bool(isinstance(model_id, str) and model_id in window)
    return rows


def summary(
    rows: list[dict[str, Any]],
    *,
    days: int = DEFAULT_WINDOW_DAYS,
    at: Path | None = None,
    region: str | None = None,
) -> str:
    """One line for the roster footer: how many are new, and which."""
    fresh = recent(days, at if at is not None else path(region))
    if not fresh:
        return ""
    names = [
        str(row.get("name") or row.get("id"))
        for row in rows
        if isinstance(row, dict) and row.get("id") in fresh
    ]
    if not names:
        return f"{len(fresh)} 个新模型（已不在目录里）"
    shown = "、".join(names[:3]) + ("…" if len(names) > 3 else "")
    return f"{len(names)} 个新模型（{days} 天内首次出现）：{shown}"
