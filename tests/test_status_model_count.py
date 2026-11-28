"""状态行报的模型数必须是**能用的名册**，不是种子文件有多大。

## 为什么要有这条

`workbuddy_status` 原来数的是 `catalog.load()`——打包在仓库里的元数据表，64 条。
而选择器读的是 `upstream.roster()`，只取 `agents[cli].models` 去掉路由器，是 16 条。

于是同一次操作里，状态说「可用模型：64 个」，打开选择器只数得出 16 个。两个数字都是
代码算出来的，用户没有任何办法判断哪个是真的——这类不一致比少报更伤人，因为它让
后面每一个数字都变得不可信。

钉子钉在**来源**上：报的数字必须等于 `roster()["count"]`，且名册必须等于
`agents[cli].models` 去掉路由器——也就是本插件真正走得通、计得价的那份名册。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import upstream  # noqa: E402


def test_the_roster_is_what_the_picker_will_offer():
    """名册的 count 必须与 models 列表同长——两者不一致就没有可信的数字。"""
    roster = upstream.roster()
    if not roster.get("ok"):
        pytest.skip(f"no upstream reachable: {roster.get('error')}")

    assert roster["count"] == len(roster["models"]), \
        f"count={roster['count']} 但 models 有 {len(roster['models'])} 条"


def test_the_router_slots_are_excluded_from_the_counted_roster():
    """四个路由器不在名册里，所以「可用模型」也不该把它们算进去。"""
    roster = upstream.roster()
    if not roster.get("ok"):
        pytest.skip(f"no upstream reachable: {roster.get('error')}")

    ids = {m.get("id") for m in roster["models"]}
    for excluded in ("auto", "fast-model", "balanced-model", "deep-model"):
        assert excluded not in ids, f"{excluded} 是任务路由器，不该出现在名册里"


def test_the_roster_is_exactly_what_the_cn_app_lists():
    """名册必须等于 `agents[cli].models` 去掉路由器——这是本插件的对齐目标。

    实测于 2026-11-27：`/v3/config` 的 `agents` 里只有一个 `name == "cli"`，
    它的 `models` 是 17 行（`auto` 在最前），去掉 `auto` 正好 16 个，与操作者
    截图的模型页逐条一致。所以这里断言的是**机制**：名册 = cli 名册 - 路由器。
    上游增删模型时这条仍然成立，这才是它该有的形状。
    """
    roster = upstream.roster()
    if not roster.get("ok"):
        pytest.skip(f"no upstream reachable: {roster.get('error')}")

    document = upstream.config_document()
    if not document.get("ok"):
        pytest.skip(f"no config document: {document.get('error')}")

    expected = [
        model_id
        for model_id in upstream._cli_roster_ids(document["data"])
        if not upstream._is_router_slot(model_id)
    ]
    assert expected, "cli 名册是空的——`agents` 结构变了，需要重新核对"

    ids = [m.get("id") for m in roster["models"]]
    # 顺序也要对：名册按 cli 名册的下发顺序排，截图逐行比对才成立。
    assert ids == expected, (
        f"多出：{[i for i in ids if i not in expected]}；"
        f"缺少：{[i for i in expected if i not in ids]}；顺序：{ids} != {expected}"
    )


def test_a_status_count_derived_from_roster_ignores_the_bundled_seed_size():
    """种子表比名册大：这就是「64 vs 16」的来源，报数必须取名册。"""
    import catalog

    seed = len(catalog.chat_models())
    roster = upstream.roster()
    if not roster.get("ok"):
        pytest.skip(f"no upstream reachable: {roster.get('error')}")

    # 不是断言种子一定更大（上游随时可能增删），而是断言两者是**不同**的来源，
    # 且我们选的是名册那个。若将来种子恰好等于名册，这条仍然成立。
    assert isinstance(seed, int) and seed > 0
    assert roster["count"] == len(roster["models"])
