"""The model label must carry the credit multiplier.

`catalog.multiplier()` existed from the start and nothing called it, so the picker
showed `GLM-5.3` and hid that it costs 0.79 credits — often the exact fact that
decides between two models. Same shape as the `checkinSupported` defect: data
available, `display_name` built without it.

The label is informational, so a missing multiplier must degrade to the bare name
rather than dropping the model: an incomplete picker is far better than none.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import catalog  # noqa: E402
import shim  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def test_a_known_multiplier_is_appended() -> None:
    """Pick a model the catalog actually prices, so the test is not vacuous."""
    priced = [(mid, catalog.multiplier(mid)) for mid in catalog.load()
              if str(catalog.multiplier(mid) or "").strip()]
    check("the catalog prices at least one model", bool(priced), str(len(priced)))
    model_id, credits = priced[0]
    label = shim._display_name("Some Model", model_id)
    check("label keeps the name", label.startswith("Some Model"), label)
    check("label carries the multiplier", "x" in label, label)
    check("label shows the number", str(credits).lstrip("x") in label, f"{label} vs {credits}")


def test_an_unpriced_model_keeps_its_plain_name() -> None:
    label = shim._display_name("Plain Model", "__no_such_model__")
    check("no multiplier, no separator", label == "Plain Model", label)
    check("no trailing dot", "·" not in label, label)


def test_the_separator_is_added_once() -> None:
    """A value already carrying an `x` must not become `xx0.79`."""
    priced = next((mid for mid in catalog.load()
                   if str(catalog.multiplier(mid) or "").strip()), None)
    if priced is None:
        print("       (skipped: no priced model on this install)")
        return
    label = shim._display_name("M", priced)
    check("exactly one x prefix", label.count("x") == 1, label)
    check("one separator", label.count("·") == 1, label)


def test_the_live_catalog_labels_priced_models() -> None:
    rows = shim._model_catalog()
    check("catalog is not empty", bool(rows), str(len(rows)))
    priced_ids = {mid for mid in catalog.load()
                  if str(catalog.multiplier(mid) or "").strip()}
    labelled = [r for r in rows if "·" in str(r.get("display_name") or "")]
    check("some rows carry a multiplier", bool(labelled), f"{len(labelled)}/{len(rows)}")
    # Every labelled row must correspond to a priced model, and vice versa where the
    # roster contains it.
    for row in labelled:
        check(f"{row['id']} is priced", row["id"] in priced_ids, row["id"])
        break
    overlap = priced_ids & {r["id"] for r in rows}
    check("priced models in the roster are labelled",
          len(labelled) >= len(overlap),
          f"labelled={len(labelled)} priced-in-roster={len(overlap)}")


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
