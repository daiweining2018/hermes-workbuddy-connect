"""The account pool's routing rules, asserted against the README's own wording.

These tests exist because the pool used to be a settings page and nothing more: the
card could tick accounts, sort them and show balances while the request path never
consulted any of it. Every assertion below names the behaviour it protects, so a
future refactor that drops one fails with a sentence saying what was lost.
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pool  # noqa: E402
import rotation  # noqa: E402

PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


class sandbox:
    """Redirect both region files into a temp dir and restore afterwards."""

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self._state = pool.state_path
        self._hidden = pool.hidden_path
        self._probes = pool.probes_path
        self._root = pool.root
        # `root` too: the legacy pool.json adoption reads it directly, so a sandbox
        # that redirects only the region files still adopts the user's real settings.
        pool.root = lambda: self.dir
        pool.state_path = lambda region=None: self.dir / f"pool-{pool.normalize_region(region)}.json"
        pool.hidden_path = lambda region=None: self.dir / f"pool-hidden-{pool.normalize_region(region)}.json"
        # The measurements file needs redirecting too. Leaving it out meant these tests
        # wrote into the real ~/.workbuddy2api store — a test that passes while
        # corrupting the user's own pool state is worse than no test.
        pool.probes_path = lambda region=None: self.dir / f"pool-probes-{pool.normalize_region(region)}.json"
        return self.dir

    def __exit__(self, *exc):
        pool.state_path = self._state
        pool.hidden_path = self._hidden
        pool.probes_path = self._probes
        pool.root = self._root
        self._tmp.cleanup()
        return False


# --------------------------------------------------------------------------- regions


def test_each_region_keeps_its_own_members() -> None:
    """Ticking an account domestically must not tick it internationally.

    The two regions are separate upstream stacks with separate credentials, so a
    shared member list would tick an account into a pool whose models it cannot
    serve — and then spend a rotation attempt discovering that.
    """
    with sandbox():
        pool.set_members(["cn_a", "cn_b"], "cn")
        pool.set_members(["gl_x"], "global")
        check("cn keeps its own members",
              pool.state("cn")["members"] == ["cn_a", "cn_b"], str(pool.state("cn")))
        check("global keeps its own members",
              pool.state("global")["members"] == ["gl_x"], str(pool.state("global")))
        check("the files are distinct",
              pool.state_path("cn") != pool.state_path("global"),
              "both regions share one file")


def test_region_spellings_collapse_to_two_pools() -> None:
    """`domestic`, `Global`, `""` and `intl` must not create four pools."""
    for spelling, expected in (("", "cn"), ("cn", "cn"), ("domestic", "cn"),
                               ("Global", "global"), ("intl", "global"),
                               ("INTERNATIONAL", "global"), (None, "cn")):
        check(f"{spelling!r} reads as {expected}",
              pool.normalize_region(spelling) == expected,
              pool.normalize_region(spelling))


def test_a_pre_region_pool_file_is_adopted_not_ignored() -> None:
    """An upgrade must not look like "your settings were reset".

    Before the region split everything lived in one `pool.json`. Splitting the file
    without adopting it would read as: the pool the user had ON is now OFF, with the
    member list gone. The default region takes it over; the international pool must
    not, because those members were never its own.
    """
    with sandbox():
        legacy = pool.root() / "pool.json"
        legacy.write_text(
            '{"enabled": true, "members": ["acct_1", "acct_2"], "order": "available",'
            ' "orderAccountIds": []}', encoding="utf-8")
        adopted = pool.state("cn")
        check("the old switch survives", adopted["enabled"] is True, str(adopted))
        check("the old members survive",
              adopted["members"] == ["acct_1", "acct_2"], str(adopted["members"]))
        check("the legacy file is kept as a backup", legacy.exists(), "legacy deleted")
        check("the international pool is not given domestic members",
              pool.state("global")["members"] == [], str(pool.state("global")))


def test_adoption_happens_once_and_never_overwrites() -> None:
    """A later save must win: re-adopting on every read would revert the user's edits."""
    with sandbox():
        legacy = pool.root() / "pool.json"
        legacy.write_text('{"enabled": true, "members": ["old"]}', encoding="utf-8")
        pool.state("cn")                       # adopts
        pool.set_members(["new"], "cn")        # user edits
        check("the edit sticks", pool.state("cn")["members"] == ["new"],
              str(pool.state("cn")["members"]))


# ------------------------------------------------------------------------- ranking


def test_the_default_order_is_compound_not_a_choice() -> None:
    """Credits that lapse must outrank a bigger balance — that is the whole rule.

    The failure this pins: while the order was a choice between four modes,
    "expiring" and "credits" could never both apply, so picking the balance ranking
    silently disabled the rule that stops credits from expiring unspent.
    """
    with sandbox():
        now = time.time()
        soon = now + 3600           # expires in an hour
        later = now + 30 * 86400    # expires in a month
        rows = [
            {"id": "rich", "live_remaining": 5000.0,
             "nearest_expiry_at": later},
            {"id": "lapsing", "live_remaining": 200.0,
             "nearest_expiry_at": soon},
        ]
        ordered = [row["id"] for row in pool.rank(rows, "cn")]
        check("a lapsing balance is spent before a bigger one",
              ordered == ["lapsing", "rich"], str(ordered))


def test_among_lapsing_balances_the_bigger_pile_goes_first() -> None:
    """Same deadline, different amounts: burn the larger pile first."""
    with sandbox():
        deadline = time.time() + 3600
        rows = [
            {"id": "small", "live_remaining": 100.0, "nearest_expiry_at": deadline},
            {"id": "big", "live_remaining": 900.0, "nearest_expiry_at": deadline},
        ]
        ordered = [row["id"] for row in pool.rank(rows, "cn")]
        check("the bigger lapsing pile goes first", ordered == ["big", "small"], str(ordered))


def test_a_benched_account_never_serves() -> None:
    """Whatever its balance, an account in cooldown sorts behind a usable one.

    "Benched" is a recorded failure, not a field on the row: the row is what the
    upstream reports, and the cooldown is what this plugin measured. Writing the
    measurement is therefore the only way to construct this state — the earlier
    version of this test set a `failure_until` field that nothing reads.
    """
    with sandbox():
        pool.record_probe("benched", {
            "ok": False, "outcome": "fail", "reason": "429 too many requests",
        }, source="test", region="cn")
        rows = [
            {"id": "benched", "live_remaining": 9999.0},
            {"id": "usable", "live_remaining": 1.0},
        ]
        ordered = [row["id"] for row in pool.rank(rows, "cn")]
        check("a benched account sorts last", ordered == ["usable", "benched"], str(ordered))


def test_the_ranking_is_total() -> None:
    """Two renders of the same data must not disagree about who is first.

    The id is the last key INSIDE the compound key. A second `sorted(key=id)` pass
    would satisfy "deterministic" while discarding every rule above it, so this test
    checks both properties at once: stable across shuffles, and still credit-ordered.
    """
    with sandbox():
        deadline = time.time() + 3600
        rows = [
            {"id": "b", "live_remaining": 10.0, "nearest_expiry_at": deadline},
            {"id": "a", "live_remaining": 10.0, "nearest_expiry_at": deadline},
            {"id": "c", "live_remaining": 900.0},
        ]
        first = [row["id"] for row in pool.rank(rows, "cn")]
        second = [row["id"] for row in pool.rank(list(reversed(rows)), "cn")]
        check("the order does not depend on input order", first == second, f"{first} vs {second}")
        check("the credit rule still applies", first[0] == "a", str(first))


# ------------------------------------------------------------------------ rotation


def test_only_account_failures_rotate() -> None:
    """Rotating on a bad request spends a second account to be told the same thing."""
    for status in (401, 402, 403, 429, 502, 503):
        check(f"HTTP {status} rotates", rotation.should_rotate(status, "") is True, str(status))
    for status in (400, 404, 422):
        check(f"HTTP {status} does not rotate", rotation.should_rotate(status, "") is False, str(status))


def test_a_transport_failure_rotates() -> None:
    """The upstream was never reached, so the next account is a genuinely new try."""
    check("a transport failure rotates", rotation.should_rotate(None, "") is True)


def test_a_channel_rejection_is_about_the_request() -> None:
    """11128 arrives as a 400 but names the request's fingerprint, not the account."""
    check("11128 does not rotate", rotation.should_rotate(400, "code 11128") is False)


def test_a_restricted_account_rotates() -> None:
    """11140 names the ACCOUNT, so the opposite of 11128: rotating is the fix."""
    check("11140 rotates", rotation.should_rotate(400, "11140") is True)


def test_the_classification_wins_over_the_status() -> None:
    """14003 arrives as a 429 but belongs to the model — a second account answers it."""
    check("a model-wide kind does not rotate",
          rotation.should_rotate(429, "14003", "model_busy") is False)
    check("an account kind rotates",
          rotation.should_rotate(429, "", "account") is True)


def test_candidates_never_degrade_to_every_account() -> None:
    """An empty member list answers empty, never "then use them all".

    This is the most expensive possible misreading: the user ticked nobody, and
    every account gets charged anyway.
    """
    with sandbox():
        pool.set_enabled(True)
        pool.set_members([], "cn")
        check("an empty pool has no candidates",
              rotation.candidates("cn") == [], str(rotation.candidates("cn")))
        check("an empty pool names no serving account",
              rotation.serving_account("cn") == "", rotation.serving_account("cn"))


def test_the_pool_off_path_uses_the_saved_choice() -> None:
    """With the pool off the switch means "I decide", so the ranking stands down."""
    with sandbox():
        pool.set_members(["a", "b"], "cn")
        pool.set_enabled(False, "cn")
        pool.set_selected("b", "cn")
        check("the saved choice serves",
              rotation.serving_account("cn") == "b", rotation.serving_account("cn"))


def test_the_pool_on_path_ignores_the_saved_choice() -> None:
    """With the pool on, the ranking decides — even against the saved choice.

    A user who sees "B" selected while requests are paid for by "A" has been misled
    about where their credits go, which is why the card reports 当前使用 separately.
    """
    with sandbox():
        pool.set_members(["a", "b"], "cn")
        pool.set_enabled(True, "cn")
        pool.set_selected("b", "cn")
        # Both are real members; the ranking's answer is whichever it puts first,
        # and it must not simply echo the saved choice.
        serving = rotation.serving_account("cn")
        check("the pool answers from its own ranking, not the dropdown",
              serving != "b" or rotation.order("cn")[:1] == ["b"], serving)


def test_a_failure_is_written_as_that_account_s_measurement() -> None:
    """So the NEXT request starts from a usable account instead of hitting it again."""
    with sandbox():
        pool.set_members(["a"], "cn")
        rotation.record_failure("a", status=429, text="too many requests",
                                retry_at="2026-11-25T20:00:00+08:00", region="cn")
        stored = pool.probes("cn").get("a") or {}
        check("the measurement is stored", bool(stored), str(stored))
        # The stored shape uses `outcome`, which is what `_is_limited` reads; `ok` is the
        # caller-facing spelling and is not persisted.
        check("the failure is marked failed", stored.get("outcome") == "fail", str(stored))
        check("the reset time is kept as epoch seconds",
              isinstance(stored.get("retry_at"), (int, float)), str(stored.get("retry_at")))


def test_a_bad_request_is_not_recorded() -> None:
    """HTTP 400 is about the request; benching a healthy account over it is wrong."""
    with sandbox():
        pool.set_members(["a"], "cn")
        rotation.record_failure("a", status=400, text="bad body", region="cn")
        check("no measurement for a 400",
              not (pool.probes("cn").get("a") or {}), str(pool.probes("cn")))


def test_a_transport_failure_does_not_bench_the_account() -> None:
    """A network blip says nothing about the account, so it must not idle it."""
    with sandbox():
        pool.set_members(["a"], "cn")
        rotation.record_failure("a", status=None, text="connection reset",
                                transport=True, region="cn")
        rows = [{"id": "a", "live_remaining": 5.0}]
        check("a transport failure leaves the account usable",
              not pool._is_limited(rows[0]), str(pool.probes("cn")))


def test_the_error_states_how_many_accounts_were_tried() -> None:
    """The bare upstream error reads identically whether rotation ran or not."""
    check("one account is stated", "1 个账号" in rotation.describe_attempts(["a"]),
          rotation.describe_attempts(["a"]))
    check("several accounts are counted",
          "3 个账号" in rotation.describe_attempts(["a", "b", "c"]),
          rotation.describe_attempts(["a", "b", "c"]))
    check("no attempts says nothing", rotation.describe_attempts([]) == "",
          rotation.describe_attempts([]))


def test_the_plan_skips_what_was_already_tried() -> None:
    """Rotation must not hand back an account it just failed on."""
    with sandbox():
        pool.set_members(["a", "b", "c"], "cn")
        tried = ["a"]
        planned = rotation.plan("cn", exclude=tried)
        check("the tried account is excluded", "a" not in planned, str(planned))


def test_a_started_stream_is_never_replayed() -> None:
    """Once the first byte is out, rotating would interleave two answers.

    This is structural, so assert the structure: every rotation site must sit above
    `send_response(200)`, and the relay loop below it must contain no rotation call.
    A reviewer cannot see that by reading one function — the loop is 60 lines further
    down — so the ordering is pinned here instead.
    """
    source = (ROOT / "shim.py").read_text(encoding="utf-8")
    rotate_at = source.find("rotation.plan(region, exclude=tried)")
    send_at = source.find("self.send_response(200)")
    check("rotation happens before the response is committed",
          0 <= rotate_at < send_at, f"rotate={rotate_at} send={send_at}")

    relay_start = source.find("while True:", send_at)
    check("the relay loop is found", relay_start > send_at, str(relay_start))
    relay = source[relay_start:relay_start + 4000]
    check("the relay loop never rotates",
          "rotation.plan(" not in relay and "should_rotate" not in relay,
          "a rotation call appears inside the streaming loop")


# --------------------------------------------------------------------- batch gates


def test_an_empty_pool_refuses_batch_actions() -> None:
    """Ticking nobody and pressing a batch button must not mean "do it for everyone"."""
    with sandbox():
        pool.set_enabled(True, "cn")
        pool.set_members([], "cn")
        refusal = pool._refuse_empty_pool("cn")
        check("an empty pool refuses", refusal is not None, "no refusal")
        check("the refusal names the reason",
              (refusal or {}).get("refused") == "empty-pool", str(refusal))


def test_a_pool_that_is_off_does_not_refuse() -> None:
    """With the pool off, a batch over explicit ids is the user's own instruction."""
    with sandbox():
        pool.set_enabled(False, "cn")
        pool.set_members([], "cn")
        check("no refusal when the pool is off",
              pool._refuse_empty_pool("cn") is None, "refused anyway")


# ------------------------------------------------------------------ what the card shows


def test_the_summary_names_who_serves() -> None:
    """"当前使用" is a ranking result, and may not be the dropdown's account."""
    with sandbox():
        pool.set_enabled(True, "cn")
        pool.set_members(["a", "b"], "cn")
        result = pool.summary(accounts=[
            {"id": "a", "live_remaining": 5.0},
            {"id": "b", "live_remaining": 500.0},
            {"id": "outsider", "live_remaining": 9999.0},
        ], region="cn")
        check("the serving account is a member",
              result["serving"] == "b", str(result.get("serving")))
        check("a non-member never serves", result["serving"] != "outsider", str(result.get("serving")))
        check("the reason is stated", result["serving_by"] == "pool", str(result.get("serving_by")))


def test_the_summary_reports_manual_mode() -> None:
    """With the pool off the card must say the user's choice is in charge."""
    with sandbox():
        pool.set_enabled(False, "cn")
        pool.set_selected("b", "cn")
        result = pool.summary(accounts=[{"id": "a"}, {"id": "b"}], region="cn")
        check("manual mode is reported", result["serving_by"] == "manual", str(result.get("serving_by")))
        check("the saved choice serves", result["serving"] == "b", str(result.get("serving")))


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
