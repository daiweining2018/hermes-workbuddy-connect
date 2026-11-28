"""The model manager lists the LIVE roster and nothing else.

`catalog-live.json` is an index: it names and prices every id the upstream catalog has
ever published (52 on this machine). Reading it as a LIST is what made the settings
screen offer `quick-answer`, `glm-5.0-turbo`, `kimi-k2-thinking`, the `hy4-preview-*`
trio, `deepseek-v3-*` and the `codewise-*` completions — models the cli roster does not
route, so picking one could not work.

The rule these tests pin: the roster decides WHICH rows exist; the saved settings and
the catalog only fill in values for ids the roster already named.
"""
from __future__ import annotations

import asyncio

import pytest

from dashboard import plugin_api
import model_settings


ROSTER_IDS = [
    "hy4std", "hy4flash-free", "hy4flash", "deepseek-v4.1-flash", "glm-5.4",
    "glm-5.3", "glm-5.3-flash", "glm-5.2", "space-bunny", "minimax-m3.1-flash",
    "kimi-k3.1-pro", "kimi-k3-1", "kimi-k2.8-preview", "deepseek-v4-pro",
    "step-5-preview", "mimo-v2.6-pro",
]

# Ids that exist in the saved catalog but that the cli roster never routes.
OFF_ROSTER = [
    "quick-answer", "glm-5.0-turbo", "kimi-k2-thinking", "hy4-preview-ctrl",
    "hy4-preview-exp", "hy4-preview-x", "deepseek-v3-1", "deepseek-v3-2-volc",
    "codewise-completions", "wb-lite", "kimi-k2.5", "minimax-m2.5",
]


def _rows(ids):
    return [{"id": mid, "name": mid, "maxInputTokens": 1000, "maxOutputTokens": 100} for mid in ids]


def test_summary_only_ever_returns_roster_ids(monkeypatch):
    """`summary()` cannot invent a row: `apply()` iterates its argument.

    Kept as a guard on the CONTRACT rather than on a filter, because there is no filter
    to fail: a settings map full of retired ids used to grow `status.web.models`, not
    this document. If someone later rewrites `summary()` to merge the catalog in, this
    is the test that notices.
    """
    monkeypatch.setattr(model_settings, "load", lambda region="cn": {
        mid: {"enabled": True} for mid in OFF_ROSTER
    })
    doc = model_settings.summary(_rows(ROSTER_IDS), region="cn")
    assert list(doc["models"]) == ROSTER_IDS


def test_summary_keeps_a_saved_setting_for_a_roster_model(monkeypatch):
    """Dropping off-roster rows must not also drop the user's values for live ones."""
    monkeypatch.setattr(model_settings, "load", lambda region="cn": {
        "glm-5.3": {"vision": True},
        "quick-answer": {"vision": True},
    })
    doc = model_settings.summary(_rows(ROSTER_IDS), region="cn")
    assert "quick-answer" not in doc["models"]
    assert doc["models"]["glm-5.3"]["vision"] is True


def test_status_web_models_is_the_roster(monkeypatch):
    """The card's own model block follows the same allow-list.

    `web.models` is what the settings tab draws and what the "N models" counter reads.
    It was built from `model_settings.load()`, so it carried the whole saved catalog.
    """
    monkeypatch.setattr(plugin_api.upstream, "roster",
                        lambda **kw: {"ok": True, "models": _rows(ROSTER_IDS)})
    monkeypatch.setattr(plugin_api.model_settings, "load",
                        lambda region="cn": {mid: {"enabled": True} for mid in OFF_ROSTER})
    doc = asyncio.run(plugin_api.status(detail="fast", region="cn"))
    rows = (doc.get("web") or {}).get("models") or []
    assert [row.get("id") for row in rows] == ROSTER_IDS


def test_status_enabled_ids_never_exceed_the_roster(monkeypatch):
    """`enabledModelIds` is the panel's denominator; it must not count retired models."""
    monkeypatch.setattr(plugin_api.upstream, "roster",
                        lambda **kw: {"ok": True, "models": _rows(ROSTER_IDS)})
    monkeypatch.setattr(plugin_api.model_settings, "load", lambda region="cn": {})
    doc = asyncio.run(plugin_api.status(detail="fast", region="cn"))
    enabled = doc.get("enabledModelIds") or []
    assert enabled == ROSTER_IDS
    assert not (set(enabled) & set(OFF_ROSTER))


def test_a_dead_roster_falls_back_to_configured_models(monkeypatch):
    """With no roster, show what the user configured — not the entire catalog.

    Returning everything here would reintroduce the original bug on exactly the path
    that is hardest to notice (a temporarily unreachable upstream).
    """
    monkeypatch.setattr(plugin_api.upstream, "roster",
                        lambda **kw: {"ok": False, "error": "no credentials"})
    monkeypatch.setattr(plugin_api.model_settings, "load", lambda region="cn": {
        "glm-5.3": {"enabled": True},
        "quick-answer": {"enabled": True},
    })
    # `_catalog` is only an index; it must still contain the configured ids for the
    # fallback to have anything to show.
    monkeypatch.setattr(plugin_api.catalog, "load", lambda **kw: {
        "glm-5.3": {"name": "GLM-5.3"}, "quick-answer": {"name": "quick-answer"},
    })
    doc = asyncio.run(plugin_api.status(detail="fast", region="cn"))
    rows = (doc.get("web") or {}).get("models") or []
    ids = [row.get("id") for row in rows]
    # Both are configured, so both appear: with no roster there is no allow-list to
    # apply, and hiding a live user's configured model is worse than showing one extra.
    assert ids == ["glm-5.3", "quick-answer"], ids
