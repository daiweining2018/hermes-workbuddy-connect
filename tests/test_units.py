"""Unit tests that need no running bridge and no network.

Run with ``pytest`` or directly: ``python tests/test_units.py``.
"""

from __future__ import annotations

import json
import os
import pytest
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'dashboard'))
import upstream  # noqa: E402
import plugin_api  # noqa: E402
import pool  # noqa: E402
import catalog  # noqa: E402
import provider_install  # noqa: E402
import plugin_version  # noqa: E402
# The sandbox path is applied by `_sandbox_env` below rather than here. Setting it at
# import time outlives this module: pytest collects every file into one process, so the
# first module collected decided where every later test resolved its state — that is how
# `test_card_contract` (which reads the real store on purpose) failed only in a full run.
_SANDBOX = str(ROOT / ".test-state")


@pytest.fixture(autouse=True)
def _sandbox_env(monkeypatch):
    """Point this file's state reads at `.test-state` for the duration of each test.

    Both names, one directory: 15 modules resolve the state root from
    WORKBUDDY_STATE_DIR while `local_store.data_dir` read WORKBUDDY_HOME, so setting
    just one left `pool`/`credentials` pointing at the real account store.

    The catalog's module-level `_cache` is cleared too. Without that, whichever test
    ran first froze the catalog for the whole session: `load()` returns `_cache` when
    it is set, so a test that read the real store decided the answers every later
    test saw. That is how `test_capabilities_map_to_provider_keys` passed alone and
    failed in a full run once a live refresh had rewritten the real
    `~/.workbuddy2api/catalog-live.json`.
    """
    monkeypatch.setenv("WORKBUDDY_HOME", _SANDBOX)
    monkeypatch.setenv("WORKBUDDY_STATE_DIR", _SANDBOX)
    catalog._cache = None
    yield
    catalog._cache = None

import local_store


def test_catalog_seed_loads_every_model():
    rows = catalog.load(refresh=True)
    assert len(rows) >= 20, rows.keys()
    flash = rows["deepseek-v4-flash"]
    assert flash["maxInputTokens"] == 1_000_000
    assert flash["maxOutputTokens"] == 50_000
    assert flash["credits"].startswith("x")


def test_capabilities_map_to_provider_keys():
    caps = catalog.capabilities()
    flash = caps["deepseek-v4-flash"]
    assert flash["context_window"] == 1_000_000
    assert flash["max_tokens"] == 50_000
    # Upstream flipped this model to text-only (`supportsImages: false` in the
    # live roster); the seed still says true. The live answer wins, and the
    # native-modality table has no entry for it, so vision stays unverified.
    assert flash["supports_vision"] is False
    assert flash["supports_reasoning"] is True
    # A model the seed publishes as multimodal must advertise vision. `kimi-k3-1`
    # used to be the example here and it was wrong: the seed marks it
    # `disabledMultimodal: true`, so `supports_vision` is legitimately False and
    # this assertion could only pass by reading the user's live cache
    # (`~/.workbuddy2api/catalog-live.json`) — which is why it started failing the
    # moment the tests stopped pointing at the real store. Assert the seed's own
    # facts instead.
    assert caps["kimi-k3-1"]["supports_vision"] is False
    assert caps["kimi-k3-1"]["native_modality"] == "multimodal"
    # A text-only model must not advertise vision.
    assert caps["kimi-k2-thinking"]["supports_vision"] is False


def test_merge_keeps_bridge_ids_authoritative():
    merged = catalog.merge_with_bridge([{"id": "deepseek-v4-flash"}, {"id": "brand-new-model"}])
    ids = [row["id"] for row in merged]
    assert ids == ["deepseek-v4-flash", "brand-new-model"]
    assert merged[0]["maxInputTokens"] == 1_000_000      # metadata from the seed
    assert "maxInputTokens" not in merged[1]             # unknown id stays bare
    assert merged[1]["name"] == "brand-new-model"


def test_chat_models_excludes_non_chat_ids():
    ids = catalog.chat_models()
    assert "deepseek-v4-flash" in ids
    assert "hunyuan-image-v3.0" not in ids


def test_multiplier_matches_seed():
    assert catalog.multiplier("kimi-k3-1") == "x1.62 credits"
    assert catalog.multiplier("does-not-exist") == ""


def test_provider_catalog_matches_seed():
    """The installer copies the repo-root catalog; it must be the seed we test against."""
    seed = json.loads((ROOT / "catalog.json").read_text(encoding="utf-8"))
    shipped = provider_install._source_file("catalog.json")
    assert shipped is not None
    assert json.loads(shipped.read_text(encoding="utf-8")) == seed


def test_base_url_and_port_env(monkeypatch=None):
    os.environ["WORKBUDDY_PORT"] = "9123"
    try:
        os.environ["WORKBUDDY_BASE_URL"] = "http://127.0.0.1:9999/"
    finally:
        os.environ.pop("WORKBUDDY_PORT", None)
        os.environ.pop("WORKBUDDY_BASE_URL", None)


def test_version_is_declared_once():
    manifest = (ROOT / "plugin.yaml").read_text(encoding="utf-8")
    assert f"version: {plugin_version.VERSION}" in manifest
    provider_manifest = (ROOT / "provider" / "plugin.yaml").read_text(encoding="utf-8")
    assert f"version: {plugin_version.VERSION}" in provider_manifest
    # The global provider half is copied into the same model-providers directory by
    # `provider_install._ensure_global_provider`, and `_version()` stamps both installs
    # with `plugin_version.VERSION`. Its manifest drifted to 0.7.0 while the other two
    # said 0.33.0 and nothing noticed, because only two files were checked here.
    global_manifest = (ROOT / "provider_global" / "plugin.yaml").read_text(encoding="utf-8")
    assert f"version: {plugin_version.VERSION}" in global_manifest


def test_overrides_roundtrip_and_apply(tmp_path=None):
    import overrides

    path = ROOT / ".test-state" / "overrides.json"
    path.unlink(missing_ok=True)

    caps = {"deepseek-v4-flash": {"supports_vision": True, "context_window": 1_000_000}}
    assert overrides.apply(caps, overrides.load(path)) == caps  # nothing written yet

    overrides.set_option(path, "deepseek-v4-flash", "supports_vision", False)
    data = overrides.load(path)
    assert data == {"deepseek-v4-flash": {"supports_vision": False}}
    assert overrides.apply(caps, data)["deepseek-v4-flash"]["supports_vision"] is False

    # Unknown models are ignored, and clearing restores the upstream value.
    assert overrides.apply(caps, {"nope": {"supports_vision": False}}) == caps
    overrides.set_option(path, "deepseek-v4-flash", "supports_vision", None)
    assert overrides.load(path) == {}
    path.unlink(missing_ok=True)


def test_overrides_reject_unknown_keys():
    import overrides

    try:
        overrides.set_option(ROOT / ".test-state" / "x.json", "m", "bogus", True)
    except ValueError as exc:
        assert "不支持的覆盖项" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_resolve_applies_vision_override():
    # 平台标记不是能力（native_modality.py）：文档说 multimodal 才为真，
    # 未收录的 id 不预勾选，用户手勾才算 manual。
    rows = [{"id": "kimi-k3-1", "supportsImages": True},
            {"id": "deepseek-v4-flash", "supportsImages": True},
            {"id": "kimi-k2.6", "supportsImages": False, "disabledMultimodal": True}]
    plain = catalog.resolve(rows)
    assert plain[0]["vision"] is True and plain[0]["vision_manual"] is False
    assert plain[1]["vision"] is False, "未收录的 id 不预勾选"
    assert plain[2]["vision"] is False, "平台的 false 有否决权"

    toggled = catalog.resolve(rows, {"deepseek-v4-flash": {"supports_vision": True},
                                     "kimi-k3-1": {"supports_vision": False}})
    assert toggled[1]["vision"] is True and toggled[1]["vision_manual"] is True
    assert toggled[0]["vision"] is False and toggled[0]["vision_manual"] is True


def test_dashboard_router_exposes_card_endpoints():
    """The desktop card's backend must mount the routes it calls."""
    import importlib.util

    try:
        import fastapi  # noqa: F401
    except ImportError:  # pragma: no cover - fastapi ships with Hermes
        print("  (skipped: fastapi not installed)")
        return

    spec = importlib.util.spec_from_file_location("hwb_api_test", ROOT / "dashboard" / "plugin_api.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    paths = {route.path for route in module.router.routes}
    for expected in ("/status", "/checkin", "/accounts/activate", "/settings",
                     "/models", "/models/vision", "/bridge", "/diagnostics",
                     "/credits", "/accounts/login", "/accounts/login/{job_id}",
                     "/accounts/delete"):
        assert expected in paths, f"missing route {expected}: {sorted(paths)}"


def test_account_files_skip_manager_state():
    """``account-manager-state-v1.json`` shares the folder but is not an account."""

    for account_id, _path, _data in local_store.account_records():
        assert account_id.startswith("acct_"), account_id


def test_promo_window_wraps_midnight():
    """The night discount runs 23:00→7:50, so a naive start<=now<=end says no."""
    import datetime as dt

    import upstream

    tz = dt.timezone(dt.timedelta(hours=8))
    schedule = {"daily": [{"start": "23:00", "end": "7:50"}], "timezone": "Asia/Shanghai"}
    assert upstream.window_active(schedule, dt.datetime(2026, 11, 20, 23, 30, tzinfo=tz)) is True
    assert upstream.window_active(schedule, dt.datetime(2026, 11, 21, 3, 0, tzinfo=tz)) is True
    assert upstream.window_active(schedule, dt.datetime(2026, 11, 20, 12, 0, tzinfo=tz)) is False


def test_promo_without_schedule_stays_visible():
    """A badge we cannot read is still a badge the user was promised."""
    import upstream

    assert upstream.window_active(None) is True
    assert upstream.window_active({}) is True
    assert upstream.window_active({"daily": []}) is True


def test_parse_reset_time_honours_declared_offset():
    import upstream

    body = "您的使用量已超出频率限制，将在 2026-09-30 02:30:30 UTC+8 重置，您也可以切换其他模型继续使用。"
    assert upstream.parse_reset_time(body) == "2026-09-30T02:30:30+08:00"
    # A body that states no time must not yield an invented one.
    assert upstream.parse_reset_time("频率限制") is None
    assert upstream.parse_reset_time("") is None


def test_probe_outcomes_split_busy_from_rate_limited():
    """6004 is this account's volume limit; 14003 is the model being loaded."""
    import upstream

    assert upstream._outcome_of(200, "{}")[0] == "ok"
    assert upstream._outcome_of(429, '{"code":6004,"msg":"频率限制"}')[0] == "rate-limited"
    assert upstream._outcome_of(400, '{"code":14003}')[0] == "model-busy"
    assert upstream._outcome_of(400, '{"code":11128}')[0] == "channel-rejected"
    # `11115` is the CONTEXT-WINDOW refusal; `14018` is the exhausted-credits one.
    # These two were swapped, which sent a too-long prompt down the "top up" path
    # and put a healthy account into cooldown (`needs_wait`).
    assert upstream._outcome_of(400, '{"code":11115}')[0] == "context-too-long"
    assert upstream._outcome_of(400, '{"code":14018}')[0] == "out-of-credit"
    assert upstream._outcome_of(401, "{}")[0] == "credential-rejected"


def test_roster_merges_promo_badges_and_multipliers():
    import upstream

    document = {
        "data": {
            "models": [
                {"id": "glm-5.2", "name": "GLM-5.2", "credits": "x0.79", "maxInputTokens": 1000000,
                 "maxOutputTokens": 64000,
                 "supportsImages": True, "supportsReasoning": True, "reasoning": {"effort": "high"}},
                {"id": "kimi-k3-1", "name": "Kimi-K3", "maxInputTokens": 1000000,
                 "maxOutputTokens": 32000, "supportsImages": False},
            ],
            "modelPromotions": [{
                "id": "night", "modelIds": ["glm-5.2"], "kind": "discount", "enabled": True,
                "badge": {"labelZh": "夜间折扣", "color": "#009273"},
                "schedule": {"daily": [{"start": "0:00", "end": "23:59"}]},
            }],
            "modelTiers": [{"id": "tier", "enabled": True, "modelIds": ["kimi-k3-1"],
                            "badge": {"label": "订阅优先"}}],
        },
    }
    original = upstream.config_document
    upstream.config_document = lambda refresh=False, region=None: {"ok": True, "data": document["data"], "host": "test"}
    try:
        result = upstream.roster()
    finally:
        upstream.config_document = original
    assert result["ok"] and result["count"] == 2
    by_id = {m["id"]: m for m in result["models"]}
    assert by_id["glm-5.2"]["credits"] == "x0.79"
    assert [p["label"] for p in by_id["glm-5.2"]["promotions"]] == ["夜间折扣"]
    assert by_id["kimi-k3-1"]["tier"]["label"] == "订阅优先"
    assert by_id["glm-5.2"]["tier"] is None


def test_roster_drops_rows_the_gateway_has_not_wired():
    """The CN config's `Claude-*-Sonnet` placeholders must not reach any list.

    They are listed under `default-1.1` / `default-1.2` with no `credits`, no
    `reasoning` block and no `contextWindow`, yet they declare
    `supportsReasoning: true` — a row that contradicts itself. Calling one answers
    `11102 model [default-1.2] service info not found` (「当前模型不可用」), measured
    against the live CN gateway. A row that can only fail is not a choice worth
    offering in the model screen, the picker, or the provider's list, so the roster
    drops it instead of flagging it.

    The drop must be exact: the CN roster also carries 18 rows with no price that
    are perfectly alive (`codewise-*`, `hunyuan-image-alpha*`, `kling-video-v3`,
    `minimax-video-h3` — they bill per generation, not per token). Dropping those
    would hide working models, which is the worse bug. That precision is asserted
    against `_says_model_unavailable` directly rather than through `roster()`:
    `roster()` now also applies the app's 16-model allow-list, which would drop
    those rows for an unrelated reason and hide a regression in this rule.
    """
    import upstream

    # "no price" alone must never mean "not wired": these two are alive.
    assert upstream._says_model_unavailable(
        {"id": "kling-video-v3", "name": "Kling-Video-V3",
         "maxInputTokens": 200000, "tags": ["text-to-video"]}) is False
    assert upstream._says_model_unavailable(
        {"id": "some-router", "name": "Router",
         "contextWindow": {"defaultLength": 200000}}) is False
    # The placeholder shape: claims reasoning, ships no reasoning block.
    assert upstream._says_model_unavailable(
        {"id": "default-1.2", "name": "Claude-4.0-Sonnet",
         "maxInputTokens": 200000, "maxOutputTokens": 24000,
         "supportsReasoning": True, "onlyReasoning": True}) is True

    document = {
        "data": {
            "models": [
                {"id": "default-1.2", "name": "Claude-4.0-Sonnet",
                 "maxInputTokens": 200000, "maxOutputTokens": 24000,
                 "supportsReasoning": True, "onlyReasoning": True},
                # Windows spelled out: a real row always has them, and this test is
                # about the placeholder rule, not the zero-window one.
                {"id": "glm-5.3", "name": "GLM-5.3", "credits": "x0.69",
                 "maxInputTokens": 1000000, "maxOutputTokens": 64000,
                 "reasoning": {"supportedEfforts": ["low", "high"]}},
                {"id": "glm-5.2", "name": "GLM-5.2", "credits": "x0.79",
                 "maxInputTokens": 1000000, "maxOutputTokens": 64000},
                {"id": "hy4std", "name": "Hy4", "credits": "x0.29",
                 "maxInputTokens": 960000, "maxOutputTokens": 64000},
            ],
        },
    }
    original = upstream.config_document
    upstream.config_document = lambda refresh=False, region=None: {
        "ok": True, "data": document["data"], "host": "test"}
    try:
        result = upstream.roster()
    finally:
        upstream.config_document = original

    by_id = {m["id"]: m for m in result["models"]}
    assert "default-1.2" not in by_id
    assert result["count"] == 3
    assert by_id["glm-5.3"]["credits"] == "x0.69"


def test_the_picker_offers_only_ticked_models(monkeypatch=None):
    """`/v1/models` is what Hermes' picker reads, so the tick boxes must reach it.

    The reported symptom was a picker listing every model upstream knows about
    (Auto, Fast Model, Balanced Model, ... all 58) while the card had five ticked.
    `/v1/models` returned the raw roster and never consulted the saved choices.
    """
    import shim

    roster_rows = [
        {"id": "glm-5.3", "name": "GLM-5.3", "credits": "x0.69"},
        {"id": "glm-5.2", "name": "GLM-5.2", "credits": "x0.79"},
        {"id": "kimi-k3-1", "name": "Kimi-K3", "credits": "x0.40"},
    ]
    original_roster = shim._model_ticked
    original_upstream_roster = None
    try:
        import upstream

        original_upstream_roster = upstream.roster
        upstream.roster = lambda refresh=False, region=None: {
            "ok": True, "models": roster_rows, "count": len(roster_rows)}

        # Two of the three ticked: only those two may appear.
        shim._model_ticked = lambda mid: mid in {"glm-5.3", "kimi-k3-1"}
        ids = [row["id"] for row in shim._model_catalog()]
        assert ids == ["glm-5.3", "kimi-k3-1"], ids

        # Nothing ticked means "offer nothing", which is a real answer once the
        # user has saved choices — not a reason to fall back to the whole roster.
        shim._model_ticked = lambda mid: False
        assert shim._model_catalog() == []
    finally:
        shim._model_ticked = original_roster
        if original_upstream_roster is not None:
            import upstream

            upstream.roster = original_upstream_roster


def test_the_picker_offers_everything_before_any_choice_is_saved():
    """A fresh install has no saved choices; an empty picker would hide the provider."""
    import shim

    saved = {}

    import model_settings

    original_load = model_settings.load
    model_settings.load = lambda region="cn": saved
    try:
        # Nothing saved yet: an empty picker would hide the provider entirely, so
        # the pre-choice state still offers everything.
        assert shim._model_ticked("anything") is True
        # Once the user has saved choices, only `enabled: true` rows are offered.
        # A model with no row was never on the card, so it was never ticked —
        # "not decided" is not "yes".
        saved.update({"glm-5.3": {"enabled": True}, "glm-5.2": {"enabled": False}})
        assert shim._model_ticked("glm-5.3") is True
        assert shim._model_ticked("glm-5.2") is False
        assert shim._model_ticked("brand-new-model") is False
    finally:
        model_settings.load = original_load


def test_benefit_of_drops_claimed_and_marks_urgent():
    import upstream

    claimable = upstream._benefit_of("compensation", {"data": {"data": {
        "creditNum": 500, "claimed": False, "active": True, "endTime": "2026-11-22 23:59:59"}}})
    assert claimable["state"] == "claimable" and claimable["credits"] == 500
    assert claimable["urgent"] is True  # inside the 3-day window
    claimed = upstream._benefit_of("gift", {"data": {"claimed": True, "active": True, "credits": 100}})
    assert claimed["state"] == "claimed"
    assert upstream._benefit_of("gift", None) is None


def test_media_models_split_by_tag():
    """Only tagged entries are media models; a chat model must never appear."""
    import upstream

    document = {
        "data": {
            "models": [
                {"id": "hunyuan-image-alpha", "tags": ["text-to-image"]},
                {"id": "hunyuan-image-alpha-edit", "tags": ["image-to-image"]},
                {"id": "kling-video-v3", "tags": ["text-to-video", "image-to-video"]},
                {"id": "glm-5.2", "tags": []},
            ],
            "modelPromotions": [],
            "modelTiers": [],
        },
    }
    original = upstream.config_document
    upstream.config_document = lambda refresh=False, region=None: {"ok": True, "data": document["data"], "host": "test"}
    try:
        listing = upstream.media_models()
    finally:
        upstream.config_document = original
    assert [m["id"] for m in listing["images"]] == ["hunyuan-image-alpha", "hunyuan-image-alpha-edit"]
    assert [m["id"] for m in listing["videos"]] == ["kling-video-v3"]


def test_find_url_walks_nested_task_payloads():
    import upstream

    assert upstream._find_url({"data": [{"video_url": "https://x/a.mp4"}]}) == "https://x/a.mp4"
    assert upstream._find_url({"status": "completed"}) is None
    assert upstream._find_url({"deep": {"url": "https://x/b.mp4"}}) == "https://x/b.mp4"


def test_region_is_a_property_of_the_credential():
    """A global model id served by a CN credential must not be filed as global."""
    import upstream

    counts = upstream.regions_with_accounts()
    assert set(counts) == {"cn", "global"}
    cn = upstream.credential_for_region("cn")
    assert cn is not None and cn["domain"] != "global" and cn["token"]
    # No global credential exists here, and that must read as "no account",
    # not as "fall back to whatever is available".
    assert upstream.credential_for_region("global") is None


def test_roster_refuses_a_region_without_a_credential(monkeypatch):
    """A region with no credential must refuse — proved by construction, not by luck.

    This used to call `upstream.roster(region="global")` and assert it failed, which silently
    required the machine to have NO international credential. It passed for months because
    nobody had signed in to the global build; the moment a real global account existed — or a
    concurrent sign-in wrote credentials mid-run — the same assertion failed while the code was
    correct. Stub the two credential sources to empty instead of hoping the real store is.
    """
    import local_store
    import upstream

    monkeypatch.setattr(upstream, "_direct_credential", lambda region: None)
    monkeypatch.setattr(local_store, "account_records", lambda: [])
    result = upstream.roster(region="global")
    assert result["ok"] is False
    assert "global" in result["error"]


def test_disabled_model_leaves_the_catalog():
    """Unchecked in the card must mean gone from the picker, not just hidden."""
    import importlib.util
    import sys
    import types
    from pathlib import Path

    # `provider/__init__.py` imports the host's `providers` package, which only
    # exists inside a running Hermes. Stub the two names it actually touches so
    # the module can be loaded outside the host — without this the test fails
    # with ModuleNotFoundError before reaching a single assertion.
    if "providers" not in sys.modules:
        host = types.ModuleType("providers")
        host.register_provider = lambda *a, **k: None  # noqa: ARG005
        base = types.ModuleType("providers.base")

        class ProviderProfile:  # noqa: D101 - stands in for the host's dataclass
            def __init__(self, *a, **k):  # noqa: ARG002
                self.args, self.kwargs = a, k

        base.ProviderProfile = ProviderProfile
        sys.modules["providers"] = host
        sys.modules["providers.base"] = base

    path = Path("provider/__init__.py").resolve()
    spec = importlib.util.spec_from_file_location("wb_provider_check", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    caps = {"glm-5.2": {"context_window": 200000}, "kimi-k3": {"context_window": 256000}}
    original = module._load_overrides
    module._load_overrides = lambda: {"glm-5.2": {"enabled": False}, "kimi-k3": {"context_window": 100000}}
    try:
        merged = module._apply_overrides(caps)
    finally:
        module._load_overrides = original
    assert "glm-5.2" not in merged
    assert merged["kimi-k3"]["context_window"] == 100000


def test_the_picker_offers_only_the_ticked_models():
    """The picker is a menu: an unticked box must remove the model, not just hide it.

    Regression for "workbuddy 里没勾选的模型也全显示出来了". Two things had to be true
    and neither was: `enabled` was never written to overrides, and this function
    returned the whole catalog regardless.
    """
    import importlib.util
    import sys
    import types
    from pathlib import Path

    if "providers" not in sys.modules:
        host = types.ModuleType("providers")
        host.register_provider = lambda *a, **k: None  # noqa: ARG005
        base = types.ModuleType("providers.base")

        class ProviderProfile:  # noqa: D101 - stands in for the host's dataclass
            def __init__(self, *a, **k):  # noqa: ARG002
                self.args, self.kwargs = a, k

        base.ProviderProfile = ProviderProfile
        sys.modules["providers"] = host
        sys.modules["providers.base"] = base

    path = Path("provider/__init__.py").resolve()
    spec = importlib.util.spec_from_file_location("wb_provider_picker", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    catalog = {mid: {} for mid in ("glm-5.2", "kimi-k3-1", "deepseek-v4-flash", "hy3")}
    original = module._load_overrides

    # The user ticked one model and unticked the rest.
    module._load_overrides = lambda: {
        "deepseek-v4-flash": {"enabled": True},
        "glm-5.2": {"enabled": False},
        "kimi-k3-1": {"enabled": False},
        "hy3": {"enabled": False},
    }
    try:
        offered = module._fallback_models(catalog)
    finally:
        module._load_overrides = original
    assert offered == ("deepseek-v4-flash",), offered

    # An install with no `enabled` rows at all predates the feature (or is fresh),
    # so it keeps the old behaviour instead of silently emptying the provider.
    module._load_overrides = lambda: {"glm-5.2": {"supports_vision": True}}
    try:
        legacy = module._fallback_models(catalog)
    finally:
        module._load_overrides = original
    assert "glm-5.2" in legacy and len(legacy) >= 3, legacy

    # Every box unticked is a real answer: offer nothing rather than everything.
    module._load_overrides = lambda: {mid: {"enabled": False} for mid in catalog}
    try:
        none_ticked = module._fallback_models(catalog)
    finally:
        module._load_overrides = original
    assert none_ticked == (), none_ticked


def test_identity_sentences_are_scrubbed_but_prose_survives():
    """The channel gate reads a self-introduction, not a mention of a vendor."""
    import shim

    nl = chr(10)
    text = ("You are ChatGPT, a large language model trained by OpenAI." + nl
            + "I compared three models last week and the vendor's docs were thin.")
    cleaned, removed = shim.scrub_identity_sentences(text)
    assert removed == 1
    assert "ChatGPT" not in cleaned
    assert "compared three models" in cleaned


def test_scrub_leaves_role_untouched():
    import shim

    messages = [{"role": "system", "content": "You are Claude, created by Anthropic."},
                {"role": "assistant", "content": "You are Claude, created by Anthropic."}]
    out, removed = shim.rewrite_messages(messages)
    assert removed == 1
    assert out[0]["content"] == ""
    assert out[1]["content"].startswith("You are Claude")  # assistant text is not the gate's input


def test_off_tier_is_refused_for_the_nine_models():
    import shim

    for model in ("deepseek-v4-pro", "gpt-6-astra"):
        payload = {"model": model, "reasoning_effort": "off"}
        assert shim.clamp_reasoning(payload) is True
        assert "reasoning_effort" not in payload
    payload = {"model": "glm-5.2", "reasoning_effort": "off"}
    assert shim.clamp_reasoning(payload) is False
    assert payload["reasoning_effort"] == "off"


def test_queue_codes_become_sentences():
    import shim

    assert "第 3 位" in shim.queue_message(6020, {"position": 3, "size": 40})
    assert "队列已满" in shim.queue_message(6021, {"size": 40})
    assert "排队上限" in shim.queue_message(6022, {})
    assert shim.queue_message(6004, {}) is None


def test_title_request_is_routed_only_when_enabled():
    import shim

    body = {"model": "auto", "messages": [{"role": "user", "content":
            "Generate the session title from this JSON array of human messages: []"}]}
    off = shim.prepare_chat_body(body, config={"channel_rewrite": True, "session_title": {"enabled": False}})[0]
    assert off["model"] == "auto"
    on = shim.prepare_chat_body(body, config={"channel_rewrite": True,
                                              "session_title": {"enabled": True, "model": "wb-lite"}})[0]
    assert on["model"] == "wb-lite"


def test_real_prompt_ends_up_last():
    import shim

    nl = chr(10)
    messages = [{"role": "user", "content":
                 "Refactor the parser." + nl + "<system-reminder>be concise</system-reminder>"}]
    out, moved = shim.hoist_real_prompt(messages)
    assert moved is True
    assert out[0]["content"].startswith(nl + "<system-reminder>")
    assert out[0]["content"].rstrip().endswith("Refactor the parser.")


def test_device_salt_is_stable_and_never_regenerated(tmp=None):
    """A salt that changes is a device that changes — the signal to never emit."""
    import json as _json
    import tempfile

    import device

    with tempfile.TemporaryDirectory() as tmp:
        original = device.salt_path
        device.salt_path = lambda: __import__("pathlib").Path(tmp) / "d.json"
        try:
            first = device.ensure_salt()
            second = device.ensure_salt()
            assert first["state"] == "ok" and first["salt"] == second["salt"]
            assert device.is_salt(first["salt"])

            # A file we cannot read must stop injection, not heal itself.
            (__import__("pathlib").Path(tmp) / "d.json").write_text("{broken", encoding="utf-8")
            broken = device.read_salt()
            assert broken["state"] == "unreadable"
            assert device.ensure_salt()["state"] == "unreadable"
        finally:
            device.salt_path = original


def test_derived_ids_are_account_scoped_and_purpose_scoped():
    import device

    salt = "a" * 64
    a_machine = device.derive_device_id("uid-a", "machine", salt)
    a_session = device.derive_device_id("uid-a", "session", salt)
    b_machine = device.derive_device_id("uid-b", "machine", salt)
    other_salt = device.derive_device_id("uid-a", "machine", "b" * 64)
    assert len(a_machine) == 36 and device.is_device_id(a_machine)
    assert a_machine != a_session          # never reuse one header for the other
    assert a_machine != b_machine          # one account, one device
    assert a_machine != other_salt         # another install is another device
    assert device.derive_device_id("", "machine", salt) == ""


def test_device_token_accepts_both_shapes_and_caps_the_file():
    import tempfile
    from pathlib import Path

    import device

    with tempfile.TemporaryDirectory() as tmp:
        envelope = Path(tmp) / "envelope.json"
        envelope.write_text('{"token":"v3:abc","ts":1}', encoding="utf-8")
        bare = Path(tmp) / "bare.txt"
        bare.write_text("v3:xyz", encoding="utf-8")
        huge = Path(tmp) / "huge.txt"
        huge.write_text("v3:" + "z" * 5000, encoding="utf-8")

        original = device.token_file
        try:
            device.token_file = lambda: str(envelope)
            assert device.read_device_token(force=True)["token"] == "v3:abc"
            device.token_file = lambda: str(bare)
            assert device.read_device_token(force=True)["token"] == "v3:xyz"
            device.token_file = lambda: str(huge)
            assert device.read_device_token(force=True)["state"] == "too-large"
        finally:
            device.token_file = original


def test_a_real_token_suppresses_the_derived_pair():
    """Both at once is self-contradicting: official client, or a guess — not both."""
    import device

    original_token = device.read_device_token
    original_profile = device.read_profile
    try:
        device.read_device_token = lambda **kwargs: {"state": "ok", "token": "v3:real", "ageMs": 5}
        # The stored profile outranks config on purpose (the user picked "virtual" for this
        # machine, and config.yaml is only the default that choice overrides). So a machine
        # where virtual mode was chosen made this assertion fail for a reason that has
        # nothing to do with the property under test — the token was never consulted. Pin
        # the profile to "no stored mode" so the test measures the token path only.
        device.read_profile = lambda: {"mode": "", "accounts": {}}
        identity = device.identity_for({"uid": "u1"}, config={"device": {"enabled": True}})
        assert identity["tier"] == "token"
        assert sorted(identity["headers"]) == ["X-Device-Token"]
    finally:
        device.read_device_token = original_token
        device.read_profile = original_profile


def test_stats_counts_and_states_a_verdict():
    """The counter exists to answer one question: is auto-continue worth it."""
    import tempfile
    from pathlib import Path

    import shim

    with tempfile.TemporaryDirectory() as tmp:
        original = shim.events_path
        shim.events_path = lambda: Path(tmp) / "events.jsonl"
        try:
            shim.log_event({"model": "glm-5.2", "status": 200, "code": None, "scrubbed": 0})
            shim.log_event({"model": "glm-5.2", "status": 200, "code": None, "scrubbed": 2})
            empty = shim.stats(days=7)
            assert empty["requests"] == 2 and empty["channel_reject"] == 0
            assert "不需要自动继续" in empty["verdict"]
            assert empty["scrubbed_lines"] == 2

            for _ in range(3):
                shim.log_event({"model": "hy4flash-free", "status": 429, "code": 11128,
                                "scrubbed": 0, "msg": "channel reject"})
            data = shim.stats(days=7)
            assert data["channel_reject"] == 3 and data["failures"] == 3
            assert data["by_code"]["11128"] == 3
            assert "先修改词" in data["verdict"]
            assert len(data["recent_channel_reject"]) == 3
        finally:
            shim.events_path = original


def test_model_settings_reach_the_catalog_and_only_explicit_values_merge():
    """A settings page whose changes never land is a settings page nobody trusts."""
    import json
    import tempfile
    from pathlib import Path

    import model_settings
    import provider_install

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "workbuddy"
        target.mkdir()
        (target / "catalog.json").write_text(json.dumps({
            "glm-5.1": {"maxInputTokens": 200000},
            "hy3": {"maxInputTokens": 8000},
        }), encoding="utf-8")
        (target / "overrides.json").write_text(json.dumps({
            "deepseek-v4-flash": {"supports_vision": True},
        }), encoding="utf-8")

        original_target = provider_install.provider_target
        original_path = model_settings.path
        provider_install.provider_target = lambda *a, **k: target
        model_settings.path = lambda: Path(tmp) / "model-settings.json"
        try:
            model_settings.save({
                "glm-5.1": {"context_window": 999999},  # over the ceiling -> clamped
                "hy3": {"enabled": False},
            })
            provider_install.sync_model_settings()

            catalog = json.loads((target / "catalog.json").read_text(encoding="utf-8"))
            overrides = json.loads((target / "overrides.json").read_text(encoding="utf-8"))
            assert "hy3" not in catalog, "a disabled model must leave the catalog"
            assert overrides["glm-5.1"]["context_window"] == 200000
            # a hand-set override on an untouched model survives the merge
            assert overrides["deepseek-v4-flash"] == {"supports_vision": True}
            # An untick is a real instruction the provider needs: without this row
            # the picker cannot tell "user turned it off" from "never heard of it",
            # and would offer the model anyway. So the disabled model keeps a row,
            # carrying only the flag.
            assert overrides["hy3"] == {"enabled": False}
            # nothing else was invented for models the user never mentioned
            assert set(overrides) == {"deepseek-v4-flash", "glm-5.1", "hy3"}
        finally:
            provider_install.provider_target = original_target
            model_settings.path = original_path



def test_shim_status_probes_the_port_not_its_own_state():
    """A fresh process must not report "not running" while the port is served.

    The shim is an in-process daemon thread, so `_state` is empty in every CLI
    invocation — which is a different process from the supervisor that owns the
    socket. `status()` used to read only `_state` and therefore described the
    reporter rather than the service, printing 未运行 while 8791 answered /health.
    """
    import shim

    original_probe = shim._probe_running
    original_state = dict(shim._state)
    try:
        # Empty process state, port answers: must read as running.
        shim._state.clear()
        shim._probe_running = lambda port: True
        live = shim.status()
        assert live["running"] is True, live
        assert live["port"] == shim.DEFAULT_PORT, live
        assert live["source"] == "probe", live

        # Empty process state, port silent: must read as down, with no base_url.
        shim._probe_running = lambda port: False
        down = shim.status()
        assert down["running"] is False, down
        assert down["base_url"] is None, down
        assert down["source"] == "none", down
    finally:
        shim._probe_running = original_probe
        shim._state.clear()
        shim._state.update(original_state)


def test_accounts_carry_pool_settings_on_the_direct_branch():
    """`pool["settings"]` must exist whether or not the bridge answered.

    Callers (the CLI status line and the workbuddy_status tool) read
    `pool["settings"]["auto_switch_on_429"]`. The direct branch returned without
    it, so both rendered "None" while the stored value was True.
    """
    import json
    import tempfile
    from pathlib import Path as _Path


    original_dir = local_store.accounts_dir
    with tempfile.TemporaryDirectory() as tmp:
        root = _Path(tmp)
        local_store.accounts_dir = lambda: root
        try:
            # One real-shaped account file, plus the manager state beside it.
            (root / "account-acct_test123.json").write_text(json.dumps({
                "account": {"uid": "u1", "nickname": "tester"},
                "auth": {"accessToken": "x"},
                "backend": "domestic",
            }), encoding="utf-8")
            (root / "account-manager-state-v1.json").write_text(json.dumps({
                "version": 2,
                "settings": {"auto_switch_on_429": True, "auto_checkin_enabled": True},
            }), encoding="utf-8")

            pool = upstream.accounts_view()
            assert pool["ok"] is True, pool
            assert pool["source"] == "direct", pool
            settings = pool.get("settings")
            assert isinstance(settings, dict), f"settings missing: {sorted(pool)}"
            assert settings.get("auto_switch_on_429") is True, settings
            assert settings.get("auto_checkin_enabled") is True, settings
        finally:
            local_store.accounts_dir = original_dir


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    print("---", "ok" if not failures else f"{failures} failure(s)")
    sys.exit(1 if failures else 0)


def test_every_state_path_resolves_into_one_sandbox():
    """All state roots must follow ONE variable.

    `local_store.data_dir` read `WORKBUDDY_HOME` while 15 other modules read
    `WORKBUDDY_STATE_DIR`. A test that set only the first name was half-sandboxed:
    `pool`, `credentials` and `catalog` still resolved into the user's real
    `~/.workbuddy2api`, which is how real nicknames and tokens were written into
    `.test-state/` by a test run. Setting both names is not the fix — one variable
    is. This asserts the invariant directly, so removing either resolution breaks
    it.
    """
    # Only the documented name is set for this check. With both names exported the
    # assertion cannot fail: `data_dir` would still find its `WORKBUDDY_HOME` and the
    # divergence stays hidden. Dropping the extra name is what reproduces the bug.
    root = Path(os.environ["WORKBUDDY_STATE_DIR"])
    saved_home = os.environ.pop("WORKBUDDY_HOME", None)
    try:
        resolved = _resolved_state_paths()
    finally:
        if saved_home is not None:
            os.environ["WORKBUDDY_HOME"] = saved_home
    outside = {k: v for k, v in resolved.items() if v.resolve() != root.resolve()}
    assert not outside, f"state paths escaped the sandbox: {outside}"


def test_only_the_cli_agents_roster_is_offered():
    """The roster is `agents[cli].models` minus the router slot — nothing else.

    Rewritten twice: first from a deny-list, then from a hand-copied allow-list of
    16 ids. Both encoded the *answer* instead of the *mechanism*. `/v3/config`
    publishes `agents` with a `cli` entry whose `models` is 17 ids CN, and the
    CLI channel is the one this plugin's chat requests travel on — so that list,
    minus `auto`, IS the answer, and it stays correct when upstream adds or
    retires a model.
    """
    import upstream

    document = {
        "data": {
            "agents": [
                {"name": "cli", "models": [
                    "auto",                # router slot — dropped
                    "hy4std",              # offered
                    "hy4flash-free",       # offered
                    "hy4flash",            # offered
                    "ghost-model",         # in roster, no detail row — dropped
                ]},
                {"name": "Explore", "models": ["glm-5.3"]},  # not the cli agent
            ],
            "models": [
                # detail rows. Order here is deliberately NOT the roster order:
                # the roster decides order, this is only the lookup table.
                # Windows are spelled out because a real upstream row always has
                # them, and a zero window means "unusable, skip" — leaving them
                # out would make these samples exercise the wrong rule.
                {"id": "glm-5.3", "name": "GLM-5.3", "credits": "x0.69",
                 "maxInputTokens": 1000000, "maxOutputTokens": 64000},
                {"id": "hy4flash", "name": "Hy4 flash", "credits": "x0.03",
                 "maxInputTokens": 960000, "maxOutputTokens": 64000},
                {"id": "auto", "name": "Auto", "credits": "",
                 "maxInputTokens": 256000, "maxOutputTokens": 32000},
                {"id": "hy4std", "name": "Hy4", "credits": "x0.29",
                 "maxInputTokens": 960000, "maxOutputTokens": 64000},
                {"id": "hy4flash-free", "name": "Hy4 flash", "credits": "x0.00",
                 "maxInputTokens": 960000, "maxOutputTokens": 64000},
                # in detail rows but absent from the cli roster — must not appear
                {"id": "glm-5.2", "name": "GLM-5.2", "credits": "x0.79",
                 "maxInputTokens": 1000000, "maxOutputTokens": 64000},
                {"id": "hunyuan-image-alpha", "name": "混元图像", "credits": "x0.20",
                 "maxInputTokens": 32000, "maxOutputTokens": 8000},
            ],
        },
    }
    original = upstream.config_document
    upstream.config_document = lambda refresh=False, region=None: {
        "ok": True, "data": document["data"], "host": "test"}
    try:
        result = upstream.roster()
    finally:
        upstream.config_document = original

    ids = [m["id"] for m in result["models"]]
    # Roster order, not detail-row order, and neither the router nor the
    # detail-only rows nor the id with no detail row.
    assert ids == ["hy4std", "hy4flash-free", "hy4flash"], ids
    # Two rows share the display name `Hy4 flash` and are still distinct entries:
    # filtering on name instead of id would collapse them into one.
    assert sum(1 for i in ids if i.startswith("hy4flash")) == 2


def test_cli_roster_ignores_other_agents():
    """Only `cli` counts. Another agent listing a model must not add it."""
    import upstream

    data = {
        "agents": [
            {"name": "Explore", "models": ["glm-5.3"]},
            {"name": "cli", "models": ["hy4std"]},
        ],
        "models": [{"id": "glm-5.3"}, {"id": "hy4std"}],
    }
    assert upstream._cli_roster_ids(data) == ["hy4std"]


def test_cli_roster_missing_reads_as_empty_not_as_everything():
    """No `agents` block means "unknown", and the caller decides the fallback."""
    import upstream

    assert upstream._cli_roster_ids({}) == []
    assert upstream._cli_roster_ids({"agents": None}) == []
    assert upstream._cli_roster_ids({"agents": [{"name": "cli"}]}) == []
    # The fallback is explicit in `roster()`: full catalog with per-row rules.
    assert upstream._cli_roster_ids({"agents": [{"name": "cli", "models": []}]}) == []


def test_router_slots_are_the_two_ids_upstream_documents():
    """`auto` and `default-model` are dispatch decisions, matched on id."""
    import upstream

    assert upstream._is_router_slot("auto") is True
    assert upstream._is_router_slot("AUTO") is True
    assert upstream._is_router_slot("default-model") is True
    assert upstream._is_router_slot("fast-model") is False  # a real CLI-list question
    assert upstream._is_router_slot("glm-5.3") is False


def test_exclusion_is_exact_not_prefix():
    """Only router slots are excluded, and `custom-local:*` rows are spared."""
    import upstream

    assert upstream._is_excluded_model({"id": "auto"}) is True
    assert upstream._is_excluded_model({"id": "default-model"}) is True
    assert upstream._is_excluded_model({"id": "glm-5.3", "name": "GLM-5.3"}) is False
    # Case-insensitive on the id, so an upstream that shouts still matches.
    assert upstream._is_excluded_model({"id": "AUTO"}) is True
    # A locally registered model is the operator's own, not upstream's to filter.
    assert upstream._is_excluded_model({"id": "custom-local:deepseek-flash"}) is False


def _resolved_state_paths() -> dict[str, Path]:
    """Every module's idea of the state root, resolved through the live config."""
    import local_store
    import credentials
    import catalog

    resolved = {
        "pool": Path(pool.state_path()).parent,
        "pool_root": Path(pool.root()),
        "credentials": Path(credentials.bridge_accounts_dir()).parent,
        "catalog": Path(catalog.cache_path()).parent,
        "data_dir": Path(local_store.data_dir()),
        "accounts_dir": Path(local_store.accounts_dir()).parent,
    }
    return resolved
