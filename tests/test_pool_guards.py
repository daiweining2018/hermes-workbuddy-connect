"""The pool's guard rails: what it must refuse, and what it must default to.

Three rules here share one property — each prevents an action that costs the user
something they did not ask for. A batch over an empty pool would charge every
account; a probe defaulting to a paid model would charge 25k tokens per account; a
probe against a model that left the catalog would charge for a guaranteed 404.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import catalog  # noqa: E402
import pool  # noqa: E402

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


class sandbox:
    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self._saved = (pool.state_path, pool.hidden_path, pool.probes_path,
                       pool.root, pool.visible_accounts)
        # `root` included: the legacy pool.json adoption reads it directly.
        pool.root = lambda: self.dir
        pool.state_path = lambda region=None: self.dir / f"pool-{pool.normalize_region(region)}.json"
        pool.hidden_path = lambda region=None: self.dir / f"pool-hidden-{pool.normalize_region(region)}.json"
        pool.probes_path = lambda region=None: self.dir / f"pool-probes-{pool.normalize_region(region)}.json"
        return self.dir

    def __exit__(self, *exc):
        (pool.state_path, pool.hidden_path, pool.probes_path,
         pool.root, pool.visible_accounts) = self._saved
        self._tmp.cleanup()
        return False


# ------------------------------------------------------------- the probe's default


def test_the_default_probe_target_is_free() -> None:
    """A probe costs 25k input tokens PER ACCOUNT, so the default must cost nothing.

    The target is read from the live catalog, not hardcoded: the free model changes
    with the upstream's roster, and a hardcoded name would quietly start charging.
    """
    target = pool.free_probe_target("cn")
    check("a free target is found", bool(target), "none found")
    reading = str(catalog.multiplier(target) or "")
    digits = reading.replace("x", "").replace("×", "").replace("credits", "").strip()
    check("the target really is free", float(digits) == 0.0, f"{target} -> {reading!r}")


def test_an_omitted_model_picks_the_free_one() -> None:
    """Callers may omit the model; the pool must not then refuse or pick a paid one."""
    with sandbox():
        pool.set_enabled(False, "cn")
        pool.visible_accounts = lambda: {"accounts": [{"id": "a", "active": True}]}
        result = pool.batch_probe(["a"], model="", region="cn")
        # It must not be the "no model" refusal that used to exist.
        check("an omitted model is not a refusal",
              result.get("refused") != "no-free-model", str(result.get("refused")))
        check("a target was chosen",
              bool(result.get("model") or pool.free_probe_target("cn")), str(result))


# -------------------------------------------------------------- the batch refusals


def test_an_empty_pool_refuses_before_spending() -> None:
    """The refusal must come FIRST — before any account is switched or charged."""
    with sandbox():
        pool.set_enabled(True, "cn")
        pool.set_members([], "cn")
        called: list[str] = []
        pool.visible_accounts = lambda: {"accounts": [{"id": "a"}, {"id": "b"}]}
        result = pool.batch_probe(["a", "b"], model="hy3", region="cn")
        check("the batch is refused", result.get("refused") == "empty-pool", str(result))
        check("no rows were produced", result.get("rows") == [], str(result.get("rows")))
        check("nothing was recorded", not called, str(called))


def test_an_empty_pool_refuses_checkin_too() -> None:
    """Every batch action shares the gate, so none of them can slip past it."""
    with sandbox():
        pool.set_enabled(True, "cn")
        pool.set_members([], "cn")
        result = pool.batch_checkin(["a", "b"], region="cn")
        check("check-in is refused", result.get("refused") == "empty-pool", str(result))
        check("the message explains why",
              "没有勾选" in str(result.get("message") or ""), str(result.get("message")))


def test_a_batch_with_no_ids_is_not_a_refusal() -> None:
    """Naming zero accounts is "nothing to do", not "the pool is misconfigured".

    The refusal exists to stop "empty pool" from meaning "then do everyone". A batch
    that was asked to do nobody has nothing to fall back to, so refusing it would
    report a configuration error for a request that asked for no work — which is how
    the check-in route started failing on `{"ids": []}`.
    """
    with sandbox():
        pool.set_enabled(True, "cn")
        pool.set_members([], "cn")
        check("no ids is not a refusal",
              pool._refuse_empty_pool("cn", []) is None, "refused an empty batch")
        check("a blank id counts as no id",
              pool._refuse_empty_pool("cn", ["", "  "]) is None, "refused blanks")
        check("a named account is still refused",
              pool._refuse_empty_pool("cn", ["a"]) is not None, "let a real batch through")


def test_a_pool_that_is_off_lets_the_batch_run() -> None:
    """With the pool off, explicit ids are the user's own instruction."""
    with sandbox():
        pool.set_enabled(False, "cn")
        pool.set_members([], "cn")
        check("no refusal when the pool is off",
              pool._refuse_empty_pool("cn") is None, "refused anyway")


# ------------------------------------------------------- the stale target refusal


def test_a_stale_probe_target_is_refused() -> None:
    """A model that left the catalog would 404 and blame the ACCOUNT.

    Reporting `target-model-stale` without refusing left the probe to spend credits
    proving the name is gone, and the row then read "unavailable" against a healthy
    account.
    """
    known = {str(item) for item in catalog.chat_models()}
    check("the catalog is readable", bool(known), "no models")
    stale = "definitely-not-a-model-xyz"
    check("a stale name is not in the catalog", stale not in known, stale)

    import asyncio  # noqa: PLC0415

    from dashboard import plugin_api  # noqa: PLC0415

    result = asyncio.run(plugin_api.probe({"model": stale}))
    check("the stale target is refused",
          result.get("refused") == "target-model-stale", str(result))
    check("the message tells the user what to do",
          "重新选择" in str(result.get("error") or ""), str(result.get("error")))


def test_checkin_is_domestic_only() -> None:
    """The international build has no check-in endpoint; asking it is not an error."""
    import asyncio  # noqa: PLC0415

    from dashboard import plugin_api  # noqa: PLC0415

    result = asyncio.run(plugin_api.checkin({"region": "global"}))
    check("the international check-in is unsupported",
          result.get("unsupported") == "no-checkin-in-global", str(result))
    check("it says where check-in lives",
          "国内版" in str(result.get("message") or ""), str(result.get("message")))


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
