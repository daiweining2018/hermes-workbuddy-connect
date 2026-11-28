"""Offline tests for ``model_settings`` (the per-model manager backend).

No bridge, no network, no credits: the roster is passed in explicitly, and the
only function that would call upstream (``upstream.roster``) is monkeypatched.

Run directly: ``python tests/test_model_settings.py``.
"""

from __future__ import annotations

import json
import os
import pytest
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import model_settings  # noqa: E402
import overrides  # noqa: E402
import shim  # noqa: E402
import upstream  # noqa: E402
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
    """
    monkeypatch.setenv("WORKBUDDY_HOME", _SANDBOX)
    monkeypatch.setenv("WORKBUDDY_STATE_DIR", _SANDBOX)



class _Sandbox:
    """Point ``model_settings.path`` at a throwaway file for the block."""

    def __init__(self) -> None:
        self._tmp: tempfile.TemporaryDirectory[str] | None = None
        self._original = model_settings.path

    def __enter__(self) -> "_Sandbox":
        self._tmp = tempfile.TemporaryDirectory()
        target = Path(self._tmp.name) / "model-settings.json"
        model_settings.path = lambda: target  # type: ignore[assignment]
        return self

    def __exit__(self, *_exc: object) -> None:
        model_settings.path = self._original  # type: ignore[assignment]
        if self._tmp is not None:
            self._tmp.cleanup()


def _rows() -> list[dict]:
    """A roster slice with every shape the resolver has to handle."""
    return [
        {"id": "glm-5.2", "name": "GLM-5.2", "context": 1_000_000, "max_output": 96_000,
         "supports_images": True, "supports_reasoning": True, "effort": "high"},
        # Upstream refuses `off` for this one.
        {"id": "deepseek-v4-pro", "name": "Deepseek-V4-Pro", "context": 1_000_000,
         "max_output": 50_000, "supports_images": True, "supports_reasoning": True,
         "effort": "high"},
        # Not in the catalog and not in VISION_VERIFIED: no evidence, no vision.
        {"id": "brand-new-model", "name": "Brand New", "context": 128_000,
         "max_output": 8_000, "supports_images": True, "supports_reasoning": False},
    ]


def test_apply_leaves_the_roster_untouched():
    rows = _rows()
    before = [dict(row) for row in rows]
    resolved = model_settings.apply(rows)
    assert rows == before, "apply() must not mutate its input"
    assert resolved is not rows
    assert all(row is not src for row, src in zip(resolved, rows))
    assert len(resolved) == len(rows)


def test_apply_adds_the_five_fields_with_defaults():
    resolved = {row["id"]: row for row in model_settings.apply(_rows())}
    for row in resolved.values():
        for key in ("enabled", "context_window", "default_reasoning", "vision", "allow_off"):
            assert key in row, key
    glm = resolved["glm-5.2"]
    # Default is now "unticked unless it is free": the model list is a menu to pick
    # from, and pre-ticking a paid model is how a user gets billed for something they
    # never chose. glm-5.2 costs x0.52, so it starts off.
    assert glm["enabled"] is False                     # paid model, not chosen yet
    assert glm["allow_off"] is False                   # default off
    assert glm["context_window"] == 1_000_000          # the model's own ceiling
    assert glm["default_reasoning"] == "high"          # its declared single tier


def test_free_models_start_ticked_and_paid_ones_do_not():
    """The two halves of the new default, asserted separately.

    Free starts on so the screen is never empty (an empty model list leaves the
    provider with nothing to route to); paid starts off so nothing is billed before
    the user asks for it.
    """
    rows = model_settings.apply([
        {"id": "free-a", "name": "Free A", "credits": "x0.00"},
        {"id": "free-b", "name": "Free B", "credits": "x0.00 credits"},
        {"id": "paid", "name": "Paid", "credits": "x0.29"},
        {"id": "unknown-price", "name": "Unknown", "credits": ""},
        {"id": "no-price", "name": "Missing"},
    ])
    by_id = {row["id"]: row for row in rows}
    assert by_id["free-a"]["enabled"] is True, "x0.00 is free"
    assert by_id["free-b"]["enabled"] is True, "the seed spells it 'x0.00 credits'"
    assert by_id["paid"]["enabled"] is False
    # An unknown price is NOT free: defaulting it to on bills the user for a model
    # whose cost nobody established.
    assert by_id["unknown-price"]["enabled"] is False
    assert by_id["no-price"]["enabled"] is False


def test_an_explicit_choice_beats_the_free_default():
    """Ticking or unticking a free model must stick, or the box is decorative."""
    saved = model_settings.load()
    try:
        model_settings.save({"free-a": {"enabled": False},
                             "paid": {"enabled": True}})
        by_id = {row["id"]: row for row in model_settings.apply([
            {"id": "free-a", "name": "Free A", "credits": "x0.00"},
            {"id": "paid", "name": "Paid", "credits": "x0.29"},
        ])}
        assert by_id["free-a"]["enabled"] is False, "user unticked it, default must not win"
        assert by_id["paid"]["enabled"] is True, "user ticked it, default must not win"
    finally:
        model_settings._write(saved)


def test_unknown_id_is_not_given_vision():
    """No evidence means False: the upstream `supports_images` flag is not proof."""
    resolved = {row["id"]: row for row in model_settings.apply(_rows())}
    assert resolved["brand-new-model"]["vision"] is False
    assert "brand-new-model" not in model_settings.VISION_VERIFIED
    # ...and a verified id still gets True without any user setting.
    assert resolved["glm-5.2"]["vision"] is False       # text model, not verified
    assert "glm-5v-turbo" in model_settings.VISION_VERIFIED


def test_off_refused_models_cannot_allow_off():
    with _Sandbox():
        model_settings.save({"deepseek-v4-pro": {"allow_off": True},
                             "glm-5.2": {"allow_off": True}})
        resolved = {row["id"]: row for row in model_settings.apply(_rows())}
        assert "deepseek-v4-pro" in shim.REFUSES_OFF_MODEL_IDS
        assert resolved["deepseek-v4-pro"]["allow_off"] is False, "refused model must stay False"
        assert resolved["glm-5.2"]["allow_off"] is True, "others follow the user"


def test_context_window_is_clamped_to_the_model_ceiling():
    with _Sandbox():
        model_settings.save({"glm-5.2": {"context_window": 5_000_000},
                             "brand-new-model": {"context_window": 64_000}})
        resolved = {row["id"]: row for row in model_settings.apply(_rows())}
        assert resolved["glm-5.2"]["context_window"] == 1_000_000
        assert resolved["brand-new-model"]["context_window"] == 64_000  # under the cap


def test_default_reasoning_picks_the_middle_tier():
    tiers = {"id": "tiered-model", "reasoning_options": ["low", "high", "max"]}
    assert model_settings.reasoning_options(tiers) == ["low", "high", "max"]
    assert model_settings.default_reasoning_for(tiers) == "high", "middle, never the weakest"
    # The user's explicit choice wins over the fallback.
    with _Sandbox():
        model_settings.save({"tiered-model": {"default_reasoning": "low"}})
        assert model_settings.default_reasoning_for(tiers) == "low"


def test_reasoning_options_are_never_invented():
    assert model_settings.reasoning_options({"id": "silent-model"}) == []
    assert model_settings.default_reasoning_for({"id": "silent-model"}) is None
    # Upstream publishes a single tier; that is a one-element answer, not a guess.
    assert model_settings.reasoning_options({"id": "x", "effort": "medium"}) == ["medium"]
    assert model_settings.default_reasoning_for({"id": "x", "effort": "medium"}) == "medium"


def test_off_is_not_used_as_default_for_refused_models():
    with _Sandbox():
        model_settings.save({"deepseek-v4-pro": {"default_reasoning": "off"},
                             "glm-5.2": {"default_reasoning": "off"}})
        assert model_settings.default_reasoning_for({"id": "deepseek-v4-pro", "effort": "high"}) == "high"
        assert model_settings.default_reasoning_for({"id": "glm-5.2", "effort": "high"}) == "off"


def test_to_overrides_emits_only_keys_overrides_accepts():
    allowed = set(overrides._ALLOWED)
    with _Sandbox():
        model_settings.save({"glm-5.2": {"context_window": 200_000, "vision": False}})
        data = model_settings.to_overrides(_rows())
        assert data, "expected at least one model"
        for model_id, entry in data.items():
            unknown = set(entry) - allowed
            assert not unknown, f"{model_id} emitted keys overrides.py drops: {unknown}"
        glm = data["glm-5.2"]
        assert glm["context_window"] == 200_000
        assert glm["max_tokens"] == 96_000
        assert glm["supports_vision"] is False
        # A round-trip through overrides.py must keep every emitted key.
        assert overrides.load(_write_overrides(data)) == data


def _write_overrides(data: dict) -> Path:
    target = Path(tempfile.mkdtemp()) / "overrides.json"
    overrides.save(target, data)
    return target


def test_storage_roundtrip_drops_unknown_keys_and_clears_on_none():
    with _Sandbox():
        assert model_settings.load() == {}
        model_settings.save({"glm-5.2": {"enabled": False, "context_window": 200_000,
                                        "nonsense": 1, "vision": "yes"}})
        stored = model_settings.load()["glm-5.2"]
        assert stored == {"enabled": False, "context_window": 200_000}, stored
        # Shallow merge: a second patch keeps what the first one wrote.
        model_settings.save({"glm-5.2": {"default_reasoning": "high"}})
        assert model_settings.load()["glm-5.2"]["enabled"] is False
        # None clears one key only.
        model_settings.save({"glm-5.2": {"enabled": None}})
        assert "enabled" not in model_settings.load()["glm-5.2"]
        assert model_settings.reset() == {}
        assert model_settings.load() == {}


def test_summary_lists_the_fixed_tables():
    with _Sandbox():
        summary = model_settings.summary(_rows())
        assert set(summary) == {"region", "models", "vision_verified", "off_refused"}
        # `region` echoes back which catalog these rows came from: the two regions
        # are separate products, so a caller that ignores it could apply CN caps to
        # a global model id.
        assert summary["region"] == "cn"
        assert set(summary["models"]) == {"glm-5.2", "deepseek-v4-pro", "brand-new-model"}
        assert summary["vision_verified"] == sorted(model_settings.VISION_VERIFIED)
        assert summary["off_refused"] == sorted(shim.REFUSES_OFF_MODEL_IDS)
        assert summary["models"]["glm-5.2"]["vision_verified"] is False
        assert summary["models"]["deepseek-v4-pro"]["allow_off"] is False


def test_public_entry_points_use_the_roster_offline():
    """No-argument calls read upstream.roster(), which the test fakes."""
    original = upstream.roster
    upstream.roster = lambda **_kwargs: {"ok": True, "models": _rows()}  # type: ignore[assignment]
    try:
        with _Sandbox():
            assert set(model_settings.to_overrides()) == {"glm-5.2", "deepseek-v4-pro", "brand-new-model"}
            assert len(model_settings.summary()["models"]) == 3
    finally:
        upstream.roster = original  # type: ignore[assignment]


def test_regions_do_not_share_settings():
    """A setting saved for one region must never reach the other.

    CN and GLOBAL are separate upstream products: different model ids, and
    different prices for the same name. Sharing one settings map meant a CN
    toggle silently reconfigured a global model, which is why the two tabs have
    to be separate files-in-one.
    """
    with _Sandbox():
        model_settings.save({"glm-5.2": {"enabled": False}}, region="cn")
        model_settings.save({"glm-5.2": {"enabled": True}}, region="global")
        assert model_settings.load("cn")["glm-5.2"]["enabled"] is False
        assert model_settings.load("global")["glm-5.2"]["enabled"] is True
        # Writing one region must not disturb the other's map.
        model_settings.save({"deepseek-v4-pro": {"enabled": False}}, region="cn")
        assert "deepseek-v4-pro" not in model_settings.load("global")
        assert model_settings.load("global")["glm-5.2"]["enabled"] is True


def test_region_reset_is_scoped():
    """Clearing one region leaves the other region's settings intact."""
    with _Sandbox():
        model_settings.save({"glm-5.2": {"enabled": False}}, region="cn")
        model_settings.save({"glm-5.2": {"enabled": True}}, region="global")
        model_settings.reset(region="global")
        assert model_settings.load("global") == {}
        assert model_settings.load("cn")["glm-5.2"]["enabled"] is False
        # No region means a full reset, which is what "forget everything" means.
        model_settings.reset()
        assert model_settings.load("cn") == {}


def test_a_legacy_flat_file_reads_as_cn_only():
    """The pre-region file format must keep working, and must not leak to global.

    Every file written before regions existed came from CN accounts, so promoting
    it to both regions would invent global settings that were never saved.
    """
    with _Sandbox():
        target = model_settings.path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            '{"models": {"glm-5.2": {"enabled": false, "context_window": 200000}}}',
            encoding="utf-8",
        )
        assert model_settings.load("cn")["glm-5.2"]["enabled"] is False
        assert model_settings.load("global") == {}
        # And a CN-only save keeps writing the legacy shape, so an older build of
        # this plugin can still read the file it used to own.
        model_settings.save({"deepseek-v4-pro": {"enabled": False}}, region="cn")
        raw = json.loads(target.read_text(encoding="utf-8"))
        assert "regions" not in raw
        assert set(raw["models"]) == {"glm-5.2", "deepseek-v4-pro"}


def test_writing_global_switches_the_file_to_the_regions_shape():
    """Once a global setting exists the file must be explicit about regions."""
    with _Sandbox():
        model_settings.save({"glm-5.2": {"enabled": False}}, region="cn")
        model_settings.save({"glm-5.2": {"enabled": True}}, region="global")
        raw = json.loads(model_settings.path().read_text(encoding="utf-8"))
        assert set(raw["regions"]) == {"cn", "global"}
        assert raw["regions"]["cn"]["glm-5.2"]["enabled"] is False
        assert raw["regions"]["global"]["glm-5.2"]["enabled"] is True


def test_an_empty_roster_does_not_fall_back_to_the_other_region():
    """A region with no roster must show nothing, not the other region's models.

    `[]` (this region genuinely has no models) and `None` (caller supplied none)
    look alike to a `if not rows` check, but mean opposite things. Collapsing
    them made the global tab list all 58 CN models while reporting
    "no credentials" — a cross-region leak that is invisible in the payload.
    """
    with _Sandbox():
        cn_rows = [{"id": "glm-5.2", "name": "GLM-5.2"}]
        assert model_settings.summary(cn_rows, region="cn")["models"]
        # An explicit empty list means "no models here" and must stay empty.
        empty = model_settings.summary([], region="global")
        assert empty["models"] == {}
        assert empty["region"] == "global"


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
