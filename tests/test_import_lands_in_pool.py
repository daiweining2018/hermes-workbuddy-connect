"""导入必须落进「账号池真正读的那个库」，并且池子的默认勾选要跟上。

这两个缺陷在真实使用里连着出现，症状是面板上「已导入 8 个账号」而账号池
只有 4 行、且「已选 0 / N」。它们是两个独立原因，所以各有一个测试守着：

1. `transfer.import_text` 只写 `accounts/account-*.json`，而账号池、provider、
   shim 全都读 `direct-accounts.json`。写错了库，导入「成功」但账号不存在。
2. 池子的成员表缺键时被当成「空选择」。用户从没勾过任何账号，于是新导入的
   账号永远进不了池子。
"""

from __future__ import annotations

import contextlib
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import credentials  # noqa: E402
import pool  # noqa: E402
import transfer  # noqa: E402


RECORD = {
    "access_token": "tok-" + "a" * 20,
    "refresh_token": "rt-" + "b" * 20,
    "uid": "11111111-2222-3333-4444-555555555555",
    "nickname": "导入的人",
    "domain": "www.workbuddy.cn",
    "auth_raw": {"account": {"uin": "100000000001"}, "auth": {}},
}


@contextlib.contextmanager
def sandbox():
    """把两套存储都指到临时目录，别碰真账号。

    原先这里是 ``@pytest.fixture`` + ``monkeypatch``：整套文件因此在没装 pytest 的
    机器上直接 `ModuleNotFoundError`，而仓库其它套件都是「python tests/xxx.py 也能跑」。
    一个缺包不该表现为一个红灯套件，所以换成普通 contextmanager。

    ``pool._load`` 也一起换掉：池子会读 ``pool-cn.json``，那份文件在真机上存着
    用户自己的成员勾选。不隔离它，测试在单独跑时通过、整套跑时按真机状态失败。
    """
    tmp = Path(tempfile.mkdtemp(prefix="wb-import-"))
    (tmp / "accounts").mkdir(exist_ok=True)
    originals = (credentials.store_path, transfer.accounts_dir,
                 pool.state_path, pool._load)
    credentials.store_path = lambda *a, **k: tmp / "direct-accounts.json"
    transfer.accounts_dir = lambda *a, **k: tmp / "accounts"
    pool.state_path = lambda *a, **k: tmp / "pool-cn.json"
    pool._load = lambda *a, **k: {}
    try:
        yield tmp
    finally:
        (credentials.store_path, transfer.accounts_dir,
         pool.state_path, pool._load) = originals


def test_import_lands_in_the_credential_store_the_pool_reads():
    """导入必须出现在 `credentials.load()` 里，而不只是写了几份文件。"""
    with sandbox():
        result = transfer.import_text(json.dumps([RECORD]), region="cn")

        assert result["ok"] is True, result
        assert result["saved"] == len(result["written"]) > 0

        saved = credentials.load()
        assert [str(item.get("id")) for item in saved] == ["100000000001"]
        assert saved[0]["auth"]["accessToken"] == RECORD["access_token"]
        # uin 是账号身份，不是文件名。把 `acct_` 哈希塞进来会污染 id。
        assert saved[0]["uin"] == "100000000001"
        assert not saved[0]["id"].startswith("acct_")


def test_imported_account_joins_the_pool():
    """导入完就该「已选 N / N」，否则批量报到和轮换都无从下手。"""
    with sandbox():
        transfer.import_text(json.dumps([RECORD]), region="cn")

        members = pool.reconcile()["members"]
        assert members == ["100000000001"]


def test_repeated_import_does_not_grow_the_store():
    """同一个账号导入两次要覆盖同一份，而不是叠成两条。"""
    with sandbox():
        transfer.import_text(json.dumps([RECORD]), region="cn")
        transfer.import_text(json.dumps([RECORD]), region="cn")

        assert len(credentials.load()) == 1


def test_import_collapses_a_store_that_already_has_duplicates():
    """库里已有的重复项要在下次导入时被收掉，否则面板会一直多出一行。"""
    with sandbox():
        duplicate = {
            "id": "100000000001",
            "backend": "domestic",
            "endpoint": "https://copilot.tencent.com",
            "machineId": "m",
            "uid": RECORD["uid"],
            "uin": "100000000001",
            "nickname": "旧的那条",
            "enterpriseId": "",
            "auth": {"accessToken": "stale", "refreshToken": "", "domain": "www.workbuddy.cn", "expiresAt": 0},
        }
        assert credentials.save([duplicate, dict(duplicate)])

        transfer.import_text(json.dumps([RECORD]), region="cn")

        saved = credentials.load()
        assert len(saved) == 1
        assert saved[0]["auth"]["accessToken"] == RECORD["access_token"]


def test_an_empty_members_list_survives_reconcile():
    """「全不选」是用户的明确决定，不能被默认勾选又翻回去。"""
    with sandbox():
        assert pool.set_members([]) is not False
        assert pool.reconcile()["members"] == []


def test_a_store_dupe_is_collapsed_even_without_a_reimport():
    with sandbox():
        """库里已有的重复项要在导入时被收掉，且保留 active 标记。

        面板「导入 8 个只显示 4 个」的另一半原因就是这个：同一个 id 存在两份，
        每份一行，行数和账号数对不上。收敛时若把 `active` 丢了，provider 就选不出
        默认账号，等于用一次导入换一个不能用。
        """
        base = {
            "id": "100000000001",
            "backend": "domestic",
            "endpoint": "https://copilot.tencent.com",
            "machineId": "m",
            "uid": RECORD["uid"],
            "uin": "100000000001",
            "nickname": "导入的人",
            "enterpriseId": "",
            "auth": {"accessToken": "old", "refreshToken": "", "domain": "www.workbuddy.cn", "expiresAt": 0},
            "active": True,
        }
        assert credentials.save([base, {**base, "active": False}])

        transfer.import_text(json.dumps([RECORD]), region="cn")

        saved = credentials.load()
        assert len(saved) == 1
        assert saved[0]["active"] is True, "收敛重复项时不能把活动账号标记丢掉"


def test_region_gate_still_refuses_the_wrong_region():
    """区域闸门不能被这次改动带松：境外凭据不许进国内库。"""
    with sandbox():
        result = transfer.import_text(json.dumps([RECORD]), region="global")

        assert result["ok"] is False
        assert result["saved"] == 0
        assert credentials.load() == []


# ------------------------------------------------------------------ 自动去重


def _entry(uin: str, nickname: str, *, token: str = "tok", active: bool = False) -> dict:
    return {
        "id": uin,
        "backend": "domestic",
        "endpoint": "https://copilot.tencent.com",
        "machineId": "m-" + uin,
        "uid": "uid-" + uin,
        "uin": uin,
        "nickname": nickname,
        "enterpriseId": "",
        "auth": {"accessToken": token, "refreshToken": "", "domain": "www.workbuddy.cn", "expiresAt": 0},
        "active": active,
    }


def test_reading_the_store_collapses_duplicates_by_itself():
    with sandbox():
        """重复项不用等下一次导入，读的时候就该消失。

        用户只加了 8 个账号，面板却显示 14 行——重复是历史写入留下的，不是新导入
        造成的。只有在读取时收敛，面板数字才会自己变对，不需要用户再导一次。
        """
        assert credentials.save([
            _entry("1001", "甲", active=True),
            _entry("1002", "乙"),
            _entry("1001", "甲"),      # 同一个账号的第二份
            _entry("1002", "乙"),
        ])

        assert len(credentials.load()) == 2


def test_collapse_treats_acct_hash_ids_as_the_same_account():
    with sandbox():
        """早期导入把 `acct_<hash>` 写进了 uin，那是文件名不是身份。

        同一账号的 `id=acct_xxx` 与 `id=<uin>` 必须并成一条，否则永远多一行。
        """
        legacy = {
            "id": "acct_deadbeef",
            "backend": "domestic",
            "endpoint": "https://copilot.tencent.com",
            "machineId": "m",
            "uid": "uid-1001",
            "uin": "acct_deadbeef",   # 被污染的 uin
            "nickname": "甲",
            "enterpriseId": "",
            "auth": {"accessToken": "old-token", "refreshToken": "", "domain": "www.workbuddy.cn", "expiresAt": 0},
        }
        good = _entry("1001", "甲", token="new-token")

        merged, removed = credentials.collapse([legacy, good])

        assert removed == 1
        assert len(merged) == 1
        # 身份键要落回真 uin；`acct_` 绝不能被当成 uin 保留下来。
        assert merged[0]["uin"] == "1001"
        assert merged[0]["id"] == "1001"


def test_collapse_keeps_the_live_token_over_a_stale_one():
    """两份记录都有 token 时留活动账号那份，别把已登录的那份丢掉。"""
    with sandbox():
        stale = _entry("1001", "甲", token="stale", active=False)
        live = _entry("1001", "甲", token="live", active=True)

        merged, _ = credentials.collapse([stale, live])

        assert merged[0]["auth"]["accessToken"] == "live"
        assert merged[0]["active"] is True


def test_the_pool_lists_exactly_the_real_accounts():
    """池子的行数必须等于真实账号数——这是用户报的那个数的直接断言。"""
    with sandbox():
        credentials.save([_entry("1001", "甲"), _entry("1002", "乙"),
                          _entry("1001", "甲"), _entry("1002", "乙")])

        assert pool.summary()["count"] == 2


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
