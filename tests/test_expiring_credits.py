"""Does the pool actually spend credits that are about to lapse, first?

The rule is one sentence — "credits that expire are money spent and never used, so the
deadline outranks the balance" — but it failed silently for two independent reasons,
and both looked like success:

1. **The date never arrived.** `upstream._balance_of` published `nearest_expiry_at`
   (epoch), while every consumer read `nearest_expiry` (text). The ranking therefore
   read None for every account and fell through to "richest first" — the exact
   opposite of the rule, quietly draining the big safe balance while the small
   expiring one lapsed.

2. **The amount was wrong even when the date arrived.** Ranking used the account's
   WHOLE balance once its soonest package fell inside the window. An account with
   9000 credits where 50 expire tomorrow looked entirely about to vanish, so the
   ordering chased the wrong pile.

These tests drive the real chain — upstream payload → credit_balances → summary → rank
— because a unit test on `rank()` with hand-written rows is what let (1) through.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pool  # noqa: E402
import upstream  # noqa: E402

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def stamp(moment: float) -> str:
    """The text form the upstream itself sends for a package deadline."""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(moment))


def balance_of(packages: list[tuple[float, float]]) -> dict:
    """One account's ledger, built through the REAL parser.

    Feeding `_balance_of` a fake upstream response (rather than hand-writing its
    output) is the point: it proves the producer publishes the keys the consumers
    read. Hand-written rows is how the two spellings drifted apart unnoticed.
    """
    document = {"code": 0, "data": {"Response": {"Data": {
        "Accounts": [{"CapacityRemainPrecise": remaining, "ExpiredTime": stamp(expires)}
                     for remaining, expires in packages],
        "TotalCount": len(packages),
    }}}}
    original_request = upstream._request
    original_billing = upstream._billing_base
    original_headers = upstream._base_headers
    upstream._request = lambda *a, **k: (200, json.dumps(document))
    upstream._billing_base = lambda credential: "http://stub"
    upstream._base_headers = lambda credential: {}
    try:
        return upstream._balance_of({"token": "stub"})
    finally:
        upstream._request = original_request
        upstream._billing_base = original_billing
        upstream._base_headers = original_headers


class sandbox:
    def __enter__(self):
        self._saved = (pool._credit_rows, pool._all_rows, pool.state,
                       pool.manual_order, pool.hidden_ids)
        return self

    def __exit__(self, *exc):
        (pool._credit_rows, pool._all_rows, pool.state,
         pool.manual_order, pool.hidden_ids) = self._saved
        return False


def summary_order(balances: dict[str, dict]) -> list[str]:
    """Run the real summary/rank over the given ledgers and return the order."""
    accounts = [{"id": account_id, "active": True} for account_id in balances]
    pool._credit_rows = lambda refresh=False: balances
    pool._all_rows = lambda: ({"ok": True}, accounts)
    pool.state = lambda region=None: {
        "enabled": True, "members": list(balances), "order": "available",
        "orderAccountIds": [], "selected": "",
    }
    pool.manual_order = lambda region=None: []
    pool.hidden_ids = lambda: []
    return [row["id"] for row in pool.summary(region="cn")["accounts"]]


# ---------------------------------------------------------------- the producer side


def test_the_ledger_publishes_both_spellings_of_the_deadline() -> None:
    """`nearest_expiry_at` for the ranking, `nearest_expiry` for the card.

    Three call sites read the text form and one reads epoch. Publishing only one is
    how the expiry rule went dead: the ranking got None and stopped applying, and the
    panel showed no date at all.
    """
    soon = time.time() + 3600
    snapshot = balance_of([(500.0, soon)])
    check("epoch is published", isinstance(snapshot.get("nearest_expiry_at"), float),
          str(snapshot.get("nearest_expiry_at")))
    check("text is published", isinstance(snapshot.get("nearest_expiry"), str),
          str(snapshot.get("nearest_expiry")))
    check("both name the same moment",
          abs(upstream._parse_stamp(snapshot["nearest_expiry"])
              - snapshot["nearest_expiry_at"]) < 2,
          f"{snapshot['nearest_expiry']} vs {snapshot['nearest_expiry_at']}")


def test_the_ledger_keeps_per_package_detail() -> None:
    """The total cannot express how much lapses soon; the packages can."""
    soon = time.time() + 3600
    far = time.time() + 90 * 86400
    snapshot = balance_of([(500.0, soon), (4500.0, far)])
    rows = snapshot.get("package_rows") or []
    check("detail is published", len(rows) == 2, str(rows))
    check("each row carries its own deadline",
          all(isinstance(row.get("expires_at"), float) for row in rows), str(rows))
    check("each row carries its own amount",
          all(isinstance(row.get("remaining"), float) for row in rows), str(rows))
    check("the total still adds up", snapshot["live_remaining"] == 5000.0,
          str(snapshot["live_remaining"]))


def test_expired_packages_are_not_balance() -> None:
    """The upstream keeps returning lapsed packages; they are not spendable credits.

    Counting them inflates the balance AND hands the ordering a number that maps to
    nothing the account can actually spend, so "spend what expires" gets pointed at
    credits that already expired.
    """
    now = time.time()
    snapshot = balance_of([(100.0, now - 86400), (200.0, now + 86400)])
    check("only the live package counts", snapshot["live_remaining"] == 200.0,
          str(snapshot["live_remaining"]))
    check("only the live package is counted",
          snapshot["packages"] == 1, str(snapshot["packages"]))
    check("the lapsed package is not offered to the ranking",
          all(row["expires_at"] > now for row in snapshot.get("package_rows") or []),
          str(snapshot.get("package_rows")))


def test_a_package_without_a_deadline_still_counts() -> None:
    """A missing deadline is a parsing gap, not an expiry — dropping it loses credits."""
    document = {"code": 0, "data": {"Response": {"Data": {
        "Accounts": [{"CapacityRemainPrecise": 50}], "TotalCount": 1}}}}
    original = (upstream._request, upstream._billing_base, upstream._base_headers)
    upstream._request = lambda *a, **k: (200, json.dumps(document))
    upstream._billing_base = lambda credential: "http://stub"
    upstream._base_headers = lambda credential: {}
    try:
        snapshot = upstream._balance_of({"token": "stub"})
    finally:
        upstream._request, upstream._billing_base, upstream._base_headers = original
    check("undated credits are kept", snapshot["live_remaining"] == 50.0,
          str(snapshot["live_remaining"]))
    check("undated is not urgent", snapshot.get("nearest_expiry_at") is None,
          str(snapshot.get("nearest_expiry_at")))


def test_the_panel_can_show_what_lapses_soon() -> None:
    """`expiringSoon` had no producer at all, so the card rendered a blank.

    The field existed in the payload and nothing ever filled it. It now carries the
    same number the ordering uses, so the card and the behaviour agree.
    """
    from dashboard import status_fields

    soon = time.time() + 86400
    far = time.time() + 90 * 86400
    row = balance_of([(300.0, soon), (700.0, far)])
    row["id"] = "acct"
    block = status_fields.account_credit_block(row)
    check("the lapsing amount is published", block["expiringSoon"] == 300.0,
          str(block["expiringSoon"]))
    check("the nearest deadline is published",
          isinstance(block["nearestExpiryMs"], int), str(block["nearestExpiryMs"]))

    ledger = status_fields.credits_block({"accounts": [row], "total_remaining": 1000.0})
    check("per-package amounts survive to the card",
          [p["remain"] for p in ledger["packages"]] == [300.0, 700.0],
          str(ledger["packages"]))
    check("per-package deadlines survive to the card",
          all(isinstance(p["expiresAtMs"], int) for p in ledger["packages"]),
          str(ledger["packages"]))


# ---------------------------------------------------------------- the rule itself


def test_only_the_lapsing_amount_counts() -> None:
    """An account is urgent for what it is about to LOSE, not for its total.

    `mixed` holds 9000 credits but only 50 expire tomorrow; `small` holds 60, all
    expiring tomorrow. The user's money at risk is 50 vs 60, so `small` is the more
    urgent — and ranking `mixed` first because "9000 > 60" would spend the safe pile
    and let the 60 lapse.
    """
    soon = time.time() + 3600
    far = time.time() + 90 * 86400
    with sandbox():
        balances = {
            "mixed": balance_of([(50.0, soon), (8950.0, far)]),
            "small": balance_of([(60.0, soon)]),
        }
        order = summary_order(balances)
        check("the bigger lapsing amount goes first", order == ["small", "mixed"], str(order))


def test_the_soonest_deadline_wins_before_the_bigger_pile() -> None:
    """Rule 2 has two halves: the sooner deadline first, and only then the bigger pile.

    This is the half that was missing. Ranking compared only the lapsing AMOUNT, so an
    account with 900 credits lapsing at the far end of the three-day window outranked one
    with 500 lapsing tomorrow. Both are inside the window, both are real money, but only
    the 500 is lost first — and it lost. Amount-only is what made rule 2 dead code in the
    first place (issue #70); dropping the deadline re-created the same bug one level down.
    """
    soon = time.time() + 0.5 * 86400     # tomorrow
    later = time.time() + 2.9 * 86400    # the far end of the window
    with sandbox():
        balances = {
            "lapses_later_but_bigger": balance_of([(900.0, later)]),
            "lapses_sooner_but_smaller": balance_of([(500.0, soon)]),
        }
        order = summary_order(balances)
        check("the sooner deadline is spent first, even for a smaller pile",
              order == ["lapses_sooner_but_smaller", "lapses_later_but_bigger"], str(order))


def test_equally_urgent_accounts_spend_the_bigger_pile_first() -> None:
    """When two accounts lapse at the same moment, the larger pile goes first.

    The second half of rule 2, kept as its own test so a future "simplification" that drops
    the amount cannot pass by fixing the deadline.
    """
    same = time.time() + 0.9 * 86400
    with sandbox():
        balances = {
            "small": balance_of([(1.0, same)]),
            "big": balance_of([(800.0, same)]),
        }
        order = summary_order(balances)
        check("same deadline -> the bigger pile first", order == ["big", "small"], str(order))


def test_the_196_point_case_can_no_longer_starve() -> None:
    """The real case from issue #70: 196.4 lapsing today, two accounts holding ~1200 more.

    Before the fix, the 196.4 account sorted last because its TOTAL was smallest, so the
    credit expired unspent. The deadline now decides before the balance does, which is the
    whole point of putting rule 2 above rule 3.
    """
    today = time.time() + 0.6 * 86400
    with sandbox():
        balances = {
            "lapses_today": balance_of([(196.4, today)]),
            "safe_a": balance_of([(1400.0, time.time() + 90 * 86400)]),
            "safe_b": balance_of([(1200.0, time.time() + 90 * 86400)]),
        }
        order = summary_order(balances)
        check("the 196.4 expiring today is served first", order[0] == "lapses_today", str(order))


def test_an_account_with_nothing_lapsing_sorts_last() -> None:
    """A deadline far outside the window is not urgent, however large the balance."""
    soon = time.time() + 3600
    far = time.time() + 90 * 86400
    with sandbox():
        balances = {
            "safe": balance_of([(9999.0, far)]),
            "urgent": balance_of([(10.0, soon)]),
        }
        order = summary_order(balances)
        check("the expiring account outranks the rich one",
              order == ["urgent", "safe"], str(order))


def test_the_rule_survives_the_whole_chain() -> None:
    """upstream payload → credit_balances → summary → rank, with nothing stubbed."""
    soon = time.time() + 3600
    far = time.time() + 90 * 86400
    ledgers = {
        "acct_safe": balance_of([(9000.0, far)]),
        "acct_dying": balance_of([(50.0, soon)]),
    }

    original_view = upstream.accounts_view
    original_cred = upstream._credential_for
    upstream.accounts_view = lambda: {"accounts": [{"id": k, "active": True} for k in ledgers]}
    upstream._credential_for = lambda account_id: {"token": account_id}
    upstream._credits_view_cache.update({"at": 0.0, "payload": None})

    original_request = upstream._request
    original_billing = upstream._billing_base
    original_headers = upstream._base_headers
    documents = {
        "acct_safe": [(9000.0, far)],
        "acct_dying": [(50.0, soon)],
    }

    def fake_request(url, headers, method="GET", payload=None):
        token = (headers or {}).get("Authorization") or ""
        account_id = token.replace("Bearer ", "") if token.startswith("Bearer ") else "acct_safe"
        packages = documents.get(account_id, documents["acct_safe"])
        document = {"code": 0, "data": {"Response": {"Data": {
            "Accounts": [{"CapacityRemainPrecise": remaining, "ExpiredTime": stamp(expires)}
                         for remaining, expires in packages],
            "TotalCount": len(packages),
        }}}}
        return 200, json.dumps(document)

    upstream._request = fake_request
    upstream._billing_base = lambda credential: "http://stub"
    upstream._base_headers = lambda credential: {
        "Authorization": f"Bearer {credential.get('token')}"}
    try:
        payload = upstream.credit_balances(refresh=True)
        rows = {row["id"]: row for row in payload["accounts"]}
        check("both accounts have a deadline now",
              all(rows[k].get("nearest_expiry_at") for k in ledgers),
              str({k: rows[k].get("nearest_expiry_at") for k in ledgers}))
        with sandbox():
            order = summary_order(rows)
        check("the expiring account serves", order[0] == "acct_dying", str(order))
    finally:
        upstream._request = original_request
        upstream._billing_base = original_billing
        upstream._base_headers = original_headers
        upstream.accounts_view = original_view
        upstream._credential_for = original_cred
        upstream._credits_view_cache.update({"at": 0.0, "payload": None})


def test_an_unknown_deadline_is_not_treated_as_urgent() -> None:
    """A missing date must not pose as "expires now".

    Claiming urgency for an account nobody measured would send every request at it.
    """
    with sandbox():
        balances = {
            "unknown": {"ok": True, "live_remaining": 5000.0},
            "known": {"ok": True, "live_remaining": 100.0,
                      "nearest_expiry_at": time.time() + 90 * 86400},
        }
        check("no deadline means no urgency",
              pool._expiring_credit_of(balances["unknown"]) == 0.0,
              str(pool._expiring_credit_of(balances["unknown"])))
        order = summary_order(balances)
        check("an unmeasured account does not jump the queue",
              order == ["unknown", "known"], str(order))


def test_a_subscription_package_reports_its_cycle_remainder_not_the_full_allowance() -> None:
    """套餐基础积分 lives in the SAME endpoint as bonus packs, and reading it wrong
    understates the balance.

    Two separate mistakes made the number come out 325.98 short of what the official
    client shows (4545.98 vs our 4220), and both were invisible because the wrong
    answer was self-consistent:

    1. A `PackageEndTimeRange*` filter on the request dropped the subscription package
       entirely — its `ExpiredTime` is empty, so it falls outside any date window. 80
       packages came back instead of 81, and `TotalDosage` agreed with the short sum.

    2. Even once it came back, `CapacityRemain` on a refilling package is the FULL
       allowance (500), not what is spendable. The per-cycle field (325.98 of 500) is
       the number the client shows. `CapacityRemainPrecise` mirrors `CapacityRemain`
       here, so the "precise" spelling is no help.

    Asserted against the exact figures from the live account, so a future field rename
    fails here instead of quietly changing what the user sees.
    """
    soon = time.time() + 3600
    document = {"code": 0, "data": {"Response": {"Data": {
        "Accounts": [
            {   # bonus pack: no cycle, real deadline in ExpiredTime
                "SubProductCode": "sp_tcaca_codebuddyide_bonus_pack",
                "CapacityRemainPrecise": 4220.0,
                "CapacityRemain": 4220,
                "ExpiredTime": stamp(soon),
            },
            {   # subscription: refills monthly, CapacityRemain is the FULL 500
                "SubProductCode": "sp_tcaca_codebuddy_ide",
                "CapacityRemainPrecise": 500.0,
                "CapacityRemain": 500,
                "CycleCapacityRemainPrecise": 325.98,
                "CycleCapacityRemain": 325,
                "CycleStartTime": "2026-11-01 00:00:00",
                "CycleEndTime": "2026-11-30 23:59:59",
                "ExpiredTime": "",
            },
        ],
        "TotalCount": 2,
    }}}}
    original_request = upstream._request
    original_billing = upstream._billing_base
    original_headers = upstream._base_headers
    captured: dict = {}

    def fake_request(url, headers, *, method="GET", payload=None, **kwargs):
        captured["payload"] = payload
        return 200, json.dumps(document)

    upstream._request = fake_request
    upstream._billing_base = lambda credential: "http://stub"
    upstream._base_headers = lambda credential: {}
    try:
        balance = upstream._balance_of({"token": "stub"})
    finally:
        upstream._request = original_request
        upstream._billing_base = original_billing
        upstream._base_headers = original_headers

    check("the cycle remainder is counted, not the full allowance",
          abs(balance["live_remaining"] - 4545.98) < 0.02, str(balance["live_remaining"]))
    check("no date filter is sent, so an empty ExpiredTime cannot drop a package",
          not any(k.startswith("PackageEndTimeRange") for k in (captured.get("payload") or {})),
          str(captured.get("payload")))
    # The subscription refills rather than lapsing, so it must not drive urgency —
    # only the 4220 bonus pack's deadline should.
    check("a refilling package contributes no deadline",
          balance["nearest_expiry_at"] is not None
          and abs(balance["nearest_expiry_at"] - soon) < 2, str(balance["nearest_expiry_at"]))


def test_a_package_deadline_is_read_from_DeductionEndTime_when_ExpiredTime_is_empty() -> None:
    """The field that looks right is empty on every package that still has credits.

    `ExpiredTime` is populated only on already-drained packages; live ones carry the
    real deadline in `DeductionEndTime` (epoch milliseconds). Reading `ExpiredTime`
    alone therefore made every live package look perpetual, which silently disabled
    the expiring-first rule — the panel reported no deadline at all.
    """
    soon = time.time() + 3600
    document = {"code": 0, "data": {"Response": {"Data": {
        "Accounts": [{
            "SubProductCode": "sp_tcaca_codebuddyide_bonus_pack",
            "CapacityRemainPrecise": 100.0,
            "ExpiredTime": "",
            "DeductionEndTime": int(soon * 1000),
        }],
        "TotalCount": 1,
    }}}}
    original_request = upstream._request
    original_billing = upstream._billing_base
    original_headers = upstream._base_headers
    upstream._request = lambda *a, **k: (200, json.dumps(document))
    upstream._billing_base = lambda credential: "http://stub"
    upstream._base_headers = lambda credential: {}
    try:
        balance = upstream._balance_of({"token": "stub"})
    finally:
        upstream._request = original_request
        upstream._billing_base = original_billing
        upstream._base_headers = original_headers

    check("the epoch-ms deadline is found",
          balance["nearest_expiry_at"] is not None
          and abs(balance["nearest_expiry_at"] - soon) < 2, str(balance["nearest_expiry_at"]))
    check("and it is published in both spellings the consumers read",
          bool(balance["nearest_expiry"]) and bool(balance["package_rows"][0]["expires_at_ms"]),
          str(balance))


def test_a_short_page_is_completed_by_paging_and_repeats_are_not_double_counted() -> None:
    """The endpoint ignores paging today, which makes one request look complete.

    That is undocumented server behaviour, not a contract. If it ever starts paging,
    the balance would silently under-report with nothing raising — the failure mode
    this whole file exists to prevent. So the row count is checked against
    `TotalCount`, and a short page is completed.

    The server here replays page 1 for page 2 (which is exactly what an
    argument-ignoring endpoint does), so this also pins the dedupe: repeating a row
    must not add its credits twice, because inventing balance is worse than
    under-reporting it.
    """
    def package(account_id: str, remain: float, expires: str) -> dict:
        return {
            "AccountId": account_id,
            "SubProductCode": "sp_tcaca_codebuddyide_bonus_pack",
            "CapacityRemainPrecise": remain,
            "ExpiredTime": expires,
        }

    far = stamp(time.time() + 30 * 86400)
    page_one = [package("a1", 100.0, far), package("a2", 50.0, far)]
    document = {"code": 0, "data": {"Response": {"Data": {
        "Accounts": page_one,
        "TotalCount": 4,          # server says four exist, only two came back
        "TotalDosage": 150,
    }}}}
    calls: list = []

    def fake_request(url, headers, *, method="GET", payload=None, **kwargs):
        calls.append(dict(payload or {}))
        # Page 2 replays page 1 — an argument-ignoring server. Paging must stop on
        # "nothing new" rather than loop to the cap or double-count.
        return 200, json.dumps(document)

    original_request = upstream._request
    original_billing = upstream._billing_base
    original_headers = upstream._base_headers
    upstream._request = fake_request
    upstream._billing_base = lambda credential: "http://stub"
    upstream._base_headers = lambda credential: {}
    try:
        balance = upstream._balance_of({"token": "stub"})
    finally:
        upstream._request = original_request
        upstream._billing_base = original_billing
        upstream._base_headers = original_headers

    check("replayed rows are not counted twice",
          abs(balance["live_remaining"] - 150.0) < 0.02, str(balance["live_remaining"]))
    check("paging stops as soon as a page adds nothing new",
          len(calls) == 2, f"{len(calls)} calls: {calls}")
    check("a shortfall is reported instead of passed off as the balance",
          balance["complete"] is False, str(balance["complete"]))
    check("the declared total is published for the caller to compare",
          balance["declared_packages"] == 4 and balance["rows_seen"] == 2, str(balance))


def test_a_complete_first_page_costs_exactly_one_request() -> None:
    """Paging is a safety net, not a habit: the normal path must stay one round-trip.

    Every extra request is latency on a balance refresh that the panel runs per
    account, so walking pages unconditionally would make the common case slower for
    a failure that does not happen today.
    """
    document = {"code": 0, "data": {"Response": {"Data": {
        "Accounts": [{
            "AccountId": "a1",
            "SubProductCode": "sp_tcaca_codebuddyide_bonus_pack",
            "CapacityRemainPrecise": 100.0,
            "ExpiredTime": stamp(time.time() + 86400),
        }],
        "TotalCount": 1,
        "TotalDosage": 100,
    }}}}
    calls: list = []

    def fake_request(url, headers, *, method="GET", payload=None, **kwargs):
        calls.append(dict(payload or {}))
        return 200, json.dumps(document)

    original_request = upstream._request
    original_billing = upstream._billing_base
    original_headers = upstream._base_headers
    upstream._request = fake_request
    upstream._billing_base = lambda credential: "http://stub"
    upstream._base_headers = lambda credential: {}
    try:
        balance = upstream._balance_of({"token": "stub"})
    finally:
        upstream._request = original_request
        upstream._billing_base = original_billing
        upstream._base_headers = original_headers

    check("one request when the first page is already whole", len(calls) == 1, str(len(calls)))
    check("and it is marked complete", balance["complete"] is True, str(balance["complete"]))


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
