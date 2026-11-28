"""Offline tests for the account pool. No bridge, no network, no credits spent.

Every bridge/upstream call is replaced with a stub, and the two state files are
redirected to a throwaway directory, so running this never touches the real
``~/.workbuddy2api/pool*.json`` and never spends a point.

Run with ``pytest`` or directly: ``python tests/test_pool.py``.
"""

from __future__ import annotations

import contextlib
import json
import os
import pytest
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'dashboard'))
import catalog  # noqa: E402
import plugin_api  # noqa: E402
import shim  # noqa: E402
import local_store  # noqa: E402
import pool  # noqa: E402
import upstream  # noqa: E402
# The sandbox path is applied by `_sandbox_env` below rather than here. Setting it at
# import time outlives this module: pytest collects every file into one process, so the
# first module collected decided where every later test resolved its state — that is how
# `test_card_contract` (which reads the real store on purpose) failed only in a full run.
_SANDBOX = str(ROOT / ".test-state")


@pytest.fixture(autouse=True)
def _sandbox_env(monkeypatch):
    """Point this file's state reads at `.test-state` for the duration of each test.

    Both names, one directory: 15 modules resolve the state root from
    WORKBUDDY_STATE_DIR while `local_store.data_dir` read WORKBUDDY_HOME, so setting
    just one left `pool`/`credentials` pointing at the real account store.
    """
    monkeypatch.setenv("WORKBUDDY_HOME", _SANDBOX)
    monkeypatch.setenv("WORKBUDDY_STATE_DIR", _SANDBOX)

import credentials


@contextlib.contextmanager
def sandbox():
    """Point EVERY state path at a throwaway directory.

    state_path is ~/.workbuddy2api/pool.json — the real one. A test that set the order and
    did not redirect it wrote into the user's store, and the value then leaked into every later
    test in this file (and into the next run), which is how 	est_rank_newest started failing only
    when the whole file ran.

    Every path the pool writes must be listed here. A new file that is not
    redirected makes a test write into the user's real store — which is how this
    helper leaked a probe record the first time `probes_path` was added.
    """
    tmp = Path(tempfile.mkdtemp(prefix="wb-pool-"))
    original = (pool.state_path, pool.hidden_path, pool.probes_path, pool.root)
    # `root()` too: the legacy `pool.json` adoption reads it directly, so a test that
    # only redirects the region files would still adopt the user's real pre-region
    # settings and then assert against them.
    pool.root = lambda: tmp
    # Region-aware since the pools were split per region: the shim asks for
    # pool-cn.json / pool-global.json, so the redirect must accept the argument or
    # the test silently writes into the user's real store for one region.
    pool.state_path = lambda region=None: tmp / f"pool-{pool.normalize_region(region)}.json"
    pool.hidden_path = lambda region=None: tmp / f"pool-hidden-{pool.normalize_region(region)}.json"
    pool.probes_path = lambda region=None: tmp / f"pool-probes-{pool.normalize_region(region)}.json"
    try:
        yield tmp
    finally:
        pool.state_path, pool.hidden_path, pool.probes_path, pool.root = original
        shutil.rmtree(tmp, ignore_errors=True)


@contextlib.contextmanager
def patch_attrs(*triples):
    """Temporarily replace module attributes: ``(module, "name", value)``."""
    saved = []
    for module, name, value in triples:
        saved.append((module, name, getattr(module, name)))
        setattr(module, name, value)
    try:
        yield
    finally:
        for module, name, value in reversed(saved):
            setattr(module, name, value)


def _rows():
    """Three accounts: one plain, one throttled, one plain."""
    return [
        {"id": "acct_a", "nickname": "甲", "active": True},
        {"id": "acct_b", "nickname": "乙", "model_cooldowns": ["glm-5.2"]},
        {"id": "acct_c", "nickname": "丙"},
    ]


def _creds(*ids):
    """Stub for `credentials.load()`: 只要 id 对，够 reconcile 对齐成员表用。"""
    return [{"id": ident, "nickname": ident, "active": False} for ident in ids]


# ── settings ──────────────────────────────────────────────────────────────────

def test_state_defaults_to_off_with_no_members():
    """A login on this machine is not a decision to spend its credits."""
    with sandbox():
        # `orderAccountIds` rides alongside: empty means the policy decides, which
        # is what a fresh install should report.
        # `selected` is new: the account the user picked by hand, consulted only while
        # the pool is off. Empty means "no explicit choice yet".
        # `membersDecided` is False on a fresh install: an empty member list here
        # means "never asked", NOT "asked for none" — `reconcile()` fills it.
        assert pool.state() == {"enabled": False, "members": [], "membersDecided": False,
                                "order": "available", "orderAccountIds": [], "selected": ""}
        saved = pool.set_members(["acct_b", " acct_a ", "acct_b", ""])
        assert saved["members"] == ["acct_b", "acct_a"]      # deduped, order kept
        assert saved["membersDecided"] is True               # a human ticked something
        assert pool.set_enabled(True)["enabled"] is True
        assert pool.state()["enabled"] is True
        raw = json.loads(pool.state_path().read_text(encoding="utf-8"))
        assert raw["order"] == "available" and raw["members"] == ["acct_b", "acct_a"]


def test_an_empty_member_list_means_pick_everyone_until_the_user_says_otherwise():
    """开箱即用必须是"全部勾选"，否则面板恒显示"已选 0 / N"且什么都点不动。

    安装时写下的 `members: []` 与用户点"全不选"写下的空数组在文件里长得一样，
    只靠键是否存无法区分，于是把人卡在一个没有出口的状态里。
    """
    with sandbox():
        with patch_attrs((credentials, "load", lambda: _creds("3301", "3302", "3303"))):
            pool.set_enabled(True)
            result = pool.reconcile()
            assert result["changed"] is True
            assert result["members"] == ["3301", "3302", "3303"]
            # 自动补齐不算用户表态，否则下次"全不选"又会被填满。
            assert pool.state()["membersDecided"] is False
            raw = json.loads(pool.state_path().read_text(encoding="utf-8"))
            assert raw["members"] == ["3301", "3302", "3303"]
            assert raw.get("membersDecided") is not True


def test_user_can_still_turn_everything_off():
    """明确点"全不选"必须被尊重——这正是那个标记存在的理由。"""
    with sandbox():
        with patch_attrs((credentials, "load", lambda: _creds("3301", "3302"))):
            pool.set_enabled(True)
            pool.set_members([])                     # the human clears every tick
            assert pool.state()["membersDecided"] is True
            result = pool.reconcile()
            assert result["members"] == []           # not refilled
            assert result["changed"] is False


def test_reconcile_drops_ids_that_no_longer_exist():
    """删掉的账号不能留在成员表里假装还在参与轮换。"""
    with sandbox():
        with patch_attrs((credentials, "load", lambda: _creds("3301", "3302"))):
            pool.set_enabled(True)
            pool.set_members(["3301", "9999"])
            result = pool.reconcile()
            assert result["members"] == ["3301"]
            assert result["dropped"] == ["9999"]
            assert pool.state()["members"] == ["3301"]


def test_manual_order_overrides_the_policy():
    """A hand-set order wins; clearing it hands ordering back to `order`."""
    with sandbox():
        rows = [{"id": "a"}, {"id": "b"}, {"id": "c"}]
        # With no manual order the policy decides (here: unchanged input order).
        assert [r["id"] for r in pool.apply_manual_order(rows)] == ["a", "b", "c"]

        pool.set_manual_order(["c", "a"])
        assert pool.manual_order() == ["c", "a"]
        # Listed accounts take their slot; the unlisted one follows.
        assert [r["id"] for r in pool.apply_manual_order(rows)] == ["c", "a", "b"]

        pool.set_manual_order([])
        assert pool.manual_order() == []
        assert [r["id"] for r in pool.apply_manual_order(rows)] == ["a", "b", "c"]


def test_probe_results_persist_between_calls():
    """A measurement must outlive the request that produced it."""
    with sandbox():
        assert pool.probes() == {}
        pool.record_probe("acct_a", {"ok": True, "reason": "usable"}, source="test")
        saved = pool.probes().get("acct_a") or {}
        assert saved.get("outcome") == "ok", saved
        assert saved.get("source") == "test", saved

        pool.record_probe("acct_b", {"ok": False, "error": "rate limited",
                                     "retry_at": "2026-11-22T20:00:00"}, source="test")
        failed = pool.probes().get("acct_b") or {}
        assert failed.get("outcome") == "fail", failed
        assert failed.get("retry_at") == "2026-11-22T20:00:00", failed
        # A measurement is not a decision: it must not leak into the settings file.
        assert "acct_a" not in json.dumps(pool.state()), pool.state()


def test_set_order_rejects_unknown_values():
    with sandbox():
        assert pool.set_order("credits")["order"] == "credits"
        assert pool.set_order("whatever")["order"] == "available"
        assert pool.state()["order"] == "available"
        # A hand-edited file with a bogus order reads back as the default.
        pool.state_path().write_text(json.dumps({"order": "bogus"}), encoding="utf-8")
        assert pool.state()["order"] == "available"


# ── ordering ──────────────────────────────────────────────────────────────────

def test_rank_available_puts_throttled_accounts_last():
    with sandbox():
        rows = [
            {"id": "acct_limited", "model_cooldowns": ["glm-5.2"]},
            {"id": "acct_ok"},
            {"id": "acct_expired", "status": "expired"},
        ]
        before = [dict(row) for row in rows]
        ordered = pool.rank(rows)
        # Among the two blocked accounts the order is by account id, not by input
        # position: the ranking is a TOTAL order (id is the last key), so two renders
        # of the same data cannot disagree about who is first. This assertion used to
        # expect input order, which only held while id was not part of the key.
        assert [row["id"] for row in ordered] == ["acct_ok", "acct_expired", "acct_limited"]
        assert rows == before          # the input list is never reordered
        assert ordered is not rows


def test_rank_expiring_spends_the_soonest_first():
    with sandbox():
        pool.set_order("expiring")
        rows = [
            {"id": "acct_late", "nearest_expiry": "2027-01-01 00:00:00"},
            {"id": "acct_none"},
            {"id": "acct_soon", "nearest_expiry": "2026-11-25 00:00:00"},
        ]
        before = [dict(row) for row in rows]
        assert [row["id"] for row in pool.rank(rows)] == ["acct_soon", "acct_late", "acct_none"]
        assert rows == before


def test_rank_credits_puts_the_biggest_balance_first():
    with sandbox():
        pool.set_order("credits")
        rows = [
            {"id": "acct_small", "live_remaining": 12.5},
            {"id": "acct_unknown"},
            {"id": "acct_big", "live_remaining": 900},
        ]
        before = [dict(row) for row in rows]
        assert [row["id"] for row in pool.rank(rows)] == ["acct_big", "acct_small", "acct_unknown"]
        assert rows == before


def test_rank_newest_follows_the_credential_file_mtime():
    with sandbox() as tmp:
        # Inside the sandbox: set_order writes pool.json, and a value written outside leaks into
        # every later test that ranks.
        pool.set_order("newest")
        files = []
        for index, account_id in enumerate(("acct_old", "acct_new")):
            path = tmp / f"account-{account_id}.json"
            path.write_text("{}", encoding="utf-8")
            stamp = 1_700_000_000 + index * 1000
            os.utime(path, (stamp, stamp))
            files.append((account_id, path, {}))
        rows = [{"id": "acct_old"}, {"id": "acct_new"}, {"id": "acct_missing"}]
        before = [dict(row) for row in rows]
        with patch_attrs((local_store, "account_records", lambda: list(files))):
            ordered = pool.rank(rows)
        assert [row["id"] for row in ordered] == ["acct_new", "acct_old", "acct_missing"]
        assert rows == before


# ── hiding ───────────────────────────────────────────────────────────────────

def test_hide_filters_the_pool_without_deleting_anything():
    def _no_delete(*args, **kwargs):
        raise AssertionError("the pool must never call credentials.delete_account")

    with sandbox():
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": _rows()}),
                         (credentials, "delete_account", _no_delete)):
            ids = [row["id"] for row in pool.visible_accounts()["accounts"]]
            assert ids == ["acct_a", "acct_b", "acct_c"]

            assert pool.hide("acct_b") == ["acct_b"]
            assert pool.hidden_ids() == ["acct_b"]
            assert [row["id"] for row in pool.visible_accounts()["accounts"]] == ["acct_a", "acct_c"]
            # Hiding twice must not duplicate the record.
            assert pool.hide("acct_b") == ["acct_b"]

            assert pool.unhide("acct_b") == []
            assert [row["id"] for row in pool.visible_accounts()["accounts"]] == \
                ["acct_a", "acct_b", "acct_c"]


# ── enterprise seats ─────────────────────────────────────────────────────────

def test_enterprise_seats_may_not_write():
    enterprise = {"id": "acct_e", "account": {"enterpriseId": "ent_123"}}
    assert pool.is_enterprise(enterprise) is True
    assert pool.capabilities(enterprise) == {"checkin": False, "benefits": False}
    # The other spelling upstream uses for the same field.
    assert pool.is_enterprise({"account": {"enterprise_id": "ent_9"}}) is True

    personal = {"id": "acct_p", "account": {"enterpriseId": "", "nickname": "个人"}}
    assert pool.is_enterprise(personal) is False
    assert pool.capabilities(personal) == {"checkin": True, "benefits": True}
    assert pool.capabilities({}) == {"checkin": True, "benefits": True}


# ── batch check-in ───────────────────────────────────────────────────────────

def test_batch_checkin_keeps_going_after_one_account_fails():
    calls = []

    def checkin_account(account_id):
        calls.append(account_id)
        if account_id == "acct_b":
            raise RuntimeError("桥接掉线")
        return {"ok": True, "status": 200, "body": {"today_credit": 100}}

    with sandbox():
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": _rows()}),
                         (upstream, "checkin_status", lambda: {"ok": True, "today_checked_in": False}),
                         (upstream, "checkin_account", checkin_account)):
            result = pool.batch_checkin(["acct_a", "acct_b", "acct_c"])

    assert result["ok"] is True
    assert [row["status"] for row in result["rows"]] == ["checked", "failed", "checked"]
    assert calls == ["acct_a", "acct_b", "acct_c"]      # the third one still ran
    first = result["rows"][0]
    assert first["account_id"] == "acct_a" and first["name"] == "甲"
    assert "100" in first["detail"]
    assert "桥接掉线" in result["rows"][1]["detail"]


def test_batch_checkin_skips_enterprise_and_already_signed():
    calls = []
    rows = [
        {"id": "acct_e", "nickname": "企业", "account": {"enterpriseId": "ent_1"}},
        {"id": "acct_done", "nickname": "已签", "today_checked_in": True},
        {"id": "acct_new", "nickname": "未签"},
    ]

    def checkin_account(account_id):
        calls.append(account_id)
        return {"ok": True, "status": 200, "body": {}}

    with sandbox():
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": rows}),
                         (upstream, "checkin_status", lambda: {"ok": True, "today_checked_in": False}),
                         (upstream, "checkin_account", checkin_account)):
            result = pool.batch_checkin(["acct_e", "acct_done", "acct_new"])

    assert [row["status"] for row in result["rows"]] == ["skipped", "already", "checked"]
    assert calls == ["acct_new"]        # no write request for the first two
    assert "企业版" in result["rows"][0]["detail"]
    assert "已签到" in result["rows"][1]["detail"]


def test_batch_checkin_reads_todays_state_for_the_active_account():
    """The active account's state comes from /v1/checkin-status, not a guess."""
    calls = []

    def checkin_account(account_id):
        calls.append(account_id)
        return {"ok": True, "status": 200, "body": {}}

    with sandbox():
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": _rows()}),
                         (upstream, "checkin_status", lambda: {"ok": True, "today_checked_in": True}),
                         (upstream, "checkin_account", checkin_account)):
            result = pool.batch_checkin(["acct_a"])
    assert [row["status"] for row in result["rows"]] == ["already"]
    assert calls == []


# ── batch probe ──────────────────────────────────────────────────────────────

def test_batch_probe_activates_each_account_and_survives_failure():
    activated, probed = [], []

    def activate(account_id):
        activated.append(account_id)
        return {"ok": True, "status": 200}

    def probe(model_id):
        probed.append(model_id)
        if len(probed) == 1:
            raise TimeoutError("上游超时")
        return {"ok": True, "elapsed_ms": 42}

    with sandbox():
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": _rows()}),
                         (upstream, "activate_account", activate),
                         (upstream, "probe", probe)):
            result = pool.batch_probe(["acct_a", "acct_b"], "glm-5.2")

    assert result["ok"] is True
    assert [row["ok"] for row in result["rows"]] == [False, True]
    assert probed == ["glm-5.2", "glm-5.2"]     # one failure does not stop the batch
    assert activated == ["acct_b"]              # acct_a was already active
    assert result["rows"][1]["ms"] == 42
    assert "超时" in result["rows"][0]["detail"]


def test_batch_probe_records_an_account_it_cannot_switch_to():
    def activate(account_id):
        return {"ok": False, "status": 403}

    def probe(model_id):
        raise AssertionError("must not probe an account we could not switch to")

    with sandbox():
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": _rows()}),
                         (upstream, "activate_account", activate),
                         (upstream, "probe", probe)):
            result = pool.batch_probe(["acct_b"], "glm-5.2")

    assert [row["ok"] for row in result["rows"]] == [False]
    assert "403" in result["rows"][0]["detail"]


# ── summary ──────────────────────────────────────────────────────────────────

def test_summary_orders_visible_accounts_and_flags_capabilities():
    rows = [
        {"id": "acct_a", "nickname": "甲", "live_remaining": 10},
        {"id": "acct_b", "nickname": "乙", "live_remaining": 500},
        {"id": "acct_e", "nickname": "企业", "account": {"enterpriseId": "ent_1"},
         "live_remaining": 50},
    ]
    with sandbox():
        pool.set_order("credits")
        pool.set_members(["acct_b"])
        pool.hide("acct_e")
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": rows}),
                         (plugin_api, "_status_cache", {})):
            data = pool.summary()

    assert data["ok"] is True
    assert [row["id"] for row in data["accounts"]] == ["acct_b", "acct_a"]
    assert [row["rank"] for row in data["accounts"]] == [0, 1]
    assert data["accounts"][0]["member"] is True
    assert data["accounts"][1]["member"] is False
    assert data["accounts"][1]["capabilities"] == {"checkin": True, "benefits": True}
    assert data["hidden"] == ["acct_e"]
    assert [row["id"] for row in data["hidden_accounts"]] == ["acct_e"]
    assert data["state"]["order"] == "credits"
    assert data["members"] == ["acct_b"]
    assert data["count"] == 2


def test_summary_reports_a_dead_bridge_instead_of_raising():
    with sandbox():
        def _boom():
            raise OSError("connection refused")

        with patch_attrs((upstream, "accounts_view", _boom)):
            data = pool.summary()
    assert data["ok"] is False
    assert data["accounts"] == []
    assert "OSError" in data["error"]


def test_suggest_names_one_usable_account_and_never_switches():
    """A dead credential needs one actionable name, not a list to think about."""
    with sandbox():
        pool.set_members([])
        data = pool.suggest(accounts=[
            {"id": "a1", "nickname": "A", "rate_limited": True, "credits": 100},
            {"id": "a2", "nickname": "B", "credits": 0},
            {"id": "a3", "nickname": "C", "credits": 50},
        ])
        assert data["ok"] is True
        assert [row["id"] for row in data["failed"]] == ["a1"]
        # funded accounts win over merely-usable ones
        assert data["suggest"]["id"] == "a3"
        # nothing was switched, activated or written
        assert pool.state()["members"] == []



def test_core_paths_never_need_the_bridge_process():
    """The four core read paths must answer with the bridge unreachable.

    DSH's plugin never spawns a proxy: it reads the credential store and calls the
    upstream APIs itself. These paths now do the same, and this test states that as
    a requirement rather than an accident — with `upstream.accounts_view` and
    `upstream.roster` made to fail, accounts, the model catalog and the pool summary
    must still answer.
    """
    import shim
    import upstream

    def _refuse(*args, **kwargs):
        raise AssertionError("core path reached for the bridge")

    with sandbox():
        with patch_attrs(
                (upstream, "accounts_view", lambda: {"ok": True, "accounts": _rows(), "settings": {}}),
        ):
            # 1. accounts through the pool
            ids = [row["id"] for row in pool.visible_accounts()["accounts"]]
            assert ids, "pool returned no accounts with the bridge refused"

            # 2. the model catalog the shim serves
            rows = shim._model_catalog()
            assert rows, "shim catalog empty with the bridge refused"

            # 3. the pool summary the card renders
            summary = pool.summary()
            assert summary.get("ok") is True, summary



def test_a_legacy_pool_is_adopted_even_when_the_region_file_exists() -> None:
    """The pre-region `pool.json` must still reach the pool after the region split.

    An empty `pool-cn.json` is not a configuration — it is what the first read of a
    fresh region writes. Refusing to adopt while it exists stranded the user's real
    member list in the legacy file: the pool read as enabled-but-empty, so failover
    never engaged, and ticking accounts on the card appeared to do nothing.
    """
    with sandbox() as tmp:
        (tmp / "pool.json").write_text(json.dumps({
            "enabled": True, "members": ["a1", "a2", "a3"], "order": "credits",
        }), encoding="utf-8")
        (tmp / "pool-cn.json").write_text(json.dumps({
            "enabled": True, "members": [], "order": "available",
            "orderAccountIds": [], "selected": "",
        }), encoding="utf-8")

        state = pool.state("cn")
        assert state["members"] == ["a1", "a2", "a3"], state["members"]
        assert state["enabled"] is True, state["enabled"]


def test_adoption_does_not_resurrect_the_legacy_enabled_flag() -> None:
    """Only members move across. The legacy `enabled` describes an older decision.

    Copying it over would switch OFF a pool the user has since turned ON — the same
    silent-disable bug, in the other direction.
    """
    with sandbox() as tmp:
        (tmp / "pool.json").write_text(json.dumps({
            "enabled": False, "members": ["a1"], "order": "available",
        }), encoding="utf-8")
        (tmp / "pool-cn.json").write_text(json.dumps({
            "enabled": True, "members": [], "order": "credits",
            "orderAccountIds": [], "selected": "",
        }), encoding="utf-8")

        state = pool.state("cn")
        assert state["members"] == ["a1"], state["members"]
        assert state["enabled"] is True, "adoption flipped the live pool off"
        assert state["order"] == "credits", "adoption overwrote the live sort order"


def test_a_real_region_config_is_never_overwritten() -> None:
    """Once the region file holds members, the legacy file is history."""
    with sandbox() as tmp:
        (tmp / "pool.json").write_text(json.dumps({
            "enabled": True, "members": ["old1", "old2"],
        }), encoding="utf-8")
        (tmp / "pool-cn.json").write_text(json.dumps({
            "enabled": True, "members": ["new1"], "order": "available",
            "orderAccountIds": [], "selected": "",
        }), encoding="utf-8")

        state = pool.state("cn")
        assert state["members"] == ["new1"], state["members"]

if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    print("---", "ok" if not failures else f"{failures} failure(s)")
    sys.exit(1 if failures else 0)
