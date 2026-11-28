"""The four divergences found by reading README.en.md against this build.

Each test names the README statement it pins, so a future edit that quietly
reintroduces the old behaviour fails with the reason, not just a boolean.
"""

from __future__ import annotations

import pytest

import model_settings
import native_modality
import shim
import upstream


# --------------------------------------------------------------- vision table
def test_vision_verified_is_derived_from_the_reviewed_table() -> None:
    """The two tables must be one table.

    README: "**image input is decided by a verified table** ... The table carries
    two evidence tiers". `native_modality.py` is that table; `model_settings`
    carried a 3-entry copy, which marked all 16 offered CN models `vision=False`.
    """
    expected = frozenset(
        model_id
        for model_id, modality in native_modality.NATIVE_MODALITY_BY_MODEL_ID.items()
        if modality == "multimodal"
    )
    assert model_settings.VISION_VERIFIED == expected
    assert len(expected) > 3, "the derived set must be the full table, not the old 3"


def test_native_multimodal_models_are_pre_checked_and_text_models_are_not() -> None:
    """README: "pre-checks only models the table records as natively multimodal,
    leaves documented text-only models unchecked, and treats any id without a
    source as unverified and unchecked rather than guessing"."""
    summary = model_settings.summary(region="cn")
    models = summary["models"]

    checked = {mid for mid, row in models.items() if row.get("vision")}
    assert checked, "no model is pre-checked at all — the table is not wired up"

    for model_id in checked:
        assert native_modality.native_modality_of(model_id) == "multimodal", model_id

    for model_id, row in models.items():
        modality = native_modality.native_modality_of(model_id)
        if modality == "text":
            assert row.get("vision") is False, f"{model_id} is text-only but pre-checked"
        if modality == "unknown":
            assert row.get("vision") is False, f"{model_id} has no source but was guessed"


# ------------------------------------------------------------- config fallback
def test_global_config_reads_its_own_host_not_the_cn_one(monkeypatch) -> None:
    """The two regions do not share a host.

    A global token answers 401 on the CN host set, and vice versa; reading the
    CN hosts for the global region reports "no models" for an account that has
    plenty of them.
    """
    assert upstream._config_hosts("global") == (upstream.GLOBAL_BASE,)
    assert upstream._config_hosts("cn") == upstream.CONFIG_HOSTS
    assert upstream.GLOBAL_BASE not in upstream.CONFIG_HOSTS


def test_a_codebuddy_brand_account_reads_the_codebuddy_host(monkeypatch) -> None:
    """README: the international product has two brand domains, and tokens are
    not interchangeable across them."""
    monkeypatch.setattr(
        upstream, "credential_for_region", lambda region: {"domain": "codebuddy.ai", "token": "t"}
    )
    assert upstream._config_hosts("global") == ("https://www.codebuddy.ai",)


def test_cn_falls_back_to_the_legacy_catalog_when_config_is_unreadable(monkeypatch) -> None:
    """README: "If CN cannot read `/v3/config`, it falls back to the legacy
    `/v2/enterprises/personal/models` ... so that path is used only while
    degraded." Without it the failure mode is a silently empty picker.
    """
    monkeypatch.setattr(upstream, "credential_for_region", lambda region: {"token": "t"})
    monkeypatch.setattr(upstream, "_base_headers", lambda credential: {})
    monkeypatch.setattr(upstream, "_request", lambda url, headers, **kw: (500, ""))
    monkeypatch.setattr(
        upstream,
        "_legacy_cn_models",
        lambda credential: {"models": [{"id": "hy4std", "maxInputTokens": 1, "maxOutputTokens": 1}]},
    )
    # The cache is process-global: a fake document left behind here is read by
    # every later test in the same run (it made the live-roster test see an
    # `agents`-less document and report "cli roster is empty"). Put the previous
    # entry back, whatever it was.
    previous = upstream._config_cache.get("cn")
    upstream._config_cache.pop("cn", None)
    try:
        result = upstream.config_document(refresh=True, region="cn")
    finally:
        upstream._config_cache.pop("cn", None)
        if previous is not None:
            upstream._config_cache["cn"] = previous

    assert result["ok"] is True
    assert result.get("degraded") is True
    assert result["data"]["models"][0]["id"] == "hy4std"


def test_the_degraded_catalog_is_never_claimed_for_the_global_region(monkeypatch) -> None:
    """The global gateways do not publish the legacy path, so probing it there
    would be a guaranteed 404 dressed up as a fallback."""
    monkeypatch.setattr(upstream, "credential_for_region", lambda region: {"token": "t"})
    monkeypatch.setattr(upstream, "_base_headers", lambda credential: {})
    monkeypatch.setattr(upstream, "_request", lambda url, headers, **kw: (404, ""))
    monkeypatch.setattr(
        upstream, "_legacy_cn_models", lambda credential: pytest.fail("global must not probe legacy")
    )
    previous = upstream._config_cache.get("global")
    upstream._config_cache.pop("global", None)
    try:
        result = upstream.config_document(refresh=True, region="global")
    finally:
        upstream._config_cache.pop("global", None)
        if previous is not None:
            upstream._config_cache["global"] = previous

    assert result["ok"] is False


# ----------------------------------------------------------------- disabled rows
def test_a_disabled_row_never_enters_the_roster(monkeypatch) -> None:
    """README: `parseUpstreamModel` reads `disabled` FIRST and returns nothing.

    `wb-lite` is the live example. It declares no window either, so the
    zero-window rule hides it today — but that is a coincidence, and the day a
    disabled row declares a window it would silently return to the picker.
    """
    document = {
        "models": [
            {"id": "keep-me", "maxInputTokens": 1000, "maxOutputTokens": 100, "credits": "0.5"},
            # A window IS declared here: only the `disabled` flag may remove it.
            {"id": "disabled-one", "maxInputTokens": 1000, "maxOutputTokens": 100,
             "credits": "0.5", "disabled": True},
        ],
    }
    monkeypatch.setattr(upstream, "config_document", lambda **kw: {"ok": True, "data": document})
    monkeypatch.setattr(upstream, "_cli_roster_ids", lambda data: ["keep-me", "disabled-one"])
    monkeypatch.setattr(upstream, "promotions", lambda **kw: [])
    # `roster()` appends every enabled-but-now-absent id from the snapshot
    # (`keepIds`). This test is about the disabled ROW, so the snapshot must be
    # empty — otherwise the real ~/.workbuddy2api file adds 16 rows and the
    # assertion measures the snapshot instead of the rule.
    monkeypatch.setattr(upstream, "_kept_rows", lambda seen: [])

    ids = [row["id"] for row in upstream.roster(region="cn")["models"]]
    assert ids == ["keep-me"], ids


# ------------------------------------------------------------- signed thinking
def _assistant(blocks: list[dict]) -> dict:
    return {"role": "assistant", "content": blocks}


def test_unsigned_reasoning_is_dropped() -> None:
    """The flattening path: another model's thinking arrives unsigned, so it can
    never be replayed as reasoning — only its prose reaches the wire, and that is
    what the gateway refuses with 11128."""
    body = {"messages": [
        {"role": "user", "content": "hi"},
        _assistant([
            {"type": "thinking", "thinking": "foreign working notes"},
            {"type": "text", "text": "the answer"},
        ]),
        {"role": "user", "content": "again"},
    ]}
    changed = shim.strip_historical_thinking(body)
    assert changed == 1
    assert body["messages"][1]["content"] == [{"type": "text", "text": "the answer"}]


def test_signed_reasoning_is_kept() -> None:
    """Signed thinking is this adapter's OWN output. Dropping it throws away the
    model's train of thought and widens the content bucket, which is how a
    session's token count moved without the history changing."""
    signed = {"type": "thinking", "thinking": "my own notes", "signature": "sig-abc"}
    body = {"messages": [
        {"role": "user", "content": "hi"},
        _assistant([signed, {"type": "text", "text": "the answer"}]),
        {"role": "user", "content": "again"},
    ]}
    changed = shim.strip_historical_thinking(body)
    assert changed == 0
    assert signed in body["messages"][1]["content"]


def test_a_bare_reasoning_content_key_is_dropped_regardless_of_position() -> None:
    """A bare string carries no signature to check, so it is always the flattened
    shape. Position is not part of the test."""
    body = {"messages": [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "reasoning_content": "thought", "content": "answer"},
    ]}
    assert shim.strip_historical_thinking(body) == 1
    assert "reasoning_content" not in body["messages"][1]
    assert body["messages"][1]["content"] == "answer"
