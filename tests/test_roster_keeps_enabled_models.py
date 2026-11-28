"""名册退化时，用户已经启用的模型必须留下来。

## 为什么要有这条

`/v3/config` 会退化。不带客户端 User-Agent 发同一个 GET，实测回的是：

    {"code":0,"msg":"OK","data":{"agent":{"agents":null},"models":null,...}}

`models` 和 `agents` 同时为 null。如果名册刷新正好落在这个窗口里，而 `roster()`
只按当下这一份配置构造列表，那么用户勾选启用的模型会**全部**从选择器里消失——没有
报错、没有提示，看起来像模型下架了。这是最坏的一类失败：它把上游的临时故障伪装成
用户自己的配置丢失。

上游桌面端自己的做法是 keepIds：已启用的 id 即使这次名册里没有，也追加保留
（`selectCliModels`，host-heartbeat-BzYVKa0r.js:6834 附近）。这里钉的就是同一条。

保底行必须**带详情**（窗口、倍率、名字），不能只回一个裸 id——只回 id 的选择器
能选但选不了，比不显示更糟。详情来自上一次好刷新写下的快照（`catalog.cache_path`）。

## 反向要求

保底不是"什么都捞回来"。`auto` 是路由器不是模型，旧配置里可能留着对它的勾选，
从保底路径复活它等于绕过 `ROUTER_MODEL_IDS` 那条规定——所以这条也要钉住。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

import upstream  # noqa: E402


def _roster_with(document: dict) -> dict:
    """Run `roster()` against a hand-built config document."""
    original = upstream.config_document
    upstream.config_document = lambda refresh=False, region=None: {
        "ok": True, "data": document, "host": "test"}
    try:
        return upstream.roster()
    finally:
        upstream.config_document = original


def test_a_degraded_roster_does_not_take_away_enabled_models(monkeypatch):
    """Two surviving roster rows must not shrink a 16-model picker to two."""
    enabled = {
        "hy4std": {"enabled": True},
        "glm-5.3": {"enabled": True},
        "glm-5.4": {"enabled": True},
        "kimi-k3-1": {"enabled": True},
    }
    snapshot = {
        "glm-5.4": {"id": "glm-5.4", "name": "GLM-5.4", "credits": "x0.69",
                    "maxInputTokens": 1000000, "maxOutputTokens": 32768},
        "kimi-k3-1": {"id": "kimi-k3-1", "name": "Kimi-K3", "credits": "x1.62",
                      "maxInputTokens": 1000000, "maxOutputTokens": 32000},
    }

    import catalog
    import model_settings

    monkeypatch.setattr(model_settings, "load", lambda region="cn": enabled)
    monkeypatch.setattr(catalog, "load", lambda **kw: snapshot)

    document = {
        "agents": [{"name": "cli", "models": ["hy4std", "glm-5.3"]}],
        "models": [
            {"id": "hy4std", "name": "Hy4", "credits": "x0.29",
             "maxInputTokens": 960000, "maxOutputTokens": 64000},
            {"id": "glm-5.3", "name": "GLM-5.3", "credits": "x0.69",
             "maxInputTokens": 1000000, "maxOutputTokens": 64000},
        ],
    }
    result = _roster_with(document)

    ids = [m["id"] for m in result["models"]]
    assert ids == ["hy4std", "glm-5.3", "glm-5.4", "kimi-k3-1"], ids
    kept = [m["id"] for m in result["models"] if m["kept"]]
    assert kept == ["glm-5.4", "kimi-k3-1"], kept


def test_a_kept_row_carries_its_details_not_just_an_id(monkeypatch):
    """A kept row must be selectable: window and price come from the snapshot."""
    import catalog
    import model_settings

    monkeypatch.setattr(model_settings, "load",
                        lambda region="cn": {"glm-5.4": {"enabled": True}})
    monkeypatch.setattr(catalog, "load", lambda **kw: {
        "glm-5.4": {"id": "glm-5.4", "name": "GLM-5.4", "credits": "x0.69",
                    "maxInputTokens": 1000000, "maxOutputTokens": 32768},
    })

    result = _roster_with({
        "agents": [{"name": "cli", "models": ["hy4std"]}],
        "models": [{"id": "hy4std", "name": "Hy4", "credits": "x0.29",
                    "maxInputTokens": 960000, "maxOutputTokens": 64000}],
    })

    row = next(m for m in result["models"] if m["id"] == "glm-5.4")
    assert row["name"] == "GLM-5.4"
    assert row["credits"] == "x0.69"
    assert row["context"] == 1000000
    assert row["max_output"] == 32768
    assert row["kept"] is True


def test_only_enabled_models_are_kept(monkeypatch):
    """A model the user turned OFF stays off, even if the snapshot knows it."""
    import catalog
    import model_settings

    monkeypatch.setattr(model_settings, "load", lambda region="cn": {
        "glm-5.4": {"enabled": True},
        "glm-5.2": {"enabled": False},
    })
    monkeypatch.setattr(catalog, "load", lambda **kw: {
        "glm-5.4": {"name": "GLM-5.4", "credits": "x0.69",
                    "maxInputTokens": 1000000, "maxOutputTokens": 32768},
        "glm-5.2": {"name": "GLM-5.2", "credits": "x0.79",
                    "maxInputTokens": 1000000, "maxOutputTokens": 64000},
    })

    result = _roster_with({
        "agents": [{"name": "cli", "models": ["hy4std"]}],
        "models": [{"id": "hy4std", "name": "Hy4",
                    "maxInputTokens": 960000, "maxOutputTokens": 64000}],
    })

    ids = [m["id"] for m in result["models"]]
    assert "glm-5.4" in ids
    assert "glm-5.2" not in ids


def test_the_keep_path_cannot_resurrect_a_router_slot(monkeypatch):
    """An old tick on `auto` must not re-enter through the back door."""
    import catalog
    import model_settings

    monkeypatch.setattr(model_settings, "load",
                        lambda region="cn": {"auto": {"enabled": True}})
    monkeypatch.setattr(catalog, "load", lambda **kw: {
        "auto": {"name": "Auto", "credits": "", "maxInputTokens": 256000,
                 "maxOutputTokens": 32000},
    })

    result = _roster_with({
        "agents": [{"name": "cli", "models": ["hy4std"]}],
        "models": [{"id": "hy4std", "name": "Hy4",
                    "maxInputTokens": 960000, "maxOutputTokens": 64000}],
    })

    assert [m["id"] for m in result["models"]] == ["hy4std"]


def test_a_broken_snapshot_never_breaks_the_roster(monkeypatch):
    """The safety net is a supplement — it may fail, the roster may not."""
    import catalog
    import model_settings

    monkeypatch.setattr(model_settings, "load",
                        lambda region="cn": {"glm-5.4": {"enabled": True}})

    def _explode(**kwargs):
        raise OSError("snapshot unreadable")

    monkeypatch.setattr(catalog, "load", _explode)

    result = _roster_with({
        "agents": [{"name": "cli", "models": ["hy4std"]}],
        "models": [{"id": "hy4std", "name": "Hy4", "credits": "x0.29",
                    "maxInputTokens": 960000, "maxOutputTokens": 64000}],
    })

    assert result["ok"] is True
    assert [m["id"] for m in result["models"]] == ["hy4std"]


def test_a_zero_window_row_is_dropped(monkeypatch):
    """`maxInputTokens`/`maxOutputTokens` of 0 means "no window declared"."""
    import catalog
    import model_settings

    # Isolate this rule from the keep-enabled supplement: an empty tick table and
    # an empty snapshot mean nothing gets appended, so the roster below is the
    # whole answer. Without this the test read the operator's real tick file and
    # saw 15 kept rows it never asked for.
    monkeypatch.setattr(model_settings, "load", lambda region="cn": {})
    monkeypatch.setattr(catalog, "load", lambda **kw: {})

    document = {
        "agents": [{"name": "cli", "models": ["glm-5.3", "half-built"]}],
        "models": [
            {"id": "glm-5.3", "name": "GLM-5.3", "credits": "x0.69",
             "maxInputTokens": 1000000, "maxOutputTokens": 64000},
            {"id": "half-built", "name": "Half", "credits": "x0.10",
             "maxInputTokens": 1000000, "maxOutputTokens": 0},
        ],
    }
    result = _roster_with(document)
    assert [m["id"] for m in result["models"]] == ["glm-5.3"]
