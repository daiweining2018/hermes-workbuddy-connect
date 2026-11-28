"""WorkBuddy AI (global region) model provider (``kind: model-provider``).

Registers ``workbuddy-global`` — the international region — against the same
loopback service. Region separation is the point: a CN credential cannot spend a
global balance and vice versa, so a session has to pick a side explicitly. The
bridge is loopback-only and accepts any bearer, so no credential is ever asked
for — ``resolve_api_key_secret`` returns a placeholder.

Capabilities (context window, max output, vision, reasoning) come from the
sibling ``catalog.json``, generated from the bridge's own ``models_config.json``;
the plugin's installer refreshes that file, so a bridge upgrade updates the
numbers without touching this code.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from providers import register_provider
from providers.base import ProviderProfile

logger = logging.getLogger(__name__)

# The shim owns the request path (see shim.py). Pointing at the bridge
# instead would work but would silently drop every rewrite: channel-gate
# scrubbing, the `off` tier clamp, queue wording, title routing.
DEFAULT_BASE_URL = "http://127.0.0.1:8791/v1"
PLACEHOLDER_KEY = "workbuddy-loopback"

# Conservative fallbacks when the catalog has no row for an id: overstating a
# context window makes Hermes skip compression and get rejected upstream.
DEFAULT_CONTEXT_WINDOW = 200_000
DEFAULT_MAX_TOKENS = 64_000

_CATALOG = Path(__file__).resolve().parent / "catalog-global.json"


def _load_catalog() -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(_CATALOG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}


def _capabilities(catalog: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    caps: dict[str, dict[str, Any]] = {}
    for mid, meta in catalog.items():
        entry: dict[str, Any] = {
            "context_window": int(meta.get("maxInputTokens") or DEFAULT_CONTEXT_WINDOW),
            "max_tokens": int(meta.get("maxOutputTokens") or DEFAULT_MAX_TOKENS),
            "supports_vision": bool(meta.get("supportsImages", True)) and not meta.get("disabledMultimodal"),
            "supports_reasoning": bool(meta.get("supportsReasoning", False)),
        }
        caps[mid] = entry
    return caps


def _fallback_models(catalog: dict[str, dict[str, Any]]) -> tuple[str, ...]:
    ids = [
        mid for mid in catalog
        if mid not in {"default", "auto"} and mid != "hunyuan-image-v3.0"
    ]
    preferred = ["deepseek-v4-pro", "deepseek-v4-flash", "glm-5.2", "kimi-k3-1", "hy3"]
    ordered = [m for m in preferred if m in ids] + sorted(m for m in ids if m not in preferred)
    return tuple(ordered) or ("deepseek-v4-flash",)


class WorkBuddyProfile(ProviderProfile):
    """WorkBuddy — loopback bridge, no credential required."""

    def resolve_api_key_secret(self) -> tuple[str, str] | None:
        """The shim's own token, read at call time so a rotation needs no restart."""
        token = _shim_token()
        return (token or PLACEHOLDER_KEY), "workbuddy-shim"

    def missing_credentials_hint(self) -> str | None:
        return (
            "WorkBuddy 模型通过本机回环桥接提供，不需要 API Key —— "
            "请确认桥接在运行：`hermes workbuddy start`。"
        )


def _shim_token() -> str:
    """The shim's token, from the state dir the rest of the plugin actually uses.

    Hardcoded ``~/.workbuddy2api`` here meant a non-default state dir (the tests'
    sandbox, or a relocated install) authenticated against a token file nobody was
    writing. A model-provider plugin cannot import ``local_store``, so the env
    override is read directly — the same one every other store honours.
    """
    root = os.environ.get("WORKBUDDY_STATE_DIR")
    base = Path(root) if root else Path.home() / ".workbuddy2api"
    try:
        return (base / "shim-token").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


_catalog = _load_catalog()
_OVERRIDES = Path(__file__).resolve().parent / "overrides.json"


def _load_overrides() -> dict[str, dict[str, Any]]:
    """Per-model toggles written by the plugin (``overrides.json`` beside this file).

    Read as plain JSON rather than imported: a model-provider plugin is imported
    with only its own directory importable, so a sibling *module* import would
    fail here and take provider registration down with it.
    """
    try:
        raw = json.loads(_OVERRIDES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    allowed = {"supports_vision", "supports_reasoning", "context_window", "max_tokens",
               "enabled", "default_reasoning"}
    return {
        str(model): {k: v for k, v in opts.items() if k in allowed}
        for model, opts in raw.items() if isinstance(opts, dict)
    }


def _apply_overrides(caps: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Fold the per-model toggles into the upstream capabilities.

    `enabled: false` drops the model from the catalog entirely — that is the
    difference between "unchecked in the card" and "hidden by a bug": the picker
    must not offer what the card says is off.
    """
    data = _load_overrides()
    if not data:
        return caps
    merged = {model: dict(values) for model, values in caps.items()}
    for model, options in data.items():
        if model not in merged:
            continue
        if options.get("enabled") is False:
            merged.pop(model, None)
            continue
        merged[model].update({k: v for k, v in options.items() if k not in {"enabled", "default_reasoning"}})
    return merged


register_provider(
    WorkBuddyProfile(
        name="workbuddy-global",
        aliases=("wb-global", "workbuddy-ai", "wb-ai"),
        display_name="WorkBuddy AI",
        description="WorkBuddy 国际版模型 — 本机回环桥接（与国内版余额彼此独立）",
        signup_url="https://www.workbuddy.ai/",
        env_vars=("WORKBUDDY_API_KEY", "WORKBUDDY_BASE_URL"),
        base_url=os.environ.get("WORKBUDDY_BASE_URL") or DEFAULT_BASE_URL,
        auth_type="api_key",
        default_aux_model="deepseek-v4-flash",
        fallback_models=_fallback_models(_catalog),
        model_capabilities=_apply_overrides(_capabilities(_catalog)),
        supports_vision=True,
        ambient_credentials=False,
    )
)
