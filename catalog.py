"""Model catalog: bridge model ids merged with the bundled WorkBuddy metadata.

参考：dsh-connect-workbuddy（MIT, LaoDing）— `src/catalog.ts` 的 `lastCatalog` +
`deriveCatalog` 分离：展示用「上次刷新的完整目录」，运行时用「用户勾选后的子集」。
改动：种子换成 `catalog.json`（源自 workbuddy2api 的 `models_config.json`，MIT,
© Mayer）；另加 `roster_seen` 记录名册见过的 id，让上游删掉的模型不会永远留在列表里。

The bridge advertises ids only. Per-model facts — context window, max output,
vision input, reasoning, and the credit multiplier shown in the WorkBuddy UI —
live in ``catalog.json``, generated from the bridge's own ``models_config.json``
(MIT, © Mayer) so the numbers match what the desktop app bills.

``catalog.json`` is a *seed*. The live roster reaches the catalog through
``repair()``, which writes a per-region snapshot beside the other state files
(``catalog-live.json`` for CN, ``catalog-live.global.json`` for the international
side); ``load()`` layers that snapshot over the seed. The installed
``models_config.json`` is deliberately NOT a source — it is a frozen copy of the
seed that predates the current roster, so reading it could only overwrite live
data with stale data.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

_SEED = Path(__file__).resolve().parent / "catalog.json"

#: Output field -> the spellings a source may use for it. Three sources disagree:
#: the seed and ``models_config.json`` speak camelCase (``maxInputTokens``), the
#: live roster speaks snake_case (``context`` / ``max_output`` / ``effort``).
#: Keeping only camelCase dropped every fact the roster carries, so a "repair"
#: from the roster wrote a catalog of ids and nothing else. Both spellings are
#: accepted and stored under the camelCase name the UI reads.
_FIELDS: dict[str, tuple[str, ...]] = {
    "id": ("id",),
    "name": ("name", "display_name"),
    "credits": ("credits",),
    "maxInputTokens": ("maxInputTokens", "context", "maxAllowedSize"),
    "maxOutputTokens": ("maxOutputTokens", "max_output"),
    "supportsImages": ("supportsImages", "supports_images"),
    "supportsReasoning": ("supportsReasoning", "supports_reasoning"),
    "supportsToolCall": ("supportsToolCall", "supports_tool_call"),
    "onlyReasoning": ("onlyReasoning", "only_reasoning"),
    "disabledMultimodal": ("disabledMultimodal", "disabled_multimodal"),
    "descriptionZh": ("descriptionZh", "description_zh"),
    "descriptionEn": ("descriptionEn", "description_en"),
    "tags": ("tags",),
    "isDefault": ("isDefault", "default"),
    # Badges. ``promotions`` is the roster's per-model list ([{label, color}]),
    # ``tier`` its subscription-priority marker ({label, hover}) — the card draws
    # both, so neither may be dropped.
    "promotions": ("promotions",),
    "tier": ("tier",),
    # Reasoning tier. The roster publishes a bare string, ``models_config.json``
    # a ``{"effort": ...}`` object; ``model_settings.reasoning_options`` accepts
    # either and reads the first non-empty one.
    "effort": ("effort",),
    "reasoning": ("reasoning",),
    "vendor": ("vendor",),
}

_cache: dict[str, dict[str, Any]] | None = None


def _installed_models_config() -> Path | None:
    """``models_config.json`` from an installed/extracted ``workbuddy2api`` tree."""
    candidates = [
        Path(os.environ.get("WORKBUDDY2API_SRC", "")) if os.environ.get("WORKBUDDY2API_SRC") else None,
        Path.home() / ".workbuddy2api" / "src-wo2a",
    ]
    try:
        import codebuddy_proxy  # type: ignore

        candidates.append(Path(codebuddy_proxy.__file__).resolve().parent.parent.parent)
    except Exception:  # noqa: BLE001 - the package is optional; its absence only removes a candidate
        pass
    for root in candidates:
        if not root:
            continue
        for path in (root / "models_config.json", root / "src" / "models_config.json"):
            if path.is_file():
                return path
    return None


def _normalise(models: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Rows keyed by id, with every source spelling mapped onto one name.

    A field the source did not carry is left out rather than stored as ``None``:
    ``capabilities()`` and the card both test for presence, so an absent key means
    "unknown" and a ``None`` would mean "known to be nothing".
    """
    out: dict[str, dict[str, Any]] = {}
    for model in models:
        if not isinstance(model, dict):
            continue
        mid = model.get("id")
        if not mid:
            continue
        entry: dict[str, Any] = {}
        for name, spellings in _FIELDS.items():
            for spelling in spellings:
                value = model.get(spelling)
                if value is None or value == "":
                    continue
                # ``tier`` arrives as ``None`` for the 53 models without one, and
                # ``effort`` as ``""`` for the 44 that declare no tier — neither is
                # a fact, so neither is stored.
                entry[name] = value
                break
        # ``models_config.json`` nests the tier one level down; lift it so
        # ``reasoning_options`` finds it at the top like the roster's bare string.
        if "effort" not in entry:
            nested = model.get("reasoning")
            if isinstance(nested, dict):
                for key in ("effort", "default_effort"):
                    value = nested.get(key)
                    if isinstance(value, str) and value.strip():
                        entry["effort"] = value.strip()
                        break
        out[str(mid)] = entry
    return out


#: Why the last `load()` produced what it did, for the diagnostics panel. Declared
#: before `load` so the assignment inside it is a plain module-global write.
_sources: dict[str, str] = {}


def _region_slug(region: Any) -> str:
    """One of the two products this plugin fronts; anything else means CN."""
    return "global" if str(region or "").strip().lower() == "global" else "cn"


def _cache_file(region: str | None = None) -> Path:
    """``cache_path`` for one region, tolerating the old no-argument signature.

    ``cache_path()`` took no region before the split, so a caller may still hold a
    zero-argument stand-in for it — the diagnostics test does exactly that to
    simulate a corrupt file. This is a read path that is supposed to degrade, so it
    must not raise ``TypeError`` over the shape of a path helper.
    """
    try:
        return cache_path(region)
    except TypeError:
        return cache_path()


def load(*, refresh: bool = False, region: str | None = None) -> dict[str, dict[str, Any]]:
    """Model metadata keyed by id (seed, upgraded by this region's saved snapshot).

    ``region`` selects WHICH saved snapshot is layered over the seed. The two
    regions publish different ids at different prices, so one shared snapshot let a
    global repair overwrite the CN catalog — the exact leak `repair()`'s docstring
    warns about. It defaults to CN because every existing caller means CN.
    """
    global _cache, _sources
    if not isinstance(_cache, dict):
        _cache = {}
    slug = _region_slug(region)
    if not refresh and slug in _cache:
        return _cache[slug]
    catalog: dict[str, dict[str, Any]] = {}
    # Which sources actually contributed, and which failed. Degrading silently is
    # right — a missing cache must not blank the picker — but "silently" is not the
    # same as "unexplainably": when the catalog comes out EMPTY the user sees an
    # empty model list with no way to tell a broken install from a missing file.
    # `sources` is what a diagnostics read reports.
    sources: dict[str, str] = {}
    try:
        catalog = _normalise(list(json.loads(_SEED.read_text(encoding="utf-8")).values()))
        sources["seed"] = f"ok ({len(catalog)})"
    except (OSError, ValueError) as exc:
        catalog = {}
        sources["seed"] = f"{type(exc).__name__}: {exc}"[:120]
    try:
        cached = json.loads(_cache_file(slug).read_text(encoding="utf-8"))
        if isinstance(cached, dict):
            # The cache was written by an older `repair()` that ran every row
            # through a whitelist which dropped context, output, vision and the
            # reasoning tier — 69 ids with four fields each. Normalising on read
            # costs nothing and lets a fresh roster overwrite the damage.
            added = _normalise([value for value in cached.values() if isinstance(value, dict)])
            catalog.update(added)
            sources["cache"] = f"ok (+{len(added)})"
        else:
            sources["cache"] = "not a mapping"
    except (OSError, ValueError) as exc:
        sources["cache"] = f"{type(exc).__name__}"[:60]
    # NOTE: the installed `models_config.json` is deliberately NOT a source. It is
    # byte-identical to `catalog.json` (23 models, zero value differences) but it
    # is a frozen snapshot: 11 of its ids have since left the roster and it knows
    # nothing about the 8 that arrived. Keeping it made a stale file able to
    # overwrite live data during `load()`. The live roster reaches the catalog
    # through `repair()`, which is the only path that should write.
    _cache[slug] = catalog
    _sources = sources
    return catalog


def load_sources() -> dict[str, str]:
    """Per-source outcome of the last load, so an empty catalog is explainable."""
    return dict(_sources)


def cache_path(region: str | None = None) -> Path:
    """上一次从实时名册修复出来的目录快照（跟着状态目录走）。

    每个地区一个文件：两个地区的 id 与价格都不同，共用一个文件时刷新国际版会把
    国际名册写进国内目录（`repair` 的 docstring 早就这么要求，代码却只有一个路径）。
    国内沿用原文件名，已有快照不丢。
    """
    root = os.environ.get("WORKBUDDY_STATE_DIR")
    base = Path(root) if root else Path.home() / ".workbuddy2api"
    if _region_slug(region) == "global":
        return base / "catalog-live.global.json"
    return base / "catalog-live.json"


def repair(roster_rows: list[dict[str, Any]] | None = None, *, region: str | None = None) -> dict[str, Any]:
    """用**实时名册**修复保存的模型目录（上游 issue #114/#115）。

    保存下来的目录会漂移：模型下架、新模型上架、能力位变了。上游的修法是
    "拿实时名册覆盖保存的目录"，并说清改了什么——不是静默重写。

    ``region`` 决定去问哪一边的名册。两个地区的 id 和价格都不同，所以刷新国际版
    却拿国内版名册覆盖，等于把另一边的模型写进本地区目录。
    """
    rows = roster_rows
    if rows is None:
        try:
            import upstream

            answer = upstream.roster(region=region)
            rows = answer.get("models") if isinstance(answer, dict) else None
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"取不到实时名册：{exc}"}
    if not isinstance(rows, list) or not rows:
        return {"ok": False, "error": "实时名册为空"}

    live = _normalise([row for row in rows if isinstance(row, dict)])
    slug = _region_slug(region)
    saved = load(refresh=True, region=slug)
    added = sorted(set(live) - set(saved))
    removed = sorted(set(saved) - set(live))
    try:
        path = cache_path(slug)
        path.parent.mkdir(parents=True, exist_ok=True)
        import state_files
        state_files.write_json(path, live, indent=2)
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    # Only THIS region's memo is stale: dropping both would make the other region's
    # next read re-parse two files to learn nothing new. Mutating the dict in place
    # (rather than rebinding the global) keeps a caller that already holds a catalog
    # mapping pointing at the same object.
    if isinstance(_cache, dict):
        _cache.pop(slug, None)
    return {"ok": True, "path": str(path), "region": slug, "total": len(live),
            "added": added[:20], "removed": removed[:20],
            "added_count": len(added), "removed_count": len(removed)}


def merge_with_bridge(bridge_models: list[dict[str, Any]], *, refresh: bool = False,
                      region: str | None = None) -> list[dict[str, Any]]:
    """Bridge ids (authoritative for what works) joined with catalog metadata."""
    meta = load(refresh=refresh, region=region)
    rows: list[dict[str, Any]] = []
    for model in bridge_models:
        mid = str(model.get("id") or "")
        if not mid:
            continue
        entry = dict(meta.get(mid) or {})
        entry.setdefault("name", model.get("display_name") or mid)
        entry["id"] = mid
        rows.append(entry)
    # Annotate with first-seen so "新模型" is a recorded fact (roster_seen.py).
    try:
        import roster_seen

        roster_seen.mark(rows, region=region)
    except Exception:  # noqa: BLE001 - a badge must never break the roster
        pass
    return rows


def capabilities() -> dict[str, dict[str, Any]]:
    """``model_capabilities`` mapping for a Hermes ``ProviderProfile``."""
    caps: dict[str, dict[str, Any]] = {}
    for mid, meta in load().items():
        entry: dict[str, Any] = {}
        if meta.get("maxInputTokens"):
            entry["context_window"] = int(meta["maxInputTokens"])
        if meta.get("maxOutputTokens"):
            entry["max_tokens"] = int(meta["maxOutputTokens"])
        if "supportsImages" in meta:
            # 平台标记只是"平台允许图片输入"，不是模型能力：用原生模态表定默认值，
            # 查不到的 id 保留平台判断但标记未核验（见 native_modality.py）。
            platform_flag = bool(meta["supportsImages"]) and not meta.get("disabledMultimodal")
            try:
                import native_modality

                # `mid`, not `meta["id"]`: `_normalise` keys the mapping by id and
                # does not repeat it inside the value, so reading it back from the
                # entry raised KeyError and silently fell through to the platform
                # flag — which is why vision reported False for a vision model.
                entry["supports_vision"] = native_modality.image_default_for(mid, platform_flag)
                entry["vision_verified"] = native_modality.is_verified(mid)
                entry["native_modality"] = native_modality.native_modality_of(mid)
            except Exception:  # noqa: BLE001 - 表缺失时退回平台判断
                entry["supports_vision"] = platform_flag
        if "supportsReasoning" in meta:
            entry["supports_reasoning"] = bool(meta["supportsReasoning"])
        if entry:
            caps[mid] = entry
    return caps


def chat_models() -> tuple[str, ...]:
    """Ids usable for chat (image-generation endpoints excluded)."""
    return tuple(
        mid for mid, meta in load().items()
        if mid not in {"default", "auto"} and "image" not in str(meta.get("tags", "")).lower()
        and mid != "hunyuan-image-v3.0"
    )


def multiplier(model_id: str) -> str:
    """Credit multiplier string as WorkBuddy shows it (``x0.69 credits``).

    The two sources spell this differently: the seed stores ``"x1.62 credits"``,
    the live roster stores the bare ``"x1.62"``. Normalising here keeps the panel
    from showing one format for models that came from the roster and another for
    models that came from the seed — and an empty credits field stays empty rather
    than becoming a dangling ``" credits"``.
    """
    meta = load().get(model_id) or {}
    raw = str(meta.get("credits") or "").strip()
    if not raw:
        return ""
    return raw if raw.endswith("credits") else f"{raw} credits"


def resolve(rows: list[dict[str, Any]], overrides_data: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Rows with an effective ``vision`` flag and a ``vision_manual`` marker.

    Shared by the tool and the CLI so both report the same answer after a
    per-model toggle.
    """
    data = overrides_data or {}
    resolved: list[dict[str, Any]] = []
    for row in rows:
        entry = dict(row)
        platform_flag = bool(entry.get("supportsImages")) and not entry.get("disabledMultimodal")
        try:
            import native_modality

            # 平台标记不是能力（native_modality.py）：文档说 multimodal 才为真，
            # text 明确关，unknown 保留平台判断。
            vision = native_modality.image_default_for(str(entry.get("id") or ""), platform_flag)
        except Exception:  # noqa: BLE001 - 表缺失时退回平台判断
            vision = platform_flag
        manual = False
        override = (data.get(entry["id"]) or {}).get("supports_vision")
        if override is not None:
            vision = bool(override)
            manual = True
        entry["vision"] = vision
        entry["vision_manual"] = manual
        resolved.append(entry)
    return resolved
