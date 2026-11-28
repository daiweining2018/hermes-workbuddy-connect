"""Install (or refresh) the bundled ``workbuddy`` model-provider plugin.

参考：dsh-connect-workbuddy（MIT, LaoDing）— `src/index.ts` 里「一个插件同时持有
adapter 与 directory 两条注册、区域开关靠整条 replace 摘除而不是只藏 tab」的分工。
改动：Hermes 的 standalone 插件不能直接注册 provider，因此这里把自带 `provider/`
半边复制进用户 provider 目录；`sync_model_settings` 另把勾选/上下文/推理档写进
`overrides.json`，并让 `catalog.json` 变成可选依赖（它在本仓库并不存在）。

Hermes resolves a provider only from ``$HERMES_HOME/plugins/model-providers/<name>/``
or a plugin dir whose manifest says ``kind: model-provider``. A ``standalone``
plugin cannot register one — so this plugin copies its own ``provider/`` half into
the user-plugin provider directory at load time. That makes the install a single
step for the user, and keeps the two halves version-locked.

Idempotent: a version stamp short-circuits the copy; a plugin upgrade rewrites it.
"""

from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PROVIDER_NAME = "workbuddy"
GLOBAL_PROVIDER_NAME = "workbuddy-global"
_FILES = ("__init__.py", "plugin.yaml", "catalog.json")
_STAMP = ".installed-by-hermes-workbuddy-connect"


import local_store

def _version() -> str:
    try:
        import plugin_version

        return plugin_version.VERSION
    except Exception:  # noqa: BLE001 - an unstamped copy reports "0", never a crash
        return "0"


def provider_target(name: str = PROVIDER_NAME) -> Path:

    return local_store.hermes_home() / "plugins" / "model-providers" / name


def global_source_dir() -> Path:
    return Path(__file__).resolve().parent / "provider_global"


def _region_catalogs() -> dict[str, str]:
    """Model ids per region, read from each region's own account.

    A region with no account gets no provider at all: listing models nobody can
    pay for is worse than listing nothing, because every one of them fails on
    first use. The region is decided by the credential's own domain, never by
    the model id.
    """
    try:
        import upstream
    except Exception:  # noqa: BLE001 - no roster means "no models", not a broken install
        return {"cn": "", "global": ""}
    out: dict[str, str] = {}
    for region in ("cn", "global"):
        try:
            data = upstream.roster(region=region)
        except Exception:  # noqa: BLE001 - one dead region must not empty the other
            data = {"ok": False}
        out[region] = ",".join(m["id"] for m in data.get("models", [])) if data.get("ok") else ""
    return out


def source_dir() -> Path:
    return Path(__file__).resolve().parent / "provider"


def _source_file(name: str) -> Path | None:
    """``provider/<name>`` when it exists, else the plugin root (``catalog.json``)."""
    candidates = (source_dir() / name, Path(__file__).resolve().parent / name)
    for path in candidates:
        if path.is_file():
            return path
    return None


def ensure_provider(*, force: bool = False) -> dict[str, object]:
    """Copy the provider half into place, one provider per region with an account."""
    src = source_dir()
    dst = provider_target()
    if not src.is_dir():
        return {"ok": False, "detail": f"缺少 provider/ 目录：{src}"}
    regions = _region_catalogs()
    _ensure_global_provider(regions.get("global", ""), force=force)

    version = _version()
    stamp = dst / _STAMP
    if not force and stamp.is_file():
        try:
            if stamp.read_text(encoding="utf-8").strip() == version:
                return {"ok": True, "changed": False, "path": str(dst), "version": version}
        except OSError:
            pass

    try:
        dst.mkdir(parents=True, exist_ok=True)
        for name in _FILES:
            source = _source_file(name)
            if source is not None:
                shutil.copyfile(source, dst / name)
        stamp.write_text(version, encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "detail": f"写入 {dst} 失败：{exc}"}
    try:
        sync_model_settings()
    except Exception as exc:  # noqa: BLE001 - settings sync must never block installation
        logger.warning("model settings sync failed: %s", exc)
    logger.info("workbuddy provider installed at %s (v%s)", dst, version)
    return {"ok": True, "changed": True, "path": str(dst), "version": version}


def _ensure_global_provider(model_ids: list[str], *, force: bool = False) -> None:
    """Install workbuddy-global when that region has an account, remove it otherwise.

    Removal is deliberate: a provider whose region has no credential can only
    produce failures, and Hermes would keep it in the picker forever.
    """
    dst = provider_target(GLOBAL_PROVIDER_NAME)
    if not model_ids:
        if dst.is_dir():
            shutil.rmtree(dst, ignore_errors=True)
            logger.info("workbuddy-global provider removed (no global account)")
        return
    src = global_source_dir()
    if not src.is_dir():
        return
    try:
        dst.mkdir(parents=True, exist_ok=True)
        for name in ("__init__.py", "plugin.yaml"):
            source = src / name
            if source.is_file():
                shutil.copyfile(source, dst / name)
        import upstream

        roster = upstream.roster(region="global")
        catalog: dict[str, dict[str, object]] = {}
        for model in roster.get("models", []) if roster.get("ok") else []:
            catalog[str(model["id"])] = {
                "maxInputTokens": model.get("maxInputTokens"),
                "maxOutputTokens": model.get("maxOutputTokens"),
                "supportsImages": model.get("supportsImages"),
                "supportsReasoning": model.get("supportsReasoning"),
                "disabledMultimodal": model.get("disabledMultimodal"),
            }
        payload = json.dumps(catalog, ensure_ascii=False, indent=2, sort_keys=True)
        (dst / "catalog-global.json").write_text(payload + "\n", encoding="utf-8")
        (dst / _STAMP).write_text(_version(), encoding="utf-8")
        logger.info("workbuddy-global provider installed at %s (%d models)", dst, len(catalog))
    except OSError as exc:
        logger.warning("workbuddy-global provider install failed: %s", exc)

def sync_model_settings() -> dict[str, object]:
    """Make per-model settings real: drop disabled models, merge explicit overrides.

    Only *explicit* user values are merged. ``model_settings.to_overrides()``
    emits a full default row per model, which is right for the provider's own
    view but wrong here — writing it would overwrite a hand-set
    ``supports_vision: true`` with the default ``false``, and would pin
    ``supports_reasoning: false`` on models that reason fine.

    ``enabled`` is the exception and is written for EVERY model in the region's
    roster, ticked or not. The provider's model list is built from these rows, so
    writing only the models the user happened to touch left every other model
    without a row — and "no row" reads as "not ticked", which the picker turned
    into "hide it". The result was the opposite of the card: the picker offered
    only the few models with a row and dropped the ticked ones it had no row for.
    Writing the resolved state for all of them keeps the two views agreeing.
    """
    try:
        import model_settings
    except Exception:  # noqa: BLE001 - reported to the caller as a missing dependency
        return {"ok": False, "detail": "缺少 model_settings"}
    result: dict[str, object] = {"ok": True, "disabled": 0, "overrides": 0}
    # Each provider gets its OWN region's settings. Loading once and applying the
    # same map to both is what let a CN toggle delete a global model: the two
    # regions are separate catalogs with their own ids and prices, so a setting
    # saved against one must never be pushed into the other.
    for name, region in ((None, "cn"), (GLOBAL_PROVIDER_NAME, "global")):
        target = provider_target() if name is None else provider_target(name)
        catalog_path = target / "catalog.json"
        settings = model_settings.load(region)
        # `catalog.json` is a seed snapshot that this install does not have — it is
        # optional, and its absence used to `continue` the whole region, so
        # `overrides.json` was never written and every model stayed offered in the
        # picker regardless of the tick boxes. The seed only matters for the
        # `context_window` ceiling; without it the user's own number is written
        # verbatim, which is the honest fallback.
        catalog: dict[str, Any] = {}
        if catalog_path.is_file():
            try:
                loaded = json.loads(catalog_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    catalog = loaded
            except (OSError, ValueError):
                catalog = {}
        removed = 0
        for model_id, options in settings.items():
            if options.get("enabled") is False and model_id in catalog:
                del catalog[model_id]
                removed += 1
        if removed:
            import state_files
            state_files.write_json(catalog_path, catalog, indent=2)
            result["disabled"] = int(result["disabled"]) + removed

        overrides_path = target / "overrides.json"
        try:
            existing = json.loads(overrides_path.read_text(encoding="utf-8")) if overrides_path.is_file() else {}
        except (OSError, ValueError):
            existing = {}
        if not isinstance(existing, dict):
            existing = {}
        touched = 0
        for model_id, options in settings.items():
            row = existing.get(model_id)
            if not isinstance(row, dict):
                row = {}
            # `enabled` must travel to the provider: the card's unticked box has to
            # mean "the picker does not offer it". It was never written before, so
            # every model in the catalog showed up regardless of the boxes.
            if isinstance(options.get("enabled"), bool):
                row["enabled"] = bool(options["enabled"])
                touched += 1
            if options.get("vision") is not None:
                row["supports_vision"] = bool(options["vision"])
                touched += 1
            window = options.get("context_window")
            if window:
                ceiling = (catalog.get(model_id) or {}).get("maxInputTokens") or 0
                row["context_window"] = int(min(int(window), ceiling)) if ceiling else int(window)
                touched += 1
            if row:
                existing[model_id] = row
        if touched:
            overrides_path.parent.mkdir(parents=True, exist_ok=True)
            import state_files
            state_files.write_json(overrides_path, existing, indent=2)
            result["overrides"] = touched
    return result


#: Region switches live with the plugin's other settings, not in config.yaml.
def _settings_path():
    import os
    from pathlib import Path

    root = os.environ.get("WORKBUDDY_STATE_DIR")
    base = Path(root) if root else Path.home() / ".workbuddy2api"
    return base / "plugin-settings.json"


def region_settings() -> dict[str, bool]:
    import json

    try:
        data = json.loads(_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    regions = data.get("regions") if isinstance(data, dict) else None
    return {str(k): bool(v) for k, v in (regions or {}).items()} if isinstance(regions, dict) else {}


def set_region_enabled(region: str, enabled: bool) -> dict[str, object]:
    """Turn a region's provider on or off.

    The CN side cannot be switched off — it is the plugin's reason to exist and the
    only region most machines have. The global side is installed/removed for real, so
    "off" means the picker stops offering models nobody can pay for.
    """
    import json

    region = "global" if region == "global" else "cn"
    if region == "cn" and not enabled:
        return {"ok": False, "error": "国内版不能关闭：插件本身依赖它"}

    path = _settings_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if not isinstance(data, dict):
            data = {}
        regions = data.get("regions") if isinstance(data.get("regions"), dict) else {}
        regions[region] = bool(enabled)
        data["regions"] = regions
        path.parent.mkdir(parents=True, exist_ok=True)
        import state_files
        state_files.write_json(path, data, indent=2)
    except OSError as exc:
        return {"ok": False, "error": str(exc)}

    if region == "global":
        import upstream

        if not enabled:
            _ensure_global_provider([])
        else:
            roster = upstream.roster(region="global")
            ids = [str(m["id"]) for m in roster.get("models", [])] if roster.get("ok") else []
            _ensure_global_provider(ids)
    return {"ok": True, "region": region, "enabled": bool(enabled)}
