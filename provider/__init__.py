"""WorkBuddy model provider (``kind: model-provider``).

Registers the ``workbuddy`` inference provider against the local service. The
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
import sys
import time
import urllib.request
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

#: The shim's port. Fixed because Hermes resolves a provider's base_url once, at
#: import time — a kernel-picked port (what DSH does) would need a gateway restart
#: to take effect. Overridable for tests.
SHIM_PORT = int(os.environ.get("WORKBUDDY_SHIM_PORT", "8791"))
SHIM_CHECK_TTL = 10.0
_shim_checked_at = 0.0

# Conservative fallbacks when the catalog has no row for an id: overstating a
# context window makes Hermes skip compression and get rejected upstream.
DEFAULT_CONTEXT_WINDOW = 200_000
DEFAULT_MAX_TOKENS = 64_000

_CATALOG = Path(__file__).resolve().parent / "catalog.json"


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
            "supports_vision": _vision_default(str(meta.get("id") or ""), meta),
            "supports_reasoning": bool(meta.get("supportsReasoning", False)),
        }
        caps[mid] = entry
    return caps


def _vision_default(model_id: str, meta: dict[str, Any]) -> bool:
    """图片能力默认值：原生模态表说话，平台标记只作否决与兜底。

    Provider 半边只能导入自己的目录，所以这张表是**内联**的极简版（完整表与
    证据在插件目录的 `native_modality.py`）。两边必须一致：改一处就改另一处。
    """
    platform = bool(meta.get("supportsImages", True)) and not meta.get("disabledMultimodal")
    if not platform:
        return False
    multimodal = {
        "deepseek-v4.1-flash", "glm-5.3-flash", "glm-5v-turbo", "kimi-k2.6", "kimi-k2.7",
        "kimi-k3-1", "minimax-m3", "hy4free", "hy4std", "minimax-m3.1-flash", "space-bunny",
    }
    if model_id in multimodal:
        return True
    text_only = {"deepseek-v4-pro", "glm-5.1", "glm-5.2", "glm-5.3", "hy3"}
    if model_id in text_only:
        return False
    # unknown：不预勾选（与上游 imageDefaultFor 一致）。用户要的话手动勾，
    # 那会写进 overrides.json 并带上 manual 标记。
    return False


def _fallback_models(catalog: dict[str, dict[str, Any]]) -> tuple[str, ...]:
    """The models the picker may offer: only those ticked on the card.

    The card's model screen is a menu, not a manifest — an unticked box means
    "do not offer this". Until now this returned the whole catalog, so every
    model the bridge knew about showed up in the picker whether the user had
    ticked it or not.

    Driven by ``overrides.json`` rather than by ``catalog``: the seed catalog is
    a snapshot that lags upstream (it can be missing models the card happily
    lists), so intersecting with it drops models the user ticked. The override
    rows are written from the live roster by ``provider_install.sync_model_settings``
    and are therefore the authoritative "ticked" set.

    Safety valve: if nothing is ticked, fall back to the catalog. An empty model
    list would hide the whole provider from the picker, which is a worse failure
    than showing models the user has not ticked yet.
    """
    overrides = _load_overrides()
    ticked = sorted(
        mid for mid, row in overrides.items()
        if isinstance(row, dict) and row.get("enabled") is True
        and mid not in {"default", "auto"}
    )
    # A single `enabled` row anywhere means the user has taken over this list, so
    # an empty `ticked` is a real "nothing ticked" answer and must be honoured.
    # Only a settings file with no `enabled` rows at all (fresh install, or an
    # install that predates this feature) falls back to the whole catalog.
    managed = any(
        isinstance(row, dict) and isinstance(row.get("enabled"), bool)
        for row in overrides.values()
    )
    if managed:
        preferred = ["deepseek-v4-pro", "deepseek-v4-flash", "glm-5.2", "kimi-k3-1", "hy3"]
        return tuple([m for m in preferred if m in ticked] + [m for m in ticked if m not in preferred])

    ids = [
        mid for mid in catalog
        if mid not in {"default", "auto"} and mid != "hunyuan-image-v3.0"
    ]
    preferred = ["deepseek-v4-pro", "deepseek-v4-flash", "glm-5.2", "kimi-k3-1", "hy3"]
    ordered = [m for m in preferred if m in ids] + sorted(m for m in ids if m not in preferred)
    return tuple(ordered) or ("deepseek-v4-flash",)


def _shim_healthy(timeout: float = 0.6) -> bool:
    """Ask the shim the same way the client will, not just whether the port is bound."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{SHIM_PORT}/health", timeout=timeout) as response:
            return response.status == 200
    except Exception:  # noqa: BLE001 - any failure means "not serving"
        return False


def _plugin_candidates() -> list[Path]:
    here = Path(__file__).resolve()
    candidates = [
        Path(os.environ["WORKBUDDY_PLUGIN_DIR"]) if os.environ.get("WORKBUDDY_PLUGIN_DIR") else None,
        # installed layout: $HERMES_HOME/plugins/model-providers/workbuddy/ → plugins/
        here.parents[2] / "hermes-workbuddy-connect" if len(here.parents) > 2 else None,
        Path.home() / "projects" / "hermes-workbuddy-connect",
    ]
    return [path for path in candidates if path and (path / "shim.py").is_file()]


def ensure_shim() -> None:
    """Make sure 8791 answers before a request needs it — DSH's model, ported.

    DSH has no keeper because its server is a child of the host: if the host runs,
    the server exists. In Hermes the provider plugin *is* host code (it runs inside
    the gateway), so the equivalent is to start the shim from here on demand. That
    is what makes "open Hermes and it just works" true without any external
    supervisor: a dead port is repaired by the next call, not by a human.

    Failures are swallowed on purpose — a provider that cannot start a convenience
    server must still return its token and let the real error surface.
    """
    global _shim_checked_at
    now = time.monotonic()
    if now - _shim_checked_at < SHIM_CHECK_TTL:
        return
    _shim_checked_at = now
    if _shim_healthy():
        return
    for base in _plugin_candidates():
        try:
            if str(base) not in sys.path:
                sys.path.insert(0, str(base))
            import shim  # noqa: PLC0415 - lazy: a broken plugin must not break registration

            result = shim.start(SHIM_PORT)
            bound = (result or {}).get("port") or getattr(shim, "_state", {}).get("port")
            if bound == SHIM_PORT:
                logger.info("workbuddy: started the shim on %s from the provider", SHIM_PORT)
                return
            logger.warning("workbuddy: shim refused to bind %s (got %s)", SHIM_PORT, bound)
        except Exception as exc:  # noqa: BLE001 - never break a request over this
            logger.warning("workbuddy: could not start the shim from %s: %s", base, exc)


class WorkBuddyProfile(ProviderProfile):
    """WorkBuddy — loopback bridge, no credential required."""

    def resolve_api_key_secret(self) -> tuple[str, str] | None:
        """The shim's own token, read at call time so a rotation needs no restart.

        Also the one hook Hermes calls per request, which makes it the place to
        guarantee the shim is up.
        """
        ensure_shim()
        token = _shim_token()
        return (token or PLACEHOLDER_KEY), "workbuddy-shim"

    def missing_credentials_hint(self) -> str | None:
        return (
            "WorkBuddy 模型通过本机回环桥接提供，不需要 API Key —— "
            "请确认桥接在运行：`hermes workbuddy start`。"
        )


def _shim_token() -> str:
    """The shim's token, from the state dir the rest of the plugin actually uses.

    This used to be a hardcoded ``~/.workbuddy2api/shim-token``. A model-provider
    plugin is imported with only its own directory importable, so it cannot import
    ``local_store`` to ask — but the env override is the same one every other store
    honours, and ignoring it meant a non-default state dir produced a provider that
    authenticated against a token file nobody was writing.
    """
    root = os.environ.get("WORKBUDDY_STATE_DIR")
    base = Path(root) if root else Path.home() / ".workbuddy2api"
    try:
        return (base / "shim-token").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def export_shim_token_env() -> str:
    """Publish the shim token under ``WORKBUDDY_SHIM_TOKEN`` for config.yaml.

    Hermes' auxiliary client resolves a *named custom* provider's key from
    api_key → key_env → key_cmd, and with none declared it falls back to the
    literal ``no-key-required`` and logs a 401 warning on every aux call. The
    ``providers:`` entries we ship declare ``key_env: WORKBUDDY_SHIM_TOKEN``
    and this exports it, so the token stays in the file the shim already owns
    instead of being copied into config.yaml or printed anywhere.
    """
    # Always refresh from the token file. An inherited value can be stale (the app
    # process outlives token rotations), and a stale key produces 401 mismatches on
    # every auxiliary call — measured, not hypothetical.
    token = _shim_token()
    if not token:
        return "no-token-file"
    os.environ["WORKBUDDY_SHIM_TOKEN"] = token
    return "exported"


try:
    export_shim_token_env()
except Exception:  # pragma: no cover - never block provider registration
    logger.debug("could not export WORKBUDDY_SHIM_TOKEN", exc_info=True)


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
        name="workbuddy",
        aliases=("wb", "workbuddy-cn", "workbuddy-ai"),
        display_name="WorkBuddy",
        description="WorkBuddy 桌面版模型（国内版/国际版）— 本机回环桥接",
        signup_url="https://www.workbuddy.cn/",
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
