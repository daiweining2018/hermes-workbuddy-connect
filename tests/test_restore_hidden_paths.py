"""README「删除 = 隐藏 + 可找回」的行为级回归测试。

skill 规则：测试必须能失败。每条都真实调用生产函数（路由 / save / import_text），
把磁盘 IO monkeypatch 成内存操作，断言隐藏记录的状态变化——不是源码字符串匹配。

README 原文：
  「删除只删插件自己存的那份，并把这个账号暂时隐藏……点「重新检测账号」
   即可找回（重新登录或导入同一账号也会清除隐藏记录）」
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))

import credentials  # noqa: E402
import login  # noqa: E402
import pool  # noqa: E402
import transfer  # noqa: E402
from dashboard import plugin_api  # noqa: E402


@contextlib.contextmanager
def sandbox():
    """把凭据库与隐藏表都指到临时目录；不碰真账号。"""
    tmp = Path(tempfile.mkdtemp(prefix="wb-restore-"))
    (tmp / "accounts").mkdir(exist_ok=True)
    originals = (credentials.store_path, credentials.load, transfer.accounts_dir,
                 pool.hidden_path, pool.state_path)
    credentials.store_path = lambda *a, **k: tmp / "direct-accounts.json"
    credentials.load = lambda *a, **k: []
    transfer.accounts_dir = lambda *a, **k: tmp / "accounts"
    pool.hidden_path = lambda region=None: tmp / f"pool-hidden-{pool.normalize_region(region or 'cn')}.json"
    pool.state_path = lambda *a, **k: tmp / "pool-cn.json"
    # 注意：不要 patch pool._load —— hidden_ids() 靠它把刚写进去的文件读回来。
    try:
        yield tmp
    finally:
        (credentials.store_path, credentials.load, transfer.accounts_dir,
         pool.hidden_path, pool.state_path) = originals


def test_rescan_restores_hidden_accounts(monkeypatch):
    """点「重新检测账号」后，隐藏表清空、账号回到面板。"""
    with sandbox():
        pool.hide("acct_hidden", "cn")
        assert "acct_hidden" in pool.hidden_ids("cn")

        # 让 seed() 不碰真实磁盘，其余逻辑（含清隐藏）走真实生产代码
        monkeypatch.setattr(credentials, "seed", lambda force=False: {"ok": True, "added": 0})

        result = asyncio.run(plugin_api.accounts_refresh({"region": "cn"}))

        assert "acct_hidden" in result["restored"]
        assert "acct_hidden" not in pool.hidden_ids("cn")


def test_rescan_returns_restored_ids_even_when_nothing_hidden(monkeypatch):
    """空隐藏表时 restored=[]，不能报错或误改状态。"""
    with sandbox():
        monkeypatch.setattr(credentials, "seed", lambda force=False: {"ok": True, "added": 0})
        result = asyncio.run(plugin_api.accounts_refresh({"region": "cn"}))
        assert result["restored"] == []


def test_relogin_restores_hidden_account(monkeypatch):
    """重新登录同一账号后，该账号的隐藏记录被清除。"""
    with sandbox():
        account_id = "100000000002"
        pool.hide(account_id, "cn")
        assert account_id in pool.hidden_ids("cn")

        # save() 写凭据文件；monkeypatch 成不写盘（真实签名是 save(accounts)）
        monkeypatch.setattr(credentials, "save", lambda accounts: True)

        result = login.save("domestic", {"accessToken": "token-for-test-only"},
                            {"uin": account_id, "nickname": "tester"})
        assert result["ok"] is True, result
        assert account_id not in pool.hidden_ids("cn")


def test_import_restores_hidden_account():
    """导入同一账号后，隐藏记录被清除（README 明说的第三条找回路径）。"""
    with sandbox():
        account_id = "100000000001"
        pool.hide(account_id, "cn")
        assert account_id in pool.hidden_ids("cn")

        record = {
            "access_token": "tok-" + "c" * 20,
            "refresh_token": "rt-" + "d" * 20,
            "uid": "11111111-2222-3333-4444-555555555555",
            "nickname": "tester",
            "domain": "www.workbuddy.cn",
            "auth_raw": {"account": {"uin": account_id}, "auth": {}},
        }
        result = transfer.import_text(json.dumps([record]), region="cn")
        assert result["ok"] is True, result
        assert account_id not in pool.hidden_ids("cn")
