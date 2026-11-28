"""A deployment suffix is not a different model — but an unknown suffix still is.

The module's rule is "exact match, never by prefix", and that rule is right: a prefix guess would
claim `hy4-preview` reads images because `hy4` does. What the rule cost was coverage, because the
roster names deployment variants with a suffix the table does not carry.

`table_key_for` tries the exact id, then the id with ONE **known** suffix removed. The suffix list is
explicit rather than "strip the last dash-segment", because the latter turns `deepseek-v4.1-flash`
into `deepseek-v4.1` — a different real model — and would silently mis-key it.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import native_modality as nm  # noqa: E402

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def test_an_exact_key_is_returned_as_is() -> None:
    for key in nm.NATIVE_MODALITY_BY_MODEL_ID:
        check(f"{key} is exact", nm.table_key_for(key) == key, nm.table_key_for(key))


def test_a_known_suffix_is_stripped() -> None:
    """Only when the base is actually in the table."""
    base = next(iter(nm.NATIVE_MODALITY_BY_MODEL_ID))
    for suffix in nm.DEPLOYMENT_SUFFIXES:
        check(f"{base}{suffix} resolves", nm.table_key_for(f"{base}{suffix}") == base,
              nm.table_key_for(f"{base}{suffix}"))


def test_an_unknown_suffix_is_not_stripped() -> None:
    """The exact-match rule survives where it matters: a variant we cannot name stays unknown."""
    base = next(iter(nm.NATIVE_MODALITY_BY_MODEL_ID))
    check("an unknown suffix stays unresolved",
          nm.table_key_for(f"{base}-whatever") == f"{base}-whatever",
          nm.table_key_for(f"{base}-whatever"))


def test_the_suffix_strip_does_not_mis_key_a_real_model() -> None:
    """`deepseek-v4.1-flash` must not become `deepseek-v4.1`."""
    if "deepseek-v4.1-flash" in nm.NATIVE_MODALITY_BY_MODEL_ID:
        check("flash keeps its key",
              nm.table_key_for("deepseek-v4.1-flash") == "deepseek-v4.1-flash",
              nm.table_key_for("deepseek-v4.1-flash"))


def test_the_kind_lookup_uses_it() -> None:
    base = next((k for k, v in nm.NATIVE_MODALITY_BY_MODEL_ID.items() if v == "multimodal"), None)
    if base is None:
        check("no multimodal key to test", True)
        return
    check("bare id resolves", nm.native_modality_of(base) == "multimodal",
          nm.native_modality_of(base))
    check("suffixed id resolves too", nm.native_modality_of(f"{base}-volc") == "multimodal",
          nm.native_modality_of(f"{base}-volc"))


def test_an_unknown_model_is_still_unknown() -> None:
    check("unknown id", nm.native_modality_of("totally-made-up") == "unknown",
          nm.native_modality_of("totally-made-up"))
    check("empty id", nm.native_modality_of("") == "unknown", nm.native_modality_of(""))


def test_the_suffix_list_is_explicit() -> None:
    """Guards the design: a generic last-segment strip would mis-key real models."""
    check("the list exists", isinstance(nm.DEPLOYMENT_SUFFIXES, tuple),
          str(type(nm.DEPLOYMENT_SUFFIXES)))
    check("every suffix starts with a dash",
          all(s.startswith("-") for s in nm.DEPLOYMENT_SUFFIXES),
          str(nm.DEPLOYMENT_SUFFIXES))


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
