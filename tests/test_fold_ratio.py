"""Fold by cause: a byte ceiling and a token window want different amounts.

A fixed `MAX_DROP = 40` dropped the same count either way. The two refusals are different
measurements:

* a **byte ceiling** is a payload problem, so the body has to come down hard (upstream keeps
  ~10% of the droppable messages);
* a **window overflow** is a token problem, where keeping 60% still leaves room for the answer
  and the next turn.

One number for both either loses context that was fine (over-drop) or retries into the same
refusal (under-drop). The default stays 40 so a caller that does not know the cause behaves as
before.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402
import shim  # noqa: E402

import context_rescue as cr  # noqa: E402

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def conversation(turns: int = 30) -> list[dict]:
    rows = [{"role": "system", "content": "system"}]
    for index in range(turns - 1):
        rows.append({"role": "user" if index % 2 == 0 else "assistant",
                     "content": f"message {index}"})
    return rows


def test_a_byte_refusal_is_recognised() -> None:
    for text in ("request body too large", "byte ceiling exceeded", "payload too large",
                 "request entity too large", "byte limit 8388608"):
        check(f"{text[:24]!r} is bytes", cr.refusal_kind(text) == "bytes", cr.refusal_kind(text))


def test_a_window_refusal_is_recognised() -> None:
    for text in ("maximum context length exceeded", "too many tokens", "prompt is too long",
                 "上下文超出"):
        check(f"{text[:24]!r} is window", cr.refusal_kind(text) == "window", cr.refusal_kind(text))


def test_an_unknown_refusal_defaults_to_window() -> None:
    """The safer guess: keeping 60% loses less than keeping 10%."""
    for text in ("", "something odd happened", None):
        check(f"{text!r} defaults to window", cr.refusal_kind(text) == "window",
              cr.refusal_kind(text))


def test_a_byte_refusal_folds_harder_than_a_window_one() -> None:
    rows = conversation(30)
    by_bytes = cr.plan(rows, target_ratio=cr.KEEP_RATIO_BYTES)
    by_window = cr.plan(rows, target_ratio=cr.KEEP_RATIO_WINDOW)
    check("both planned", bool(by_bytes) and bool(by_window))
    check("bytes drops more", by_bytes["dropped"] > by_window["dropped"],
          f"bytes={by_bytes['dropped']} window={by_window['dropped']}")
    check("window keeps more", by_window["kept"] > by_bytes["kept"],
          f"bytes kept={by_bytes['kept']} window kept={by_window['kept']}")


def test_the_ratio_never_drops_everything() -> None:
    """A ratio that rounds to zero messages would rescue nothing and retry into the same wall."""
    for ratio in (0.0, 0.001, 0.5):
        planned = cr.plan(conversation(4), target_ratio=ratio)
        if planned is None:
            continue
        check(f"ratio {ratio} keeps something", planned["kept"] > 0, str(planned))


def test_an_explicit_drop_still_wins() -> None:
    """`drop=` is the escape hatch for a caller that knows exactly what it wants."""
    planned = cr.plan(conversation(30), drop=3, target_ratio=cr.KEEP_RATIO_BYTES)
    check("the explicit count is used", planned["dropped"] == 3, str(planned["dropped"]))


def test_no_ratio_keeps_the_old_behaviour() -> None:
    """A caller that does not know the cause must behave exactly as before."""
    planned = cr.plan(conversation(60))
    check("the default is MAX_DROP capped by what is droppable",
          planned["dropped"] == min(cr.MAX_DROP, planned["dropped"]), str(planned["dropped"]))
    check("it dropped the full default", planned["dropped"] == cr.MAX_DROP,
          str(planned["dropped"]))


def test_the_shim_passes_the_ratio() -> None:
    """Guards the wiring: a ratio nobody computes is a constant with extra steps."""
    source = (ROOT / "shim.py").read_text(encoding="utf-8")
    check("the shim asks for the ratio", "keep_ratio_for(failure_text)" in source,
          "no ratio at the call site")
    check("it passes it as target_ratio", "target_ratio=" in source, "not passed")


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
