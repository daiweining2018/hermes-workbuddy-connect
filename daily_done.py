"""What already happened today, per account, in the user's own local day.

The bridge forgets a check-in the moment it restarts, and upstream's "you already
signed in" answer costs a round-trip to hear. This file remembers the answer for
the rest of the local day::

    ~/.workbuddy2api/daily-done.json
    {"day": "2026-11-21", "checkin": ["acct_..."], "redeem": [], "activity": []}

Three rules, each because the alternative is worse:

* **The local calendar day is the key.** The user lives in one timezone; a
  record that survives midnight either suppresses tomorrow's check-in or
  demands a manual reset, so a stored day that is not today simply reads empty.
* **Ids only, never credentials.** Nothing here can be replayed as a login, and
  an oversized or whitespace-bearing string is refused rather than persisted —
  account ids are short, tokens are not.
* **A broken file is an empty file.** This store is a convenience; it must never
  be the reason a batch action fails, so every read degrades instead of raising.

``checkin`` is the only kind in use today; ``redeem``/``activity`` are already in
the shape so adding one later never means a file migration.

Every function takes an optional ``at`` directory so the caller can keep the store
beside its own state files — a redirected pool then carries the store with it
instead of leaving today's marks in the real file.

Stdlib only, like the rest of the Python half.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
from pathlib import Path
from typing import Any

KINDS = ("checkin", "redeem", "activity")
_MAX_ID_LEN = 128


# ── paths ─────────────────────────────────────────────────────────────────────

def root() -> Path:
    """The state home, next to the pool's own state files.

    `WORKBUDDY_STATE_DIR` wins so a test sandbox (or a relocated state dir) carries
    this store with it. Hard-coding `$HOME` here is what makes a test run leave
    marks in the user's real store — and then the *next* run fails on leftovers.
    """
    override = os.environ.get("WORKBUDDY_STATE_DIR")
    return Path(override) if override else Path.home() / ".workbuddy2api"


REGIONS = ("cn", "global")
DEFAULT_REGION = "cn"


def _region(name: Any) -> str:
    """A region slug, defaulting to the CN side the plugin is built around."""
    text = str(name or "").strip().lower()
    return text if text in REGIONS else DEFAULT_REGION


def state_path(region: str | None = None) -> Path:
    """This store's file for a region — the anchor other day-scoped logs hang off.

    ``auto_checkin`` puts its attempt log beside this file, so the path has to be
    a real function of the module rather than an attribute a test injects. It was
    the latter for a while: ``attempts_path()`` called ``daily_done.state_path``
    and got ``AttributeError`` in production, which the read path swallowed — so
    the panel's "tried N times today" line could never appear.
    """
    return path(None, region)


def path(at: str | Path | None = None, region: str | None = None) -> Path:
    """One file per region; the CN side keeps the original name.

    Regions have INDEPENDENT daily limits — a CN account's check-in does not mark a
    global one done, and both can be signed on the same calendar day. A single
    flat file made them share one array, so signing one region silently suppressed
    the other. The CN file keeps the old name so an existing store is not lost.
    """
    base = Path(at) if at is not None else root()
    slug = _region(region)
    if slug == DEFAULT_REGION:
        return base / "daily-done.json"
    return base / f"daily-done.{slug}.json"


def today() -> str:
    """The local calendar day, ``YYYY-MM-DD`` — everything here is scoped by it."""
    return _dt.date.today().isoformat()


# ── shape ─────────────────────────────────────────────────────────────────────

def _blank(day: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {"day": day or today()}
    for kind in KINDS:
        data[kind] = []
    return data


def _clean_id(value: Any) -> str:
    """An account id, or ``""``.

    Ids are short opaque strings; a token is hundreds of characters and often
    carries whitespace once pasted. Both are refused here, so a credential can
    never end up in this file even if a caller passes one by mistake.
    """
    text = str(value or "").strip()
    if not text or len(text) > _MAX_ID_LEN:
        return ""
    if any(character.isspace() for character in text):
        return ""
    return text


def _normalise(raw: Any) -> dict[str, Any]:
    """A stored document in canonical shape; stale or malformed reads as empty."""
    if not isinstance(raw, dict) or str(raw.get("day") or "") != today():
        return _blank()
    data = _blank()
    for kind in KINDS:
        values = raw.get(kind)
        ids: list[str] = []
        for value in values if isinstance(values, list) else []:
            text = _clean_id(value)
            if text and text not in ids:
                ids.append(text)
        data[kind] = ids
    return data


def _store(data: dict[str, Any], at: str | Path | None = None,
           region: str | None = None) -> None:
    """Write atomically: the card and the CLI may both write at the same instant.

    A fixed ``<name>.tmp`` was the bug: two writers used the SAME temp name, so one
    could rename the other's half-written file into place (or lose it to
    ``FileNotFoundError``). ``state_files.write_json`` uses ``mkstemp`` in the
    target's directory, fsyncs, and retries the Windows sharing violation — the
    repo's one atomic-write implementation, so this file stops having its own.

    A document whose day is no longer today is NOT written. The caller read it
    before midnight and is writing after: those ids belong to yesterday, and
    persisting them would overwrite whatever today's other writer just recorded.
    Dropping the write loses nothing — a mark for the day that just ended is
    exactly what the next read discards anyway.
    """
    if str(data.get("day") or "") != today():
        return
    import state_files

    state_files.write_json(path(at, region), data, indent=1)


def _kind(name: Any) -> str:
    text = str(name or "").strip().lower()
    return text if text in KINDS else ""


# ── reads ─────────────────────────────────────────────────────────────────────

def load(at: str | Path | None = None, region: str | None = None) -> dict[str, Any]:
    """Today's record for one region. A different day, or an unreadable file, is empty."""
    try:
        raw = json.loads(path(at, region).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _blank()
    return _normalise(raw)


def done_ids(kind: str = "checkin", at: str | Path | None = None,
             region: str | None = None) -> list[str]:
    """Account ids already done for ``kind`` today in *region*, in the order marked."""
    name = _kind(kind)
    if not name:
        return []
    values = load(at, region).get(name)
    return list(values) if isinstance(values, list) else []


def is_done(kind: str, account_id: str, at: str | Path | None = None,
            region: str | None = None) -> bool:
    """Whether this account already completed ``kind`` today in *region*."""
    text = _clean_id(account_id)
    return bool(text) and text in done_ids(kind, at, region)


# ── writes ────────────────────────────────────────────────────────────────────

def mark_done(kind: str, account_id: str, at: str | Path | None = None,
              region: str | None = None) -> list[str]:
    """Record one account as done for ``kind`` today; returns the new id list.

    Marking twice is a no-op rather than an error: two paths (a batch and the
    bridge's own timer) can both report the same success.
    """
    name = _kind(kind)
    text = _clean_id(account_id)
    if not name or not text:
        return done_ids(name, at, region) if name else []
    data = load(at, region)
    ids = data.get(name)
    if not isinstance(ids, list):
        ids = []
    if text not in ids:
        ids.append(text)
        data[name] = ids
        _store(data, at, region)
    return list(ids)


def clear(kind: str | None = None, at: str | Path | None = None,
          region: str | None = None) -> dict[str, Any]:
    """Forget today's record — one kind, or all of them when ``kind`` is None."""
    data = load(at, region)
    name = _kind(kind) if kind is not None else ""
    if kind is None:
        data = _blank()
    elif name:
        data[name] = []
    else:
        return data
    _store(data, at, region)
    return data
