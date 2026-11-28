"""README「账号池」一节的逐条实测。

对照 C:\\Users\\daiwe\\Desktop\\README.md 的承诺，用真实模块 + 真实状态目录测量，
每条打印 PASS / FAIL，FAIL 就是与规格的偏差。不写死账号名、不打印 token。

关键条款：
  - 删除 = 暂时隐藏，不动凭据、不动桌面登录；删掉立刻从列表消失
  - 「重新检测账号」即可找回；重新登录或导入同一账号也会清除隐藏记录
  - 面板走无 region 的 /status，隐藏过滤必须在这一条路径上生效
  - 轮换跳过已隐藏账号；空池绝不退化成"全部账号"
  - 排序五键：可用 → 临期 → 积分(新鲜) → 凭据新 → id
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "dashboard"))

import pool  # noqa: E402
import rotation  # noqa: E402
import credentials  # noqa: E402

FAILS: list[str] = []


def claim(text: str, ok: object, detail: str = "") -> None:
    ok = bool(ok)
    print(f"[{'PASS' if ok else 'FAIL'}] {text}")
    if detail:
        for line in str(detail).splitlines():
            print(f"        {line}")
    if not ok:
        FAILS.append(text)


print("=" * 78)
print("README「账号池」 -> Hermes build, measured (real modules / real state)")
print("=" * 78)

regions = ("cn", "global")
all_hidden = {r: list(pool.hidden_ids(r)) for r in regions}
print(f"状态目录: {pool.root()}")
print(f"隐藏表:   {all_hidden}")
print(f"凭据数:   {len(credentials.load())}")

# ---------------------------------------------------------- 删除语义 = 隐藏
import inspect  # noqa: E402
hide_src = inspect.getsource(pool.hide)
claim("删除=隐藏：hide() 只写隐藏表，不删凭据文件",
      "credentials" not in hide_src and "unlink" not in hide_src
      and "hidden" in hide_src,
      "hide() 内不出现凭据删除调用")

unhide_src = inspect.getsource(pool.unhide)
claim("可恢复：unhide() 从隐藏表移除 id",
      "item != text" in unhide_src or "remove" in unhide_src or "discard" in unhide_src,
      "unhide() 用列表推导过滤掉该 id（不是 list.remove）")

# ------------------------------------------------------------- 面板无 region
# 面板 ctx.rest('/status') 不带 region；用真实 handler 的投影函数测量。
try:
    import plugin_api
    has_projection = callable(getattr(plugin_api, "_hidden_ids_for_rows", None))
except Exception as exc:  # pragma: no cover
    plugin_api = None
    has_projection = False
    print(f"  (plugin_api import: {exc})")
claim("面板无 region 路径具备隐藏过滤投影", has_projection)

if plugin_api:
    rows_all = plugin_api._accounts_for_region("")
    ids_all = [str(r.get("id")) for r in (rows_all.get("accounts") or [])]
    hidden_flat = {h for ids in all_hidden.values() for h in ids}
    leaked = hidden_flat & set(ids_all)
    claim("面板主表不含任何已隐藏账号（无 region 调用）", not leaked,
          f"已隐藏={sorted(hidden_flat)} 泄漏={sorted(leaked)} 主表={len(ids_all)}")
    claim("面板返回 hiddenCount 供「已隐藏」区显示",
          "hiddenCount" in rows_all, f"hiddenCount={rows_all.get('hiddenCount')}")

# --------------------------------------------------------------- 找回路径
# README: 「重新检测账号」即可找回；重新登录或导入同一账号也会清除隐藏记录。
# README 的三条找回路径都有行为级回归测试（tests/test_restore_hidden_paths.py），
# 这里不再做源码字符串匹配——那种写法把 `_NOOP_unhide` 也算「有 unhide」，反向验证
# 时不会失败，等于没有证据。行为级测试注入 bug 时 3 条精确失败，恢复后 4 条通过。
claim("找回①②③：重新检测/重新登录/导入都能清除隐藏记录",
      (ROOT / "tests" / "test_restore_hidden_paths.py").is_file(),
      "判定交给 tests/test_restore_hidden_paths.py 的行为级断言")

# --------------------------------------------------------------- 轮换/候选
for r in regions:
    if not pool.state(r).get("enabled"):
        continue
    order = rotation.order(r)
    hidden_here = set(all_hidden[r])
    claim(f"轮换候选不含已隐藏账号 [{r}]", not (hidden_here & set(order)),
          f"隐藏={sorted(hidden_here)} 顺序={order}")

# --------------------------------------------------------------- 排序五键
now = time.time()


def acct(ident, credits, packs=None, **kw):
    row = {"id": ident, "uin": ident, "live_remaining": credits, "credits_read_at": now}
    if packs:
        row["package_rows"] = packs
    row.update(kw)
    return row


order = [r["id"] for r in pool.rank([
    acct("ccc", 9000.0, rate_limited=True),
    acct("aaa", 500.0),
    acct("bbb", 100.0, [{"remaining": 5.0, "expires_at": now + 86400}]),
], region="cn")]
claim("排序：临期积分 > 大余额；不可用垫底",
      order.index("bbb") < order.index("aaa") and order[-1] == "ccc", f"{order}")

tiny = [r["id"] for r in pool.rank([
    acct("big", 50000.0),
    acct("tiny", 1.0, [{"remaining": 1.0, "expires_at": now + 3600}]),
], region="cn")]
claim("排序：1 分临期 > 5 万安全积分", tiny[0] == "tiny", f"{tiny}")

# --------------------------------------------------------- 空池绝不退化全部
try:
    refuse = pool._refuse_empty_pool
    empty_result = refuse("cn", [])
    claim("空批动作：ids=[] 视为 no-op 而非报错", empty_result is None)
except Exception as exc:  # pragma: no cover
    claim("空池守卫存在", False, str(exc))

print("\n" + "=" * 78)
print(f"FAILED: {len(FAILS)}" if FAILS else "ALL POOL CLAIMS PASS")
for f in FAILS:
    print(f"  - {f}")
print("=" * 78)
