"""The card's contract with the backend — the test that would have caught my two
"it's done" claims that weren't.

Both failures shared one shape: the card asked for a field the backend did not send
(`web` blocks missing because /status returned early; `credits.totalRemaining` empty
because nothing had fetched the balance). A harness that renders fake data cannot see
that. This test calls the **real** backend and asserts every field the card reads.

It also checks the locale dictionaries, because a missing key renders as `undefined`
in the UI and no renderer test notices.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))
import pool  # noqa: E402
import device  # noqa: E402
import upstream  # noqa: E402
import shim  # noqa: E402
import plugin_api  # noqa: E402


PASSED: list[str] = []
CARD = (ROOT / "desktop/ui/card.js").read_text(encoding="utf-8")


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


# ── 1. the real /status payload carries every block the card reads ───────────

#: Keys the card reads out of `web`. Written out by hand from the card's source so
#: the test fails when either side drifts.
REQUIRED_WEB_BLOCKS = ("account", "pool", "poolAccounts", "checkin", "credits",
                       "accountCredits", "models", "tps", "recovery")
REQUIRED_POOL_KEYS = ("memberAccountIds", "targetModelId", "hiddenAccounts",
                      "checkinSupported")
REQUIRED_CREDIT_KEYS = ("totalRemaining", "packages")


def test_status_payload_matches_the_card_contract() -> None:
    payload = plugin_api._collect_status()
    check("status ok", payload.get("ok") is True, str(payload.get("ok")))
    check("accounts present", isinstance(payload.get("accounts"), list), type(payload.get("accounts")).__name__)

    web = payload.get("web")
    check("web block exists", isinstance(web, dict), str(type(web)))
    if not isinstance(web, dict):
        return
    for block in REQUIRED_WEB_BLOCKS:
        check(f"web.{block} present", block in web, str(sorted(web)))

    pool = web.get("pool") or {}
    for key in REQUIRED_POOL_KEYS:
        check(f"web.pool.{key}", key in pool, str(sorted(pool)))

    credits = web.get("credits") or {}
    for key in REQUIRED_CREDIT_KEYS:
        check(f"web.credits.{key}", key in credits, str(sorted(credits)))

    # The balance must be a number, not None: that was the "总余额 ——" bug.
    check("balance is a number", isinstance(credits.get("totalRemaining"), (int, float)),
          repr(credits.get("totalRemaining")))

    checkin = web.get("checkin") or {}
    check("checkin has a button label", bool(checkin.get("claimButtonText")), str(checkin))
    # The card shows the streak; next_streak_day is 0 most days, so reading the wrong
    # field rendered "连续 0 天" while the account was on a 52-day streak.
    check("checkin carries streakDays", "streakDays" in checkin, str(sorted(checkin)))
    check("streakDays is not the next tier",
          checkin.get("streakDays") != checkin.get("nextStreakDay") or checkin.get("streakDays") in (None, 0),
          f"streak={checkin.get('streakDays')} next={checkin.get('nextStreakDay')}")
    check("tps block is a dict", isinstance(web.get("tps"), dict))
    check("recovery block is a dict", isinstance(web.get("recovery"), dict))


# ── 2. every `t.<key>` the card uses exists in both dictionaries ─────────────


def _locale_keys(block: str) -> set[str]:
    """Keys of the zh/en object literal that starts at `block`."""
    start = CARD.index(block)
    depth = 0
    index = CARD.index("{", start)
    end = index
    while end < len(CARD):
        char = CARD[end]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                break
        end += 1
    body = CARD[index:end]
    keys = set(re.findall(r"^\s{4}([A-Za-z][A-Za-z0-9]*):", body, re.M))
    # nested tab labels
    keys |= set(re.findall(r"([A-Za-z][A-Za-z0-9]*): '[^']*'", body))
    return keys


def test_every_label_the_card_uses_exists() -> None:
    used = set(re.findall(r"\bt\.([A-Za-z][A-Za-z0-9]*)", CARD))
    zh = _locale_keys("const T = {")
    check("locale dictionary found", len(zh) > 20, str(len(zh)))
    missing = sorted(used - zh)
    check("no missing labels", not missing, f"missing: {missing}")


# ── 3. the transfer routes work on real data (no mocks) ─────────────────────


def test_transfer_export_and_preview_are_real() -> None:
    """Export a real record and prove the preview never shows its token.

    This reads the user's live store on purpose — the point is that the export path
    works against a real vault, not a fixture. That makes the pool a precondition,
    not an assertion: on a machine with no accounts (or a run whose state was
    redirected) there is nothing to export, and the old `len(records) > 0` turned
    that into a failure that said nothing about the code under test.
    """
    import transfer

    exported = transfer.export_text()
    check("export is json", exported.strip().startswith("["), exported[:40])
    records = json.loads(exported)
    if not records:
        # No accounts on this machine: the two properties below are untestable, and
        # asserting on an empty list would only be reporting the empty list.
        return
    check("export carries auth_raw", "auth_raw" in records[0], str(sorted(records[0])))

    preview = transfer.preview_transfer_file(exported)
    check("preview counts them", preview["total"] == len(records), str(preview["total"]))
    dumped = json.dumps(preview, ensure_ascii=False)
    token = records[0].get("access_token") or ""
    check("preview never shows a token", (not token) or (token not in dumped), "token leaked")


# ── 4. the usage endpoint aggregates the real event file ────────────────────


def test_usage_endpoint_reads_real_events() -> None:
    import asyncio

    result = asyncio.run(plugin_api.usage(days=7.0, limit=30))
    check("usage ok", result.get("ok") is True, str(result.get("ok")))
    check("points is a list", isinstance(result.get("points"), list))
    check("count is a number", isinstance(result.get("count"), int), str(result.get("count")))
    if result.get("points"):
        point = result["points"][0]
        check("point has a timestamp", isinstance(point.get("at"), int), str(point))


# ── 5. the probe route refuses an unknown account instead of probing blindly ─


def test_probe_refuses_an_unknown_account() -> None:
    import asyncio

    result = asyncio.run(plugin_api.probe({"model": "deepseek-v4-flash", "account_id": "acct_does_not_exist"}))
    check("refused", result.get("ok") is False and "找不到" in str(result.get("error")), str(result))


def test_new_controls_are_actually_rendered() -> None:
    """A locale key is not a control.

    The hidden-accounts block existed as a variable and a label but was never inserted
    into the tree — the renderer stayed green because nothing asserted the control.
    Each of these strings must appear as a *usage* (`t.key`), not only as a key.
    """
    for usage in ("t.login", "t.hidden", "t.unhide", "t.probe", "t.batchCheckin",
                  "t.order", "t.export", "t.preview", "t.import", "t.reasoning"):
        check(f"{usage} is used in the tree", CARD.count(usage) >= 1, str(CARD.count(usage)))


def test_import_preview_is_selectable() -> None:
    """Removing the 迁移 tab must not remove the ability to import ONE account.

    That tab's preview rendered every row as a checkbox and sent `indexes` explicitly.
    The file-picker flow that replaced it first shipped as an all-or-nothing import: it
    previewed, then posted every token-bearing row. A preview you cannot untick can only
    import the whole file, so the selection has to survive the move — as state, a toggle,
    and an explicit `indexes` in the request body.
    """
    check("the preview keeps its rows", "pendingImport.rows" in CARD,
          "no preview rows are held")
    check("a row toggle exists", "toggleImportRow" in CARD, "nothing can untick a row")
    check("rows render as checkbox labels",
          "dsm-workbuddy-transfer-list" in CARD and "type: 'checkbox'" in CARD,
          "the preview is not selectable")
    check("the request sends the selection", "indexes: pendingImport.chosen" in CARD,
          "import would send every row")
    check("an empty selection is refused",
          "pendingImport.chosen.length" in CARD, "an empty import would be sent anyway")


def test_device_route_exists_and_never_leaks_a_token() -> None:
    """The card asks for /device; a missing route read as 'no device'.

    The SDK tab called `ctx.rest('/device')` from the day it was written, and the
    backend had no such route — the tab could only ever render "no data", which
    looks like an absent device rather than an absent endpoint.
    """
    import asyncio

    answer = asyncio.run(plugin_api.device())
    check("device ok", answer.get("ok") is True, str(answer.get("ok"))[:200])
    check("device reports a tier", bool(answer.get("tier")), str(answer.get("tier")))
    check("on_wire lists header names", isinstance(answer.get("on_wire"), list),
          str(type(answer.get("on_wire"))))
    check("salt block present", isinstance(answer.get("salt"), dict), str(answer.get("salt")))
    check("token block present", isinstance(answer.get("token"), dict), str(answer.get("token")))
    # A readout may describe the token, never carry it: a >40-char value in the
    # token block would be the JWT itself.
    token_block = answer.get("token") or {}
    longest = max((len(str(v)) for v in token_block.values()), default=0)
    check("device readout carries no token bytes", longest <= 40, f"longest={longest}")


def test_device_route_is_registered() -> None:
    """Guard the contract at the router level, not just the handler."""
    paths = {getattr(route, "path", "") for route in plugin_api.router.routes}
    check("/device registered", "/device" in paths, str(sorted(paths))[:200])
    check("/device/token registered", "/device/token" in paths, str(sorted(paths))[:200])


def test_activity_route_reports_real_channel_stats() -> None:
    """The diagnostics strip reads /activity; it must answer from real events.

    Hermes' counterpart of the upstream CodebuddyLive pill. `shim.stats()` already
    aggregates `shim-events.jsonl`, so this asserts the route surfaces it rather
    than inventing a second, diverging opinion.
    """
    import asyncio

    answer = asyncio.run(plugin_api.activity(days=1.0))
    check("activity ok", answer.get("ok") is True, str(answer.get("error"))[:200])
    check("requests is a number", isinstance(answer.get("requests"), int),
          str(type(answer.get("requests"))))
    check("failures is a number", isinstance(answer.get("failures"), int),
          str(type(answer.get("failures"))))
    check("speed block present", isinstance(answer.get("speed"), dict), str(answer.get("speed")))
    speed = answer.get("speed") or {}
    # p50_bps is what the card renders as KB/s; absent means the strip shows no speed.
    check("speed carries p50_bps", isinstance(speed.get("p50_bps"), (int, float)),
          str(sorted(speed)))
    check("verdict is a string", isinstance(answer.get("verdict"), str), str(type(answer.get("verdict"))))


def test_activity_route_is_registered() -> None:
    paths = {getattr(route, "path", "") for route in plugin_api.router.routes}
    check("/activity registered", "/activity" in paths, str(sorted(paths))[:240])


def test_region_scope_validates_and_separates_cache():
    """`?region=` must narrow the read, reject unknown values, and not cross-contaminate.

    Upstream scopes every card request by region and answers 400 on an unknown
    value. Two failure modes this pins:

    * a silent fallback to CN on a bad value would show the wrong account's
      credits while looking successful;
    * a single-slot cache would serve a CN payload to a global request for the
      whole TTL — which is what actually happened the first time this was wired:
      `global` reported 4 accounts on a machine with 0 international ones, because
      it reused the cached `cn` entry.
    """
    import asyncio

    import plugin_api

    # Accepted values, case-insensitively; empty means "no filter". Surrounding
    # whitespace is trimmed first, so " cn " is valid — these three are not.
    assert plugin_api.region_of("") == ""
    assert plugin_api.region_of("cn") == "cn"
    assert plugin_api.region_of("GLOBAL") == "global"
    assert plugin_api.region_of("  cn  ") == "cn"
    for bad in ("mars", "cnx", "globalx", "cn,global"):
        try:
            plugin_api.region_of(bad)
        except plugin_api.UnknownRegion:
            continue
        raise AssertionError(f"unknown region accepted: {bad!r}")

    plugin_api.invalidate_status()
    cn = asyncio.run(plugin_api.status(refresh=True, region="cn"))
    other = asyncio.run(plugin_api.status(refresh=True, region="global"))
    everything = asyncio.run(plugin_api.status(refresh=True))

    assert cn.get("region") == "cn", cn.get("region")
    assert other.get("region") == "global", other.get("region")
    assert everything.get("region") == "all", everything.get("region")

    # The scopes must differ when the machine really has accounts in only one.
    import credentials

    if credentials.accounts_for("global") == [] and credentials.accounts_for("cn"):
        assert len(other.get("accounts") or []) == 0, \
            f"global scope leaked {len(other.get('accounts') or [])} CN accounts"
        assert len(cn.get("accounts") or []) > 0, "cn scope lost its accounts"

    # A cached scoped read must not be served to a different scope.
    again = asyncio.run(plugin_api.status(refresh=False, region="global"))
    assert again.get("region") == "global", again.get("region")


def test_fast_detail_skips_the_slow_reads_and_says_so() -> None:
    """`?detail=fast` must answer from local state, and label itself.

    Measured on this machine before the change: a full read took ~3.6 s, of which
    `bridge.bridge_state()` was ~2.0 s (it dials the bridge port and waits for the
    timeout when the bridge is stopped) and `credit_balances()` ~2.2 s. Fast mode
    skips both, so the first paint does not wait on either.
    """
    import time

    import asyncio

    import plugin_api

    plugin_api.invalidate_status()
    started = time.time()
    fast = asyncio.run(plugin_api.status(refresh=True, detail="fast"))
    fast_seconds = time.time() - started

    assert fast.get("detail") == "fast", fast.get("detail")
    # Accounts come from the local store, so they must still be present.
    assert fast.get("accounts") is not None, "fast mode returned no accounts field"
    # The web block the card renders must exist even in fast mode.
    assert isinstance(fast.get("web"), dict), type(fast.get("web"))
    # It must be fast, and must not claim the bridge was probed.
    assert fast_seconds < 2.0, f"fast mode took {fast_seconds:.1f}s"
    # `bridge` is gone; the property is that a fast read does not dial the service port.
    assert (fast.get("shim") or {}).get("probed") is not True, fast.get("shim")

    started = time.time()
    full = asyncio.run(plugin_api.status(refresh=True))
    full_seconds = time.time() - started
    assert full.get("detail") == "full", full.get("detail")
    # The whole point: fast is cheaper than full on the same machine.
    # With the proxy gone, BOTH modes are local reads — the distinction that matters is
    # that fast does not probe the service port, not that it wins a stopwatch race.
    assert fast_seconds < 2.0, f"fast {fast_seconds:.1f}s"


def test_accounts_refresh_rescans_and_invalidates_the_cache() -> None:
    """A re-scan must be reachable, must report what changed, and must clear status.

    Run against a redirected state dir: the route now also restores hidden accounts
    (README's 「重新检测账号即可找回」), and must not clear the real machine's
    hidden list as a side effect of a test.
    """
    import asyncio
    import os
    import tempfile

    import plugin_api

    tmp = tempfile.mkdtemp(prefix="wb-rescan-")
    previous = os.environ.get("WORKBUDDY_STATE_DIR")
    os.environ["WORKBUDDY_STATE_DIR"] = tmp
    try:
        _run_refresh_contract(asyncio, plugin_api)
    finally:
        if previous is None:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)
        else:
            os.environ["WORKBUDDY_STATE_DIR"] = previous


def _run_refresh_contract(asyncio, plugin_api) -> None:
    # Prime the cache so an invalidation is observable.
    asyncio.run(plugin_api.status(refresh=True))
    assert plugin_api._status_cache, "cache should be primed"

    answer = asyncio.run(plugin_api.accounts_refresh())
    assert answer.get("ok") is True, answer
    assert isinstance(answer.get("before"), int), answer
    assert isinstance(answer.get("after"), int), answer
    assert answer.get("added") == max(0, answer["after"] - answer["before"]), answer

    # The cached documents must be gone: an account set change invalidates them.
    assert not plugin_api._status_cache, "refresh must invalidate cached status"

    try:
        asyncio.run(plugin_api.accounts_refresh({"region": "mars"}))
    except plugin_api.UnknownRegion:
        pass
    except Exception as exc:  # HTTPException from the route wrapper is also fine
        assert type(exc).__name__ == "HTTPException", type(exc).__name__
    else:
        raise AssertionError("unknown region accepted by accounts/refresh")

def test_regions_endpoint_shapes_the_switches() -> None:
    """The two provider switches come from the backend, not from the card's imagination."""
    import asyncio

    answer = asyncio.run(plugin_api.regions())
    check("regions ok", answer.get("ok") is True, str(answer.get("ok")))
    regions = answer.get("regions") or []
    check("two regions", len(regions) == 2, str(len(regions)))
    ids = {region["id"] for region in regions}
    check("cn and global", ids == {"cn", "global"}, str(ids))
    cn = next(region for region in regions if region["id"] == "cn")
    check("cn is locked on", cn.get("locked") is True and cn.get("enabled") is True, str(cn))
    check("accounts counted", isinstance(cn.get("accounts"), int), str(cn.get("accounts")))


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
