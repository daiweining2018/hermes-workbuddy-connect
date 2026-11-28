"""An empty catalog must be explainable, not just empty.

`catalog.load` degrades silently on purpose: a corrupt cache must not blank the model
picker, and each source is optional. But "degrades silently" was indistinguishable
from "degrades unexplainably" — if the SEED file went missing, `load()` returned `{}`
and every surface that reads it simply showed nothing, with no path from the symptom
to the cause.

`load_sources()` records, per source, whether it contributed and how many entries it
added. `GET /diagnostics` publishes it. The degradation is unchanged; only the
explanation is new.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))
import catalog  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def reset() -> None:
    catalog._cache = None
    catalog._sources = {}


def test_a_healthy_load_names_every_source() -> None:
    reset()
    entries = catalog.load(refresh=True)
    sources = catalog.load_sources()
    check("catalog has entries", bool(entries), str(len(entries)))
    check("seed reported", "seed" in sources, str(sources))
    check("seed succeeded", sources["seed"].startswith("ok"), sources["seed"])
    check("cache reported", "cache" in sources, str(sources))
    # The installed `models_config.json` is not a source any more: it duplicates
    # the seed and predates the current roster, so it could only overwrite live
    # data with stale data. Its absence is the assertion, not an oversight.
    check("installed is not a source", "installed" not in sources, str(sources))


def test_a_missing_seed_is_named_not_hidden() -> None:
    """The failure that used to produce a silently empty catalog."""
    original = catalog._SEED
    reset()
    try:
        catalog._SEED = Path(tempfile.mkdtemp()) / "absent.json"
        entries = catalog.load(refresh=True)
        sources = catalog.load_sources()
    finally:
        catalog._SEED = original
        reset()
    check("the failure is recorded", sources.get("seed", "").startswith("FileNotFoundError"),
          str(sources.get("seed")))
    # Degradation still happens: whatever the cache and installed file hold survives.
    check("load still returns a dict", isinstance(entries, dict), type(entries).__name__)


def test_a_corrupt_cache_is_reported_without_raising() -> None:
    original = catalog.cache_path
    broken = Path(tempfile.mkdtemp()) / "cache.json"
    broken.write_text("{not json", encoding="utf-8")
    reset()
    try:
        catalog.cache_path = lambda: broken
        entries = catalog.load(refresh=True)
        sources = catalog.load_sources()
    finally:
        catalog.cache_path = original
        reset()
    check("corrupt cache recorded", sources.get("cache") in ("JSONDecodeError", "ValueError"),
          str(sources.get("cache")))
    check("seed still loaded", bool(entries), str(len(entries)))


def test_a_failed_source_does_not_zero_the_others() -> None:
    """Silent degradation is the design: one bad file must not empty the list."""
    original = catalog.cache_path
    broken = Path(tempfile.mkdtemp()) / "cache.json"
    broken.write_text("[]", encoding="utf-8")  # valid JSON, wrong shape
    reset()
    try:
        catalog.cache_path = lambda: broken
        entries = catalog.load(refresh=True)
        sources = catalog.load_sources()
    finally:
        catalog.cache_path = original
        reset()
    check("wrong shape named", sources.get("cache") == "not a mapping", str(sources.get("cache")))
    check("seed entries survive", bool(entries), str(len(entries)))


def test_diagnostics_publishes_the_sources() -> None:
    """The reason this exists: a user reporting an empty picker has somewhere to look."""
    import asyncio

    import plugin_api

    reset()
    payload = asyncio.run(plugin_api.diagnostics())
    check("ok", payload.get("ok") is True, str(payload.get("error")))
    check("catalog_sources present", isinstance(payload.get("catalog_sources"), dict),
          str(type(payload.get("catalog_sources")).__name__))
    check("catalog_sources not empty", bool(payload.get("catalog_sources")),
          str(payload.get("catalog_sources")))
    check("model count matches", payload.get("models_in_catalog") == len(catalog.load()),
          f"{payload.get('models_in_catalog')} vs {len(catalog.load())}")


def test_sources_are_plain_strings() -> None:
    """The payload is JSON for a diagnostics panel: no objects, no tracebacks."""
    reset()
    catalog.load(refresh=True)
    for key, value in catalog.load_sources().items():
        check(f"{key} is a short string", isinstance(value, str) and len(value) <= 160,
              f"{type(value).__name__} {value!r}")
    # And the whole thing must serialise.
    json.dumps(catalog.load_sources())


def test_normalise_keeps_every_roster_field() -> None:
    """The roster speaks snake_case; the UI reads camelCase. Map, never drop.

    This is the regression that made `repair()` write a catalog of ids and nothing
    else: a camelCase whitelist ran over snake_case rows, so context, output,
    vision, the reasoning tier and the badges all vanished and
    `model_settings.reasoning_options` could only ever answer "unknown".
    """
    roster_row = {
        "id": "fast-model", "name": "快速", "vendor": "f",
        "context": 300000, "max_output": 48000, "credits": "x0.15",
        "supports_images": True, "supports_reasoning": True,
        "only_reasoning": True, "effort": "medium", "default": True,
        "tags": ["craft"], "promotions": [{"label": "夜间折扣", "color": "#009273"}],
        "tier": {"label": "订阅优先", "hover": "资源紧张"},
    }
    entry = catalog._normalise([roster_row])["fast-model"]
    check("context mapped", entry.get("maxInputTokens") == 300000, str(entry.get("maxInputTokens")))
    check("output mapped", entry.get("maxOutputTokens") == 48000, str(entry.get("maxOutputTokens")))
    check("vision mapped", entry.get("supportsImages") is True, str(entry.get("supportsImages")))
    check("reasoning flag mapped", entry.get("supportsReasoning") is True, "")
    check("only_reasoning mapped", entry.get("onlyReasoning") is True, "")
    check("default mapped", entry.get("isDefault") is True, "")
    check("effort kept", entry.get("effort") == "medium", str(entry.get("effort")))
    check("promotions kept", entry.get("promotions") == roster_row["promotions"], "")
    check("tier kept", entry.get("tier") == roster_row["tier"], "")


def test_normalise_lifts_nested_reasoning_effort() -> None:
    """`models_config.json` nests the tier one level down; the roster does not."""
    nested = {"id": "auto", "maxInputTokens": 168000, "reasoning": {"effort": "high", "summary": "auto"}}
    entry = catalog._normalise([nested])["auto"]
    check("nested effort lifted", entry.get("effort") == "high", str(entry.get("effort")))
    check("context still mapped", entry.get("maxInputTokens") == 168000, "")


def test_normalise_omits_absent_facts_rather_than_storing_none() -> None:
    """Presence means "known"; a stored None would mean "known to be nothing"."""
    bare = {"id": "x", "effort": "", "tier": None, "tags": []}
    entry = catalog._normalise([bare])["x"]
    check("empty effort not stored", "effort" not in entry, str(entry.get("effort")))
    check("null tier not stored", "tier" not in entry, str(entry.get("tier")))
    check("empty tag list still stored", entry.get("tags") == [], str(entry.get("tags")))


def main() -> int:
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
