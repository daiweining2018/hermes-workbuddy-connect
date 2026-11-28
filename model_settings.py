"""Per-model settings: the backend behind the "model manager" screen.

``upstream.roster()`` says what each model *is*; this module records what the
user *wants* from it and folds the two together, so the dashboard, the CLI and
the provider all read one resolved answer::

    ~/.workbuddy2api/model-settings.json
    {"models": {"<modelId>": {"enabled": true,
                              "context_window": 200000,
                              "default_reasoning": "high",
                              "vision": false,
                              "allow_off": false}}}

Three rules are deliberately not configurable:

* ``allow_off`` is False for every model in ``shim.REFUSES_OFF_MODEL_IDS`` and
  cannot be turned on. Upstream answers ``off`` with 400 / 11133, and the host
  treats an explicit tier as the default for every request that omits one — so
  one wrong ``off`` makes that model's ``/compact`` fail forever.
* ``vision`` defaults to the ``VISION_VERIFIED`` table, never to the upstream
  ``supportsImages`` flag. That flag is a platform-side declaration; a model
  that advertises image input but cannot read an image still bills the user.
* An id with no verified evidence gets ``vision=False``. Absence of evidence is
  not evidence, and a wrong ``True`` costs money.

stdlib only, so the plugin, the CLI and the provider can import it anywhere.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# Stored keys. Anything else in the file (or in a ``save`` patch) is dropped:
# a hand-edited file must not be able to smuggle a key into the resolved view.
_KEYS = ("enabled", "context_window", "default_reasoning", "vision", "allow_off")

# Ids verified as NATIVE multimodal — image input actually works, not merely
# advertised.
#
# DERIVED, not a second copy. `native_modality.py` is the one reviewed table
# (16 entries, each with its evidence; `provider/__init__.py` says in as many
# words that the two sites must agree). This module used to carry its own
# 3-entry set, and the drift was not theoretical: on the CN roster it marked
# every one of the 16 offered models `vision=False` — including `hy4std`,
# `glm-5.3-flash`, `kimi-k3-1` and `space-bunny`, which the reviewed table
# records as native multimodal with measured evidence. A second, shorter copy of
# the same fact is how "verified" quietly became "nothing is verified".
#
# The import is lazy and failure-tolerant: `model_settings` is stdlib-only so
# the CLI and the provider can import it anywhere, and this table is a default,
# not a dependency. If `native_modality` cannot be imported the set is empty,
# which reproduces the old conservative answer (nothing pre-checked) rather
# than raising into a settings read.
def _vision_verified() -> frozenset[str]:
    try:
        import native_modality

        return frozenset(
            model_id
            for model_id, modality in native_modality.NATIVE_MODALITY_BY_MODEL_ID.items()
            if modality == "multimodal"
        )
    except Exception:  # noqa: BLE001 - a default table must never break a read
        return frozenset()


VISION_VERIFIED = _vision_verified()

# Field names a roster row may use for its own context ceiling, in priority order.
_CEILING_KEYS = ("maxInputTokens", "context", "max_allowed_size")

# Where a row may publish MORE THAN ONE reasoning tier. Upstream publishes a
# single string today (``reasoning.effort``), which is a legitimate one-tier
# answer; the list spellings are here so a richer roster needs no code change.
_TIER_LIST_KEYS = ("reasoning_options", "efforts", "levels")

#: The shim's own tier name for "no thinking"; kept local so this module has no
#: import-time dependency on the proxy stack.
_OFF_TIER = "off"



def path() -> Path:
    """Where the settings file lives (a function so tests can redirect it).

    ``WORKBUDDY_STATE_DIR`` wins, like every other module's state file: a relocated
    or sandboxed state dir must carry the per-model settings with it. Hard-coding
    ``$HOME`` here was the one hold-out, so a test run that redirected the state
    root still read and wrote the user's real model settings.
    """
    import os

    override = os.environ.get("WORKBUDDY_STATE_DIR")
    base = Path(override) if override else Path.home() / ".workbuddy2api"
    return base / "model-settings.json"


# ------------------------------------------------------------------- regions

#: The two upstream products this plugin fronts. They are SEPARATE catalogs —
#: different model ids, different prices for the same name — so a setting saved
#: against one must never apply to the other. `upstream.config_document` already
#: keys its cache by region for the same reason.
REGIONS = ("cn", "global")


def region_key(value: Any) -> str:
    """Normalise a region to a storage key; anything unrecognised means CN.

    CN is the default because that is what every existing file means: the
    pre-region format stored a flat ``models`` map, and this machine's accounts
    are all CN. An unknown string is treated as CN rather than raising — a
    settings read must not fail because a caller passed `""` or `None`.
    """
    text = str(value or "").strip().lower()
    return "global" if text == "global" else "cn"


def _split(raw: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """Read either storage shape into ``{region: {modelId: options}}``.

    Two shapes are accepted on purpose:

    * ``{"models": {...}}``      — the original flat file, everything is CN.
    * ``{"regions": {"cn": {...}, "global": {...}}}`` — the current shape.

    The flat file is not rewritten on read. A user who never touches the global
    tab keeps the file they already have, and an older build of this plugin can
    still read it.
    """
    regions = raw.get("regions")
    if isinstance(regions, dict):
        out: dict[str, dict[str, dict[str, Any]]] = {}
        for name, models in regions.items():
            if not isinstance(models, dict):
                continue
            cleaned: dict[str, dict[str, Any]] = {}
            for model_id, options in models.items():
                if not isinstance(options, dict):
                    continue
                kept = _clean(options)
                if kept:
                    cleaned[str(model_id)] = kept
            if cleaned:
                out[region_key(name)] = cleaned
        return out
    # Legacy flat shape: CN, and only CN — that is the only region that existed
    # when it was written, so promoting it to both would invent settings.
    models = raw.get("models")
    if not isinstance(models, dict):
        return {}
    legacy: dict[str, dict[str, Any]] = {}
    for model_id, options in models.items():
        if not isinstance(options, dict):
            continue
        kept = _clean(options)
        if kept:
            legacy[str(model_id)] = kept
    return {"cn": legacy} if legacy else {}


def _read_all() -> dict[str, dict[str, dict[str, Any]]]:
    """Every region's settings; a missing or malformed file reads as empty."""
    try:
        raw = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    return _split(raw)


def _write_all(all_regions: dict[str, dict[str, dict[str, Any]]]) -> None:
    """Persist every region, keeping the file self-describing.

    A file holding only CN is written in the legacy flat shape when it also
    holds nothing for global — that keeps a CN-only user's file readable by an
    older build of this plugin, which only understands ``models``.
    """
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    import state_files

    global_models = all_regions.get("global") or {}
    cn_models = all_regions.get("cn") or {}
    if global_models:
        payload: dict[str, Any] = {"regions": {"cn": cn_models, "global": global_models}}
    else:
        payload = {"models": cn_models}
    state_files.write_json(target, payload, indent=1, sort_keys=True)


# --------------------------------------------------------------------- storage


def _clean(options: dict[str, Any]) -> dict[str, Any]:
    """Keep the known keys whose values have the right type, drop the rest."""
    cleaned: dict[str, Any] = {}
    for key in _KEYS:
        if key not in options:
            continue
        value = options[key]
        if key in ("enabled", "vision", "allow_off"):
            if isinstance(value, bool):
                cleaned[key] = value
        elif key == "context_window":
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                cleaned[key] = value
        elif key == "default_reasoning":
            if isinstance(value, str) and value.strip():
                cleaned[key] = value.strip()
    return cleaned


def load(region: str = "cn") -> dict[str, dict[str, Any]]:
    """One region's settings keyed by model id; missing or malformed reads as empty."""
    return _read_all().get(region_key(region), {})


def _write(models: dict[str, dict[str, Any]], region: str = "cn") -> None:
    """Replace ONE region's map, leaving the other region's settings alone."""
    all_regions = _read_all()
    all_regions[region_key(region)] = models
    _write_all(all_regions)


def save(patch: dict[str, Any], region: str = "cn") -> dict[str, dict[str, Any]]:
    """Shallow-merge ``patch`` into ONE region's settings and persist it.

    ``patch`` is either the models map itself or a whole ``{"models": {...}}``
    document. Merging is per model and per key, so a caller can send just
    ``{"glm-5.2": {"vision": False}}``. ``None`` clears one key (the model then
    falls back to its default). Unknown keys and wrong types are dropped instead
    of stored.
    """
    incoming = patch.get("models") if isinstance(patch.get("models"), dict) else patch
    data = load(region)
    for model_id, options in (incoming or {}).items():
        if not isinstance(options, dict):
            continue
        key = str(model_id)
        entry = dict(data.get(key) or {})
        for name, value in options.items():
            if name not in _KEYS:
                continue
            if value is None:
                entry.pop(name, None)
                continue
            checked = _clean({name: value})
            if name in checked:
                entry[name] = checked[name]
        if entry:
            data[key] = entry
        else:
            data.pop(key, None)
    _write(data, region)
    return data


def reset(region: str = "") -> dict[str, dict[str, Any]]:
    """Forget per-model settings.

    With a region, only that region's map is cleared and the other survives —
    resetting the global tab must not wipe a CN setup. With no region the whole
    file is removed, which is what a full reset means.
    """
    if not str(region or "").strip():
        try:
            path().unlink()
        except OSError:
            pass
        return {}
    all_regions = _read_all()
    all_regions.pop(region_key(region), None)
    if all_regions:
        _write_all(all_regions)
    else:
        try:
            path().unlink()
        except OSError:
            pass
    return {}


# ------------------------------------------------------------------- resolving


def _refuses_off() -> frozenset[str]:
    """The models upstream rejects ``off`` for — imported, never copied.

    The import is lazy so this module stays importable without the proxy stack,
    and the table keeps exactly one definition (``shim``'s).
    """
    from shim import REFUSES_OFF_MODEL_IDS  # local import: avoids an import cycle

    return REFUSES_OFF_MODEL_IDS


def _ceiling(model: dict[str, Any]) -> int:
    """The model's own input ceiling, 0 when the roster does not declare one."""
    for key in _CEILING_KEYS:
        value = model.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return 0


def _vision(model_id: str, options: dict[str, Any]) -> bool:
    """Explicit user choice, else the verified table — never the upstream flag."""
    chosen = options.get("vision")
    if isinstance(chosen, bool):
        return chosen
    return model_id in VISION_VERIFIED


def _allow_off(model_id: str, options: dict[str, Any]) -> bool:
    """User's choice, except for the models upstream answers 400 / 11133 for."""
    if model_id in _refuses_off():
        return False
    return bool(options.get("allow_off", False))


def _context_window(model: dict[str, Any], options: dict[str, Any]) -> int:
    """Effective window: the user's value, clamped to the model's own ceiling."""
    ceiling = _ceiling(model)
    wanted = options.get("context_window")
    if isinstance(wanted, int) and not isinstance(wanted, bool) and wanted > 0:
        return min(wanted, ceiling) if ceiling else wanted
    return ceiling


def reasoning_options(model: dict[str, Any]) -> list[str]:
    """The tiers this model declares, or ``[]`` meaning "unknown".

    Upstream publishes one tier per model (``reasoning.effort`` — the tier the
    desktop app sends when the request names none), so a one-element list is a
    complete answer. An empty list is not "no thinking": callers must not invent
    tiers the roster never mentioned.
    """
    for key in _TIER_LIST_KEYS:
        value = model.get(key)
        if isinstance(value, (list, tuple)):
            tiers = [str(item).strip() for item in value if isinstance(item, str) and item.strip()]
            if tiers:
                return tiers
    for source in (model, model.get("reasoning")):
        if not isinstance(source, dict):
            continue
        for key in ("effort", "default_effort"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return [value.strip()]
    return []


def default_reasoning_for(model: dict[str, Any], region: str = "cn") -> str | None:
    """The tier that will actually be used, or None when nothing is known.

    Order: the user's setting, then the model's MIDDLE declared tier, then None.
    The middle — not the first — because declared tiers run weakest first and
    defaulting a thinking model down to its cheapest tier is a silent quality
    loss. With two tiers the middle rounds up to the stronger one, for the same
    reason.
    """
    model_id = str(model.get("id") or "")
    chosen = (load(region).get(model_id) or {}).get("default_reasoning")
    tiers = reasoning_options(model)
    if isinstance(chosen, str) and chosen.strip():
        picked = chosen.strip()
        # `off` is refused by nine models: sending it there breaks summarisation permanently.
        refused = picked == _OFF_TIER and model_id in _refuses_off()
        # A SAVED tier the model no longer declares is stale — the roster changed, or the value came
        # from a build with a different ladder. Sending it asks for a tier the model does not have,
        # and the upstream answers 400/11133, so every turn after the change would fail. Treat it as
        # unset and fall through to the middle tier.
        stale = bool(tiers) and picked not in tiers and picked != _OFF_TIER
        if not refused and not stale:
            return picked
    if not tiers:
        return None
    return tiers[len(tiers) // 2]


def _is_free(model: dict[str, Any]) -> bool:
    """Whether upstream charges nothing for this model.

    The roster publishes the multiplier as a bare ``x0.00`` (the seed spells it
    ``x0.00 credits``), so both spellings are accepted. An empty or missing
    ``credits`` is NOT free — it means "unknown", and defaulting an unknown
    price to "on" is how a user gets billed for a model they never chose.
    """
    raw = str(model.get("credits") or "").strip().lower()
    if not raw:
        return False
    for suffix in (" credits", "credit"):
        if raw.endswith(suffix):
            raw = raw[: -len(suffix)].strip()
    if raw in ("x0", "x0.0", "0", "0.0", "free"):
        return True
    try:
        return float(raw.lstrip("x")) == 0.0
    except ValueError:
        return False


def _enabled(model: dict[str, Any], options: dict[str, Any]) -> bool:
    """Whether this model is ticked on the model screen.

    Three rules, in order:

    * An explicit user choice always wins — that is the whole point of the box.
    * A model the user never touched starts UNTICKED. The list is a menu to pick
      from, not a set of switches already flipped; ticking everything by default
      made the picker offer models the user had never agreed to pay for.
    * Free models are the exception and start TICKED. A free model costs nothing
      to leave on, and leaving the screen with nothing ticked would make the
      provider list empty — a menu nobody can order from.
    """
    chosen = options.get("enabled")
    if isinstance(chosen, bool):
        return chosen
    return _is_free(model)


def apply(roster_models: list[dict[str, Any]], region: str = "cn") -> list[dict[str, Any]]:
    """Roster rows with ONE region's settings folded in. The input is untouched.

    Each returned row carries ``enabled`` / ``context_window`` /
    ``default_reasoning`` / ``vision`` / ``allow_off`` next to its own fields.
    """
    saved = load(region)
    resolved: list[dict[str, Any]] = []
    for model in roster_models:
        entry = dict(model)  # copy: callers keep their roster intact
        model_id = str(entry.get("id") or "")
        options = saved.get(model_id) or {}
        entry["enabled"] = _enabled(entry, options)
        entry["context_window"] = _context_window(entry, options)
        entry["default_reasoning"] = default_reasoning_for(entry, region)
        entry["vision"] = _vision(model_id, options)
        entry["allow_off"] = _allow_off(model_id, options)
        resolved.append(entry)
    return resolved


def _roster_models(roster_models: list[dict[str, Any]] | None, region: str = "cn") -> list[dict[str, Any]]:
    """Explicit rows when given; otherwise ask upstream for THIS region.

    `[]` is a real answer (this region has no roster), and it must stay distinct
    from `None` (the caller did not supply rows). Collapsing the two made a
    credential-less region fall back to upstream's cached document, so the global
    tab listed CN models — the exact cross-region leak this file now prevents.
    """
    if roster_models is not None:
        return list(roster_models)
    import upstream

    document = upstream.roster(region=region_key(region))
    if not document.get("ok"):
        return []
    models = list(document.get("models") or [])
    # Enrich through `catalog.merge_with_bridge`, which is where `roster_seen.mark`
    # writes `new` / `first_seen`. Calling upstream directly skipped that step, so the
    # model screen could not show "new" even though the fact was recorded.
    try:
        import catalog

        return catalog.merge_with_bridge(models, region=region_key(region))
    except Exception:  # noqa: BLE001 - the un-annotated list is still usable
        return models


def _worth_emitting(value: Any) -> bool:
    """Whether a resolved value should reach the provider.

    ``False`` must survive: turning vision off is the whole point of the toggle,
    and a naive truthiness test would silently drop it (``False == 0``).
    """
    if value is None:
        return False
    if isinstance(value, bool):
        return True
    if isinstance(value, int):
        return value > 0
    if isinstance(value, str):
        return bool(value)
    return True


def to_overrides(roster_models: list[dict[str, Any]] | None = None, region: str = "cn") -> dict[str, dict[str, Any]]:
    """``overrides.py``-shaped per-model caps, for ONE region's provider to consume.

    Keys are filtered through ``overrides._ALLOWED`` — that module is the one
    that persists and reads them, so it decides what is legal. A key it does not
    accept would be silently dropped on the next ``overrides.load``, so it is not
    emitted here either.
    """
    import overrides

    allowed = getattr(overrides, "_ALLOWED", frozenset())
    out: dict[str, dict[str, Any]] = {}
    for row in apply(_roster_models(roster_models, region), region):
        model_id = str(row.get("id") or "")
        if not model_id:
            continue
        candidates: dict[str, Any] = {
            "supports_vision": row["vision"],
            "supports_reasoning": bool(row.get("supports_reasoning")),
            "context_window": row["context_window"],
            "max_tokens": row.get("max_output") or 0,
            "enabled": row["enabled"],
            "default_reasoning": row["default_reasoning"],
        }
        entry = {
            key: value for key, value in candidates.items()
            if key in allowed and _worth_emitting(value)
        }
        if entry:
            out[model_id] = entry
    return out


def summary(roster_models: list[dict[str, Any]] | None = None, region: str = "cn") -> dict[str, Any]:
    """One document for the model-manager screen: rows plus the two fixed tables.

    `apply()` cannot ADD a row — it iterates its argument — so this function's output
    ids are always a subset of the roster it was handed. That is the property the screen
    depends on, and it is why the saved catalog (52 ids on this machine, including
    `quick-answer`, `glm-5.0-turbo`, `deepseek-v3-*`, `codewise-*`) can never reach the
    panel through here. The place that DID leak it was `status.web.models`, which built
    its rows from the per-model settings map; see `dashboard/plugin_api.py`.
    """
    rows = apply(_roster_models(roster_models, region), region)
    models: dict[str, dict[str, Any]] = {}
    for row in rows:
        model_id = str(row.get("id") or "")
        if not model_id:
            continue
        models[model_id] = {
            "name": row.get("name") or model_id,
            "vendor": row.get("vendor") or "",
            "credits": row.get("credits") or "",
            "enabled": row["enabled"],
            "context_window": row["context_window"],
            "max_input": _ceiling(row),
            # The catalog publishes this as `maxOutputTokens`; reading `max_output`
            # here meant the column was always 0 even though the roster declares it.
            "max_output": row.get("maxOutputTokens") or row.get("max_output") or 0,
            "vision": row["vision"],
            # What upstream CLAIMS, kept separate from `vision` (what we will actually
            # send). The screen shows a "图片" badge from this; the provider still keys
            # off the verified table, so a wrong claim cannot break a request.
            "supports_images": bool(row.get("supportsImages")),
            "vision_verified": model_id in VISION_VERIFIED,
            "allow_off": row["allow_off"],
            "default_reasoning": row["default_reasoning"],
            "reasoning_options": reasoning_options(row),
            "promotions": row.get("promotions") or [],
            "tier": row.get("tier"),
            # `roster_seen.mark` writes these onto every roster row, but nothing carried
            # them into this document, so "new" was a recorded fact no screen showed.
            "new": bool(row.get("new")),
            "first_seen": row.get("first_seen"),
        }
    return {
        "region": region_key(region),
        "models": models,
        "vision_verified": sorted(VISION_VERIFIED),
        "off_refused": sorted(_refuses_off()),
    }