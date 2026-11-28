"""验证「删除账号」这条链是否真的生效，并且这条测试在修复被还原时必须失败。

写这个文件的原因：前三轮修复都用「参数写死为 cn 的手工调用」证明有效，而面板
从不传 region。测试必须走面板真正走的那条路——`_collect_status("")`，它调
`_accounts_for_region("")`，也就是 `upstream.accounts_view()` 那条分支。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "dashboard"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import credentials  # noqa: E402
import plugin_api  # noqa: E402
import pool  # noqa: E402

ACCOUNTS = [
    {"id": "acct_a", "nickname": "甲", "backend": "domestic",
     "auth": {"accessToken": "t", "expiresAt": 0}},
    {"id": "acct_b", "nickname": "乙", "backend": "domestic",
     "auth": {"accessToken": "t", "expiresAt": 0}},
]


def _install(monkeypatch, tmp_path):
    monkeypatch.setattr(pool, "root", lambda: tmp_path)
    monkeypatch.setattr(credentials, "load", lambda: [dict(a) for a in ACCOUNTS])
    monkeypatch.setattr(credentials, "accounts_for",
                        lambda region: [dict(a) for a in ACCOUNTS
                                        if a["backend"] == ("global" if region == "global" else "domestic")])
    monkeypatch.setattr(credentials, "active", lambda region=None: dict(ACCOUNTS[0]))
    monkeypatch.setattr(credentials, "active_id", lambda: "acct_a")


def test_hidden_account_leaves_the_unscoped_panel_list(monkeypatch, tmp_path):
    """面板请求 `/status` 不带 region，隐藏必须在那条路径上生效。"""
    _install(monkeypatch, tmp_path)
    pool.hide("acct_b", "cn")

    unscoped = plugin_api._accounts_for_region("")
    ids = [row["id"] for row in unscoped.get("accounts") or []]
    assert "acct_b" not in ids, "隐藏的账号仍在无 region 的账号表里 —— 删除按钮看起来没用"
    assert ids == ["acct_a"]


def test_hidden_account_leaves_the_scoped_panel_list(monkeypatch, tmp_path):
    _install(monkeypatch, tmp_path)
    pool.hide("acct_b", "cn")

    scoped = plugin_api._accounts_for_region("cn")
    ids = [row["id"] for row in scoped.get("accounts") or []]
    assert "acct_b" not in ids, "隐藏的账号仍在 cn 账号表里"


def test_status_payload_drops_the_hidden_account(monkeypatch, tmp_path):
    """真正渲染表格的是 `web.poolAccounts`，走一遍完整状态组装。"""
    _install(monkeypatch, tmp_path)
    pool.hide("acct_b", "cn")

    payload = plugin_api._collect_status("", "fast")
    listed = [row["id"] for row in payload.get("accounts") or []]
    assert "acct_b" not in listed
    web = payload.get("web") or {}
    pool_ids = [row.get("id") for row in web.get("poolAccounts") or []]
    assert "acct_b" not in pool_ids, "账号池表格仍然列出已删除的账号"
    hidden = (web.get("pool") or {}).get("hiddenAccounts") or []
    assert [row["id"] for row in hidden] == ["acct_b"], "已隐藏列表必须能看到它，否则无法恢复"


def test_unhide_brings_it_back(monkeypatch, tmp_path):
    _install(monkeypatch, tmp_path)
    pool.hide("acct_b", "cn")
    pool.unhide("acct_b", "cn")

    ids = [row["id"] for row in (plugin_api._accounts_for_region("") or {}).get("accounts") or []]
    assert "acct_b" in ids


def test_rotation_skips_the_hidden_account(monkeypatch, tmp_path):
    """隐藏必须同时从轮换里移除，否则删了还在花它的积分。"""
    _install(monkeypatch, tmp_path)
    pool.set_members(["acct_a", "acct_b"], "cn")
    pool.set_enabled(True, "cn")
    pool.hide("acct_b", "cn")

    import rotation

    monkeypatch.setattr(pool, "visible_accounts",
                        lambda **kw: plugin_api._accounts_for_region("cn"))
    ids = rotation.order("cn")
    assert "acct_b" not in ids, "已删除的账号仍参与自动换号"
