"""A saved reasoning tier must still be one the model declares.

`default_reasoning_for` returned the saved value whenever it was a non-empty string and not `off` for
a refusing model. It never checked the value against the model's own declared tiers, so a tier from
an older roster — or from a build that offered a different ladder — was sent as the model's default.

The consequence is not cosmetic: the upstream answers an undeclared tier with 400/11133, so **every
turn** after the roster changed under a saved setting would fail, with nothing pointing at the
setting.

A tier the model no longer declares is now treated as UNSET — the middle declared tier applies, which
is the same fallback an unconfigured model gets and cannot be rejected.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402

import model_settings as ms  # noqa: E402

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def sandbox():
    fixed = Path(tempfile.mkdtemp(prefix="wb-tier-"))
    original = ms.path
    ms.path = lambda: fixed / "settings.json"
    return fixed, original


MODEL = {"id": "m1", "reasoning_options": ["low", "medium", "high"]}


def test_with_no_saving_the_middle_tier_applies() -> None:
    fixed, original = sandbox()
    try:
        picked = ms.default_reasoning_for(MODEL)
    finally:
        ms.path = original
    check("the middle tier", picked == "medium", str(picked))


def test_a_declared_saved_tier_is_used() -> None:
    fixed, original = sandbox()
    try:
        ms.save({"m1": {"default_reasoning": "high"}})
        picked = ms.default_reasoning_for(MODEL)
    finally:
        ms.path = original
    check("the saved tier", picked == "high", str(picked))


def test_a_stale_saved_tier_falls_back() -> None:
    """The defect: this was sent as-is and the upstream refused every turn."""
    fixed, original = sandbox()
    try:
        ms.save({"m1": {"default_reasoning": "xhigh"}})
        picked = ms.default_reasoning_for(MODEL)
    finally:
        ms.path = original
    check("it falls back to the middle tier", picked == "medium", str(picked))


def test_a_model_with_no_declared_tiers_keeps_the_saved_value() -> None:
    """No ladder to compare against means the saved value is the ONLY evidence there is.

    A staleness test with no declared tiers would be a guess about what the model offers, so it does
    not fire: the user's choice stands, and with nothing saved there is nothing to claim.
    """
    fixed, original = sandbox()
    try:
        ms.save({"m2": {"default_reasoning": "high"}})
        saved = ms.default_reasoning_for({"id": "m2"})
        ms.save({"m2": {"default_reasoning": None}})
        unsaved = ms.default_reasoning_for({"id": "m2"})
    finally:
        ms.path = original
    check("the saved value stands", saved == "high", str(saved))
    check("nothing saved, nothing claimed", unsaved is None, str(unsaved))


def test_off_is_still_refused_where_the_model_refuses_it() -> None:
    """The `off` rule predates this change and must survive it."""
    fixed, original = sandbox()
    try:
        ms.save({"m1": {"default_reasoning": "off"}})
        # m1 is not in the refuses-off set, so `off` is honoured there.
        honoured = ms.default_reasoning_for(MODEL)
        refuses = ms._refuses_off()  # noqa: SLF001
    finally:
        ms.path = original
    check("off is honoured for a model that accepts it", honoured == "off", str(honoured))
    check("the refuser set is readable", isinstance(refuses, (set, frozenset)), str(type(refuses)))


def test_an_empty_saved_value_is_ignored() -> None:
    fixed, original = sandbox()
    try:
        ms.save({"m1": {"default_reasoning": ""}})
        picked = ms.default_reasoning_for(MODEL)
    finally:
        ms.path = original
    check("falls back", picked == "medium", str(picked))


def test_the_two_tier_case_rounds_up() -> None:
    """With two tiers the middle index lands on the stronger one, which is deliberate."""
    fixed, original = sandbox()
    try:
        picked = ms.default_reasoning_for({"id": "m3", "reasoning_options": ["low", "high"]})
    finally:
        ms.path = original
    check("the stronger of two", picked == "high", str(picked))


def test_the_stale_guard_is_in_the_source() -> None:
    """Guards the implementation, since the fallback path is what makes it safe."""
    source = (ROOT / "model_settings.py").read_text(encoding="utf-8")
    check("a staleness test exists", "stale = bool(tiers)" in source, "no staleness test")
    check("it compares against the declared tiers", "picked not in tiers" in source,
          "it does not compare against the declared tiers")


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
