"""Paths and local files this plugin owns — the part of `bridge.py` that was never about a bridge.

`bridge.py` did two unrelated jobs:

* **local state** — where the plugin keeps its logs, the account store path, the pool settings file
  read from disk. None of this talks to anything; it is `Path` arithmetic over `~/.hermes` and the
  WorkBuddy account directory.
* **a supervisor for the `workbuddy2api` proxy on port 8790** — start it, stop it, poll it, read its
  logs. That is the part DSH does not have, and it is gone.

The local half moved here under a name that says what it is. Everything that used to import
`bridge` for a path or a settings read now imports this.

The account store: the WorkBuddy desktop client writes `account-*.json` documents into
`~/.workbuddy2api/accounts` (that directory name belongs to the CLIENT, not to any proxy — it is
where the app keeps sign-ins). Reading it is how this plugin learns which accounts exist, so the
path has to stay; only the proxy supervision went away.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def hermes_home() -> Path:
    """Active Hermes profile home (`$HERMES_HOME` when set)."""
    env = os.environ.get("HERMES_HOME")
    if env:
        return Path(env)
    return Path.home() / ".hermes"


def data_dir() -> Path:
    """Plugin-owned state directory (logs, report files). Created on demand.

    ``WORKBUDDY_STATE_DIR`` wins, matching the other 15 modules that resolve the
    state root. This function used to read ``WORKBUDDY_HOME`` instead, so a test
    that set only one of the two names was half-sandboxed: `pool`, `credentials`
    and the rest still resolved into the user's real ``~/.workbuddy2api`` while
    only this directory moved. `WORKBUDDY_HOME` is still honoured as a second
    choice so an existing setup does not change location.
    """
    override = os.environ.get("WORKBUDDY_STATE_DIR") or os.environ.get("WORKBUDDY_HOME")
    path = Path(override) if override else (hermes_home() / "workbuddy")
    path.mkdir(parents=True, exist_ok=True)
    return path


def accounts_dir() -> Path:
    """Where the WorkBuddy client keeps its `account-*.json` documents.

    An explicit `WORKBUDDY_ACCOUNTS_DIR` wins; otherwise the state dir's
    `accounts/` — which is what `WORKBUDDY_STATE_DIR` (and the tests that use it)
    mean by "the sandbox". This is a READ path — nothing here starts or stops a
    process.
    """
    explicit = os.environ.get("WORKBUDDY_ACCOUNTS_DIR")
    if explicit:
        return Path(explicit)
    root = os.environ.get("WORKBUDDY_STATE_DIR")
    base = Path(root) if root else Path.home() / ".workbuddy2api"
    return base / "accounts"


def account_files() -> list[Path]:
    """Every `account-*.json` under :func:`accounts_dir`, sorted for stable iteration."""
    directory = accounts_dir()
    if not directory.is_dir():
        return []
    return sorted(directory.glob("account-*.json"))


def read_json(path: Path, default: Any = None) -> Any:
    """A file's JSON content, or `default` when it is missing or unreadable."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


#: The two switches the desktop client keeps in `account-manager-state-v1.json`.
#: This plugin reads them (the CLI and the status card both display them) but the
#: file belongs to the client, so the plugin's own answer goes to its own state dir
#: and is overlaid on top of whatever the client last wrote.
LOCAL_SETTING_KEYS = ("auto_switch_on_429", "auto_checkin_enabled")


def _settings_override_path() -> Path:
    """Where THIS plugin records its own answer to the two switches."""
    return data_dir() / "account-manager-state-v1.json"


def _unwrap_settings(document: Any) -> dict[str, Any]:
    """`{version, settings: {...}}` → the settings; a bare dict is its own settings."""
    if not isinstance(document, dict):
        return {}
    inner = document.get("settings")
    if isinstance(inner, dict):
        return inner
    # A file without the wrapper is treated as the settings themselves, which is what an
    # older layout looked like.
    return document


def local_settings() -> dict[str, Any]:
    """The pool settings the client stores beside its accounts.

    `account-manager-state-v1.json` carries `auto_switch_on_429` / `auto_checkin_enabled` / cooldowns.
    Reading it here rather than through a running process means the settings are correct even when
    nothing is running — which is the state a fresh install is in.

    The client's file is read-only for us, so `save_local_settings()` writes a copy of
    the same shape under the plugin's own state dir; that copy is overlaid last, because
    an explicit choice made in this plugin must win over whatever the client wrote
    earlier. Without the overlay the card's switches had nowhere to land: the write went
    to the shim's settings file, which does not carry these keys, so it was dropped
    while still reporting success.
    """
    # The file is {version, settings: {...}, cooldowns}. Callers ask for the SETTINGS, so unwrap
    # that key — returning the whole document made every reader see None for the values it asked
    # about, which is the bug the direct-branch test was written for.
    merged = _unwrap_settings(read_json(accounts_dir() / "account-manager-state-v1.json", {}))
    try:
        overlay = _unwrap_settings(read_json(_settings_override_path(), {}))
    except OSError:
        overlay = {}
    if overlay:
        merged = {**merged, **{key: value for key, value in overlay.items()
                               if key in LOCAL_SETTING_KEYS}}
    return merged


def save_local_settings(patch: dict[str, Any]) -> dict[str, Any]:
    """Persist the two pool switches; answers `{ok, saved, changed}`.

    Only the keys in :data:`LOCAL_SETTING_KEYS` are accepted. The document is written
    atomically and read back, because a write that returns without raising can still
    leave a different file — and a switch that only *looks* on is the failure the
    read-back exists to catch.
    """
    wanted = {key: bool(patch[key]) for key in LOCAL_SETTING_KEYS if key in (patch or {})}
    if not wanted:
        return {"ok": False, "saved": False, "changed": {},
                "error": f"没有可写入的键（只接受 {', '.join(LOCAL_SETTING_KEYS)}）"}
    path = _settings_override_path()
    document = read_json(path, {})
    if not isinstance(document, dict):
        document = {}
    settings = document.get("settings")
    if not isinstance(settings, dict):
        settings = {}
    settings.update(wanted)
    document = {**document, "version": document.get("version") or 2, "settings": settings}
    try:
        import state_files

        state_files.write_json(path, document, indent=2, sort_keys=True)
    except OSError as exc:
        return {"ok": False, "saved": False, "changed": {}, "error": f"设置未能写入：{exc}"}
    landed = _unwrap_settings(read_json(path, {}))
    if any(landed.get(key) != value for key, value in wanted.items()):
        return {"ok": False, "saved": False, "changed": {},
                "error": "设置写入后读回的内容不一致，可能没有真正保存"}
    return {"ok": True, "saved": True, "changed": wanted}


def account_records() -> list[tuple[str, Path, dict]]:
    """Every readable account document as (id, path, data).

    The id comes from the filename (``account-<id>.json``); the same directory also holds
    ``account-manager-state-v1.json``, which is not an account — so a row needs both an
    ``acct_`` id and an ``auth`` block.
    """
    out: list[tuple[str, Path, dict]] = []
    for path in account_files():
        data = read_json(path, None)
        if not isinstance(data, dict):
            continue
        account_id = path.stem[len("account-"):]
        if not account_id.startswith("acct_") or not isinstance(data.get("auth"), dict):
            continue
        out.append((account_id, path, data))
    return out
