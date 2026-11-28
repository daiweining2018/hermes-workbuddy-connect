"""Does the pool spend the account with the most credits, or just the first id?

Two independent faults made "richest usable account first" false in production while
every symptom looked healthy:

1. **`_credit_rows(refresh=False)` returned `{}`.** The default path — the card, the
   CLI, every read that was not an explicit refresh — started from `payload = None`
   and only ever assigned it inside the `refresh=True` branch. `credit_balances`
   caches internally, so the call was never needed to be conditional. The result was
   `live_remaining=None` on every row, the credit key sorted nothing, and the pool
   fell back to account-id order.

2. **Routing never asked for credits at all.** `rotation.candidates()` read
   `pool.visible_accounts()`, which forwarded raw `upstream.accounts_view()` rows —
   and that projection publishes only the credential store (id/name/token), never a
   balance. So requests drained the alphabetically-first account while the panel,
   which built its own balances, showed a completely different "serving" account.

Both are silent: no error, no warning, a plausible-looking order. These tests drive
the real chain (credit_balances → annotate/visible_accounts → rotation.candidates)
and assert that the answer is driven by credits, not by id collation.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pool  # noqa: E402
import rotation  # noqa: E402
import upstream  # noqa: E402

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


class sandbox:
    """Swap the pool's state/ledger seams for the duration of one assertion."""

    def __enter__(self):
        self._saved = (pool._credit_rows, pool._all_rows, pool.state,
                       pool.manual_order, pool.hidden_ids)
        return self

    def __exit__(self, *exc):
        (pool._credit_rows, pool._all_rows, pool.state,
         pool.manual_order, pool.hidden_ids) = self._saved
        return False


# ---------------------------------------------------------- fault 1: the default path


def test_the_default_path_still_reads_the_ledger() -> None:
    """`refresh=False` must return the balances, not an empty dict.

    `credit_balances` owns the cache; skipping the call here just lost the data.
    """
    seen: list[bool] = []
    original = upstream.credit_balances

    def fake(refresh: bool = False):
        seen.append(refresh)
        return {"ok": True, "accounts": [
            {"id": "a", "live_remaining": 10.0, "nearest_expiry_at": time.time() + 86400},
        ]}

    upstream.credit_balances = fake
    try:
        rows = pool._credit_rows()
        check("a call happens even without refresh", seen == [False], str(seen))
        check("the balances arrive", set(rows) == {"a"}, str(rows))
        check("the amount survives", rows["a"]["live_remaining"] == 10.0, str(rows))
    finally:
        upstream.credit_balances = original


def test_a_broken_ledger_does_not_break_the_pool() -> None:
    """An unreadable ledger degrades to no credits, never to an exception."""
    original = upstream.credit_balances

    def explode(refresh: bool = False):
        raise RuntimeError("billing is down")

    upstream.credit_balances = explode
    try:
        check("it answers empty", pool._credit_rows() == {}, "not empty")
    finally:
        upstream.credit_balances = original


# ------------------------------------------------ fault 2: routing must see credits


def _stub_pool(balances: dict[str, dict]) -> None:
    """One region, all accounts members, no manual order, no probes."""
    pool._credit_rows = lambda refresh=False: balances
    pool._all_rows = lambda: ({"ok": True}, [{"id": k, "active": True} for k in balances])
    pool.state = lambda region=None: {
        "enabled": True, "members": list(balances), "order": "available",
        "orderAccountIds": [], "selected": "",
    }
    pool.manual_order = lambda region=None: []
    pool.hidden_ids = lambda: []


def test_visible_accounts_carries_the_balance() -> None:
    """The routing entry point must annotate; the raw view publishes no balance."""
    balances = {
        "aaa_poor": {"ok": True, "live_remaining": 10.0,
                    "nearest_expiry_at": time.time() + 90 * 86400},
        "zzz_rich": {"ok": True, "live_remaining": 9000.0,
                    "nearest_expiry_at": time.time() + 90 * 86400},
    }
    with sandbox():
        _stub_pool(balances)
        rows = pool.visible_accounts().get("accounts") or []
        by_id = {row["id"]: row for row in rows}
        check("both accounts are visible", len(rows) == 2, str(len(rows)))
        check("the poor one knows its balance",
              by_id["aaa_poor"].get("live_remaining") == 10.0, str(by_id["aaa_poor"]))
        check("the rich one knows its balance",
              by_id["zzz_rich"].get("live_remaining") == 9000.0, str(by_id["zzz_rich"]))
        check("the deadline is published for ranking",
              isinstance(by_id["zzz_rich"].get("nearest_expiry_at"), float),
              str(by_id["zzz_rich"].get("nearest_expiry_at")))


def test_routing_picks_the_richest_not_the_first_id() -> None:
    """The regression that mattered: credits must outrank id collation."""
    balances = {
        "aaa_poor": {"ok": True, "live_remaining": 10.0,
                    "nearest_expiry_at": time.time() + 90 * 86400},
        "zzz_rich": {"ok": True, "live_remaining": 9000.0,
                    "nearest_expiry_at": time.time() + 90 * 86400},
    }
    with sandbox():
        _stub_pool(balances)
        order = rotation.order(region="cn")
        check("the rich account serves first", order[:1] == ["zzz_rich"], str(order))


def test_routing_and_the_panel_agree() -> None:
    """Two surfaces, one order — the comment promised it; this proves it."""
    balances = {
        "acct_c": {"ok": True, "live_remaining": 500.0,
                  "nearest_expiry_at": time.time() + 90 * 86400},
        "acct_a": {"ok": True, "live_remaining": 3000.0,
                  "nearest_expiry_at": time.time() + 90 * 86400},
        "acct_b": {"ok": True, "live_remaining": 1200.0,
                  "nearest_expiry_at": time.time() + 90 * 86400},
    }
    with sandbox():
        _stub_pool(balances)
        routed = rotation.order(region="cn")
        panel = [row["id"] for row in pool.summary(region="cn")["accounts"]]
        check("the routes and the card list the same accounts",
              routed == panel, f"routed={routed} panel={panel}")
        check("and both are richest-first",
              routed == ["acct_a", "acct_b", "acct_c"], str(routed))


def test_an_account_with_no_ledger_entry_still_ranks() -> None:
    """A missing balance must not crash or silently drop the account."""
    balances = {"known": {"ok": True, "live_remaining": 100.0,
                          "nearest_expiry_at": time.time() + 90 * 86400}}
    with sandbox():
        pool._credit_rows = lambda refresh=False: balances
        pool._all_rows = lambda: ({"ok": True}, [{"id": "known", "active": True},
                                                 {"id": "unknown", "active": True}])
        pool.state = lambda region=None: {
            "enabled": True, "members": ["known", "unknown"], "order": "available",
            "orderAccountIds": [], "selected": "",
        }
        pool.manual_order = lambda region=None: []
        pool.hidden_ids = lambda: []
        rows = pool.visible_accounts().get("accounts") or []
        check("both survive annotation", len(rows) == 2, str([r["id"] for r in rows]))
        by_id = {row["id"]: row for row in rows}
        check("the unmeasured one has no invented balance",
              by_id["unknown"].get("live_remaining") is None,
              str(by_id["unknown"].get("live_remaining")))
        check("the measured one keeps its own",
              by_id["known"].get("live_remaining") == 100.0,
              str(by_id["known"].get("live_remaining")))


def test_the_expiry_rule_still_wins_over_the_balance() -> None:
    """Rich but safe must lose to small but expiring — the older rule, intact."""
    soon = time.time() + 3600
    far = time.time() + 90 * 86400
    balances = {
        "acct_safe": {"ok": True, "live_remaining": 9000.0, "nearest_expiry_at": far,
                      "package_rows": [{"remaining": 9000.0, "expires_at": far}]},
        "acct_dying": {"ok": True, "live_remaining": 50.0, "nearest_expiry_at": soon,
                       "package_rows": [{"remaining": 50.0, "expires_at": soon}]},
    }
    with sandbox():
        _stub_pool(balances)
        order = rotation.order(region="cn")
        check("the expiring account still serves", order[:1] == ["acct_dying"], str(order))


# ------------------------------------------- rule 3: only a FRESH reading may vote


def test_a_stale_balance_does_not_get_to_rank() -> None:
    """The rule upstream states and nothing here enforced.

    "积分只在有新鲜读数时参与（… 10 分钟内有效）". Before this, `CREDIT_READING_TTL_SECONDS`
    was declared and never read, so an hour-old number still decided where money was
    spent — the failure mode being an account somebody else had already drained. A
    stale row must fall back to the ordinary non-credit keys, not win on a memory.
    """
    far = time.time() + 90 * 86400
    stale = time.time() - 2 * pool.CREDIT_READING_TTL_SECONDS
    rows = [
        # Alphabetically first AND stale-rich: if the stale number voted it wins.
        {"id": "aaa_stale_rich", "live_remaining": 9000.0, "nearest_expiry_at": far,
         "credits_read_at": stale},
        {"id": "zzz_fresh_poor", "live_remaining": 40.0, "nearest_expiry_at": far,
         "credits_read_at": time.time()},
    ]
    ordered = pool.rank(rows)
    check("a stale reading does not take the front",
          [row["id"] for row in ordered][:1] == ["zzz_fresh_poor"],
          str([row["id"] for row in ordered]))
    check("the stale row keeps its own number for display",
          ordered[1]["live_remaining"] == 9000.0, str(ordered[1].get("live_remaining")))


def test_a_fresh_reading_still_ranks_normally() -> None:
    """The gate must not disable the rule it guards."""
    far = time.time() + 90 * 86400
    rows = [
        {"id": "aaa_poor", "live_remaining": 10.0, "nearest_expiry_at": far,
         "credits_read_at": time.time()},
        {"id": "zzz_rich", "live_remaining": 9000.0, "nearest_expiry_at": far,
         "credits_read_at": time.time() - 60},
    ]
    ordered = pool.rank(rows)
    check("a reading one minute old is still evidence",
          ordered[0]["id"] == "zzz_rich", str([row["id"] for row in ordered]))


def test_an_unstamped_row_is_not_treated_as_stale() -> None:
    """A hand-built row (a fixture, a caller's own list) must still rank.

    Refusing unstamped rows would silently re-disable the credit key for every caller
    that does not go through `_annotate` — which is the id-collation bug all over again,
    wearing a freshness argument.
    """
    far = time.time() + 90 * 86400
    rows = [
        {"id": "aaa_poor", "live_remaining": 10.0, "nearest_expiry_at": far},
        {"id": "zzz_rich", "live_remaining": 9000.0, "nearest_expiry_at": far},
    ]
    ordered = pool.rank(rows)
    check("the unstamped row still votes", ordered[0]["id"] == "zzz_rich",
          str([row["id"] for row in ordered]))


def test_the_annotation_stamps_the_reading() -> None:
    """Without the stamp the whole rule is unenforceable, so it is asserted directly."""
    balances = {"acct": {"ok": True, "live_remaining": 12.0,
                         "nearest_expiry_at": time.time() + 90 * 86400,
                         "at": time.time() - 30}}
    with sandbox():
        _stub_pool(balances)
        rows = pool.visible_accounts().get("accounts") or []
        check("one row back", len(rows) == 1, str(rows))
        check("the reading carries its own timestamp",
              isinstance(rows[0].get("credits_read_at"), float),
              str(rows[0].get("credits_read_at")))
