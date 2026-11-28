"""Offline tests for the daily-done store and credential health.

No bridge, no network, no credits spent: ``upstream.accounts_view``/``checkin_status``/
``checkin_account`` are stubs, and the daily-done file is redirected to a
throwaway directory, so the real ``~/.workbuddy2api/daily-done.json`` is never
touched.

Run with ``pytest`` or directly: ``python tests/test_daily_done.py``.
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
import local_store  # noqa: E402
import upstream  # noqa: E402
import daily_done  # noqa: E402
import pool  # noqa: E402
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



@contextlib.contextmanager
def sandbox():
    """Point the store (and the pool's own files) at a throwaway directory.

    `daily_done.path` takes `(at, region)` now, so the replacement has to honour
    region as well — a lambda that ignored it would silently make both regions
    share one file and hide a regression in the isolation this store now has.
    """
    tmp = Path(tempfile.mkdtemp(prefix="wb-daily-"))
    # `pool.root` included: the legacy pool.json adoption reads it directly, so without
    # this the test picks up the user's REAL pre-region settings whenever that file
    # exists — which made this file pass alone and fail in a full run.
    originals = (daily_done.path, pool.state_path, pool.hidden_path, pool.root)
    pool.root = lambda: tmp

    def fake_path(at=None, region=None):
        slug = str(region or "cn").strip().lower()
        name = "daily-done.json" if slug == "cn" else f"daily-done.{slug}.json"
        base = Path(at) if at is not None else tmp
        return base / name

    daily_done.path = fake_path
    pool.state_path = lambda region=None: tmp / f"pool-{pool.normalize_region(region)}.json"
    pool.hidden_path = lambda region=None: tmp / f"pool-hidden-{pool.normalize_region(region)}.json"
    try:
        yield tmp
    finally:
        daily_done.path, pool.state_path, pool.hidden_path, pool.root = originals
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
    """Two plain accounts; ``acct_a`` is the one the bridge is serving."""
    return [
        {"id": "acct_a", "nickname": "甲", "active": True},
        {"id": "acct_b", "nickname": "乙"},
    ]


def _write(tmp: Path, data) -> Path:
    path = tmp / "daily-done.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


# ── the store ────────────────────────────────────────────────────────────────

def test_a_record_from_another_day_reads_as_empty():
    """The local day is the key: yesterday's check-in must not suppress today's."""
    with sandbox() as tmp:
        _write(tmp, {"day": "2000-01-01", "checkin": ["acct_a"]})
        assert daily_done.load()["checkin"] == []
        assert daily_done.is_done("checkin", "acct_a") is False
        assert daily_done.done_ids("checkin") == []

        # ... and the same happens to a record that ages out after being written.
        daily_done.mark_done("checkin", "acct_a")
        assert daily_done.is_done("checkin", "acct_a") is True
        stale = json.loads((tmp / "daily-done.json").read_text(encoding="utf-8"))
        stale["day"] = "2000-01-01"
        _write(tmp, stale)
        assert daily_done.is_done("checkin", "acct_a") is False


def test_a_broken_file_reads_as_empty_instead_of_raising():
    with sandbox() as tmp:
        (tmp / "daily-done.json").write_text("{not json", encoding="utf-8")
        assert daily_done.load()["checkin"] == []
        assert daily_done.is_done("checkin", "acct_a") is False
        (tmp / "daily-done.json").write_text("[]", encoding="utf-8")
        assert daily_done.done_ids("checkin") == []


def test_mark_done_then_is_done_and_marks_are_deduped():
    with sandbox() as tmp:
        assert daily_done.is_done("checkin", "acct_a") is False
        daily_done.mark_done("checkin", "acct_a")
        daily_done.mark_done("checkin", "acct_a")      # a second path reporting it
        daily_done.mark_done("checkin", "acct_b")
        assert daily_done.is_done("checkin", "acct_a") is True
        assert daily_done.done_ids("checkin") == ["acct_a", "acct_b"]

        raw = json.loads((tmp / "daily-done.json").read_text(encoding="utf-8"))
        assert raw["day"] == daily_done.today()
        assert raw["checkin"] == ["acct_a", "acct_b"]
        # The future kinds are already in the shape, so no migration is needed.
        assert raw["redeem"] == [] and raw["activity"] == []
        assert daily_done.is_done("redeem", "acct_a") is False

        daily_done.clear("checkin")
        assert daily_done.done_ids("checkin") == []
        daily_done.mark_done("redeem", "acct_a")
        daily_done.clear()
        assert daily_done.done_ids("redeem") == []


def test_the_store_holds_account_ids_and_nothing_else():
    """A credential must never be persisted, even if a caller hands one over."""
    token = "eyJhbGciOiJIUzI1NiJ9." + "x" * 400
    with sandbox() as tmp:
        daily_done.mark_done("checkin", "acct_a")
        daily_done.mark_done("checkin", token)          # refused: far too long
        daily_done.mark_done("checkin", "  ")           # refused: blank
        raw = (tmp / "daily-done.json").read_text(encoding="utf-8")
        lowered = raw.lower()
        for word in ("token", "bearer", "secret", "password", "access", "refresh"):
            assert word not in lowered, word
        assert token not in raw
        assert json.loads(raw)["checkin"] == ["acct_a"]


# ── batch check-in uses the store ────────────────────────────────────────────

def test_a_local_mark_skips_the_bridge_entirely():
    """A hit in the local record must not even ask upstream what today looks like."""
    calls = {"status": 0, "checkin": []}

    def checkin_status():
        calls["status"] += 1
        return {"ok": True, "today_checked_in": False}

    def checkin_account(account_id):
        calls["checkin"].append(account_id)
        return {"ok": True, "status": 200, "body": {}}

    with sandbox():
        daily_done.mark_done("checkin", "acct_a")
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": _rows()}),
                         (upstream, "checkin_status", checkin_status),
                         (upstream, "checkin_account", checkin_account)):
            result = pool.batch_checkin(["acct_a"])

    assert [row["status"] for row in result["rows"]] == ["already"]
    assert calls == {"status": 0, "checkin": []}      # acct_a is active: the old
    assert "本地记录" in result["rows"][0]["detail"]   # path would have asked here


def test_a_successful_checkin_is_written_to_the_store():
    with sandbox():
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": _rows()}),
                         (upstream, "checkin_status", lambda: {"ok": True, "today_checked_in": False}),
                         (upstream, "checkin_account",
                          lambda _id: {"ok": True, "status": 200, "body": {"today_credit": 100}})):
            result = pool.batch_checkin(["acct_b"])

        assert [row["status"] for row in result["rows"]] == ["checked"]
        assert daily_done.is_done("checkin", "acct_b") is True


def test_an_upstream_already_signed_answer_is_written_to_the_store():
    """The write did not happen, but the day's points are earned — record it."""
    with sandbox():
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": _rows()}),
                         (upstream, "checkin_status", lambda: {"ok": True, "today_checked_in": False}),
                         (upstream, "checkin_account",
                          lambda _id: {"ok": False, "status": 400, "body": {"detail": "今天已签到"}})):
            result = pool.batch_checkin(["acct_b"])

        assert [row["status"] for row in result["rows"]] == ["already"]
        assert "已签到" in result["rows"][0]["detail"]
        assert daily_done.is_done("checkin", "acct_b") is True


def test_a_real_failure_is_not_written_to_the_store():
    with sandbox():
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": _rows()}),
                         (upstream, "checkin_status", lambda: {"ok": True, "today_checked_in": False}),
                         (upstream, "checkin_account",
                          lambda _id: {"ok": False, "status": 401, "body": {"detail": "unauthorized"}})):
            result = pool.batch_checkin(["acct_b"])

        assert [row["status"] for row in result["rows"]] == ["failed"]
        assert daily_done.is_done("checkin", "acct_b") is False


def test_a_second_batch_on_the_same_day_sends_no_request():
    calls = []

    def checkin_account(account_id):
        calls.append(account_id)
        return {"ok": True, "status": 200, "body": {}}

    with sandbox():
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": _rows()}),
                         (upstream, "checkin_status", lambda: {"ok": True, "today_checked_in": False}),
                         (upstream, "checkin_account", checkin_account)):
            first = pool.batch_checkin(["acct_a", "acct_b"])
            second = pool.batch_checkin(["acct_a", "acct_b"])

    assert [row["status"] for row in first["rows"]] == ["checked", "checked"]
    assert [row["status"] for row in second["rows"]] == ["already", "already"]
    assert calls == ["acct_a", "acct_b"]          # the second batch sent nothing


# ── credential health: refused is not signed out ────────────────────────────

def test_a_refused_credential_is_rejected_not_signed_out():
    rows = [
        {"id": "acct_rejected", "nickname": "被拒", "token_valid": False},
        {"id": "acct_ok", "nickname": "正常", "token_valid": True},
        {"id": "acct_quiet", "nickname": "没说话"},
    ]
    with sandbox():
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": rows}),
                         (local_store, "account_records", lambda: [])):
            health = pool.credential_health()

    assert health["ok"] is True
    assert health["rejected"] == ["acct_rejected"]
    assert health["signed_out"] is False
    assert health["unknown"] == ["acct_quiet"]    # no signal is not a refusal
    assert health["total"] == 3
    assert "重新登录" in health["recovery"]


def test_a_row_without_a_token_is_signed_out_not_rejected():
    rows = [{"id": "acct_gone", "nickname": "没令牌"}]
    files = [("acct_gone", Path("account-acct_gone.json"), {"auth": {}})]
    with sandbox():
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": rows}),
                         (local_store, "account_records", lambda: list(files))):
            health = pool.credential_health()

    assert health["rejected"] == []
    assert health["signed_out"] is True
    assert "登录" in health["recovery"]


def test_no_accounts_at_all_is_signed_out():
    with sandbox():
        with patch_attrs((upstream, "accounts_view", lambda: {"ok": True, "accounts": []}),
                         (local_store, "account_records", lambda: [])):
            health = pool.credential_health()

    assert health["ok"] is True
    assert health["rejected"] == []
    assert health["signed_out"] is True
    assert health["total"] == 0
    assert "登录" in health["recovery"]


def test_an_unreadable_pool_is_an_error_not_a_signed_out_login():
    def _boom():
        raise OSError("connection refused")

    with sandbox():
        with patch_attrs((upstream, "accounts_view", _boom)):
            health = pool.credential_health()

    assert health["ok"] is False
    assert health["rejected"] == []
    assert health["signed_out"] is False       # the bridge is down, nobody is out
    assert "桥接" in health["recovery"]


def test_regions_are_independent():
    """A CN check-in must not mark a global account done, and both can sign today.

    One flat file shared one array across both regions, so signing one silently
    suppressed the other — upstream gives each region its own daily limit.
    """
    import tempfile

    import daily_done as dd

    with tempfile.TemporaryDirectory() as tmp:
        # The CN side keeps the original filename, so an existing store survives.
        assert dd.path(tmp).name == "daily-done.json"
        assert dd.path(tmp, "global").name == "daily-done.global.json"

        dd.mark_done("checkin", "acct_cn", at=tmp)
        dd.mark_done("checkin", "acct_gl", at=tmp, region="global")

        assert dd.done_ids("checkin", at=tmp) == ["acct_cn"]
        assert dd.done_ids("checkin", at=tmp, region="global") == ["acct_gl"]
        assert dd.is_done("checkin", "acct_gl", at=tmp) is False
        assert dd.is_done("checkin", "acct_gl", at=tmp, region="global") is True

        # Clearing one region leaves the other alone.
        dd.clear("checkin", at=tmp, region="global")
        assert dd.done_ids("checkin", at=tmp) == ["acct_cn"]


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
