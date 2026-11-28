"""Wiring tests: fields the backend publishes must be reached, keys must exist.

Both checks exist because three defects this session were all "the two sides
disagree": `/device` had no route, `accountCredits` was read but rendered as a
number, `checkinSupported` was published and never read. None was visible in a
rendered screenshot or a single-sided test.

The locale test walks the USAGE side. `undefined` is a valid text node, so a
missing key renders silently — exactly how `streakNext` would have shipped.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))
import status_fields  # noqa: E402


CARD = ROOT / "desktop" / "ui" / "card.js"
PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


#: Fields that legitimately have no reader in the card, with the reason. Anything
#: not listed here and not mentioned by the card is treated as a broken wire.
ALLOWED_UNWIRED = {
    # Consumed by the CLI or another panel, not the card.
    "memberNames", "orderAccountIds", "orderMode", "probeInputTokens",
    "staleTargetModelId", "targetModelSource", "staleTestModelId",
    "testModelId", "testModelSource", "autoCheckinToday", "checkinSupported",
    # Prose that the card shows only when the browser tab is the surface.
    "claimButtonText", "isStreakDay",
    # Per-model metadata used by the models tab via a different accessor.
    "promos", "nativeContextWindow", "contextWindow", "maxTokens",
    "creditMultiplier", "elapsedMs", "samples", "timeToFirstTokenMs",
    "cycleRefreshMs", "accountId", "domain",
    # The models tab reads `poolModels` through `models` instead.
    "poolModels",
    # Rendered by the check-in column through `excludedBy` + `canCheckin`.
    "canCheckin",
}


def test_every_published_field_is_reached_or_explained() -> None:
    """A new composer field with no reader must not slip in unnoticed."""
    card = CARD.read_text(encoding="utf-8")
    blocks = {
        "compose": status_fields.compose(),
        "pool_block": status_fields.pool_block(),
        "pool_account_block": status_fields.pool_account_block({"id": "x"}),
        "checkin_block": status_fields.checkin_block({}),
        "credits_block": status_fields.credits_block({}),
        "model_block": status_fields.model_block({"id": "m"}),
        "tps_block": status_fields.tps_block(),
        "recovery_block": status_fields.recovery_block(),
    }

    unwired = []
    for block, payload in blocks.items():
        if not isinstance(payload, dict):
            continue
        for key in payload:
            if key in ALLOWED_UNWIRED:
                continue
            if key not in card:
                unwired.append(f"{block}.{key}")
    check("no unexplained unwired field", not unwired, ", ".join(sorted(unwired)))


def test_every_locale_key_used_exists_in_both_dictionaries() -> None:
    """The usage side, not the definition side — a missing key renders `undefined`."""
    text = CARD.read_text(encoding="utf-8")

    def keys_between(start_marker: str) -> set[str]:
        start = text.find(start_marker)
        assert start >= 0, start_marker
        end = text.find("\n  },", start)
        return set(re.findall(r"^\s{4}([A-Za-z][A-Za-z0-9_]*):", text[start:end], re.M))

    zh = keys_between("zh: {")
    en = keys_between("en: {")
    used = set(re.findall(r"\bt\.([A-Za-z][A-Za-z0-9_]*)", text))

    check("zh has no missing key", not (used - zh), ", ".join(sorted(used - zh)))
    check("en has no missing key", not (used - en), ", ".join(sorted(used - en)))
    # The two dictionaries must stay the same size, or one language silently
    # borrows the other's fallback.
    check("dictionaries are the same size", len(zh) == len(en), f"zh={len(zh)} en={len(en)}")


def test_streak_tier_is_surfaced() -> None:
    """The next tier and its credit are the reason a streak is worth keeping."""
    block = status_fields.checkin_block({
        "today_checked_in": True, "streak_days": 33, "next_streak_day": 60,
        "streak_bonus_credit": 600,
    })
    check("next tier published", block.get("nextStreakDay") == 60, str(block))
    check("bonus published", block.get("streakBonusCredit") == 600, str(block))
    card = CARD.read_text(encoding="utf-8")
    check("card reads the next tier", "checkin.nextStreakDay" in card)
    check("card reads the bonus", "checkin.streakBonusCredit" in card)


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
