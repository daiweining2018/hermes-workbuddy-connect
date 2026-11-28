"""积分包按名聚合 + 渠道救援第一级（system 头）。

两个模块各钉两条纪律：

* `upstream._group_packages` 把「20 个同名包」折成一行，但**不许**把同名不同类的包
  合并——那会让合并行挑一个到期日冒充全部。
* `channel_rescue.apply` 只碰 system，且必须幂等。它是救援，不是请求改写：正常请求
  一个字节都不该变。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import channel_rescue  # noqa: E402
import upstream  # noqa: E402


# ── 积分包聚合 ──────────────────────────────────────────────────────────────


def test_the_same_pack_name_collapses_into_one_row():
    """真实测到的形状：19 个包，只有 2 个不同名字。"""
    packages = [
        {"name": "运营裂变包", "kind": "bonus_pack", "remaining": 100.0,
         "expires_at": 1000.0, "expires_at_ms": 1_000_000},
    ] * 19 + [
        {"name": "个人体验版", "kind": "trial", "remaining": 500.0,
         "expires_at": 2000.0, "expires_at_ms": 2_000_000},
    ]

    groups = upstream._group_packages(packages)

    assert len(groups) == 2, f"19+1 个包应当折成 2 行，实际 {len(groups)}"
    bulk = next(g for g in groups if g["name"] == "运营裂变包")
    assert bulk["count"] == 19
    assert bulk["remaining"] == 1900.0


def test_division_is_by_name_and_kind_not_name_alone():
    """同名不同类必须分开：一个会周期刷新，一个到期即止，合并会挑错日期。"""
    packages = [
        {"name": "套餐积分", "kind": "subscription", "remaining": 500.0,
         "expires_at": 1000.0, "expires_at_ms": 1_000_000},
        {"name": "套餐积分", "kind": "bonus_pack", "remaining": 100.0,
         "expires_at": 9000.0, "expires_at_ms": 9_000_000},
    ]

    groups = upstream._group_packages(packages)

    assert len(groups) == 2, "同名但 SubProductCode 不同，不能合并"


def test_a_group_reports_the_soonest_deadline_and_flags_disagreement():
    packages = [
        {"name": "包", "kind": "k", "remaining": 50.0, "expires_at": 3000.0, "expires_at_ms": 3_000_000},
        {"name": "包", "kind": "k", "remaining": 50.0, "expires_at": 1000.0, "expires_at_ms": 1_000_000},
        {"name": "包", "kind": "k", "remaining": 50.0, "expires_at": 2000.0, "expires_at_ms": 2_000_000},
    ]

    group = upstream._group_packages(packages)[0]

    assert group["count"] == 3
    assert group["soonest_expiry_at"] == 1000.0, "组内最近到期才是该显示的那个"
    assert group["deadlines_differ"] is True, "三个日期不同，必须标出来，不能假装一个"


def test_one_deadline_does_not_get_flagged_as_differing():
    packages = [
        {"name": "包", "kind": "k", "remaining": 50.0, "expires_at": 1000.0, "expires_at_ms": 1_000_000},
        {"name": "包", "kind": "k", "remaining": 50.0, "expires_at": 1000.0, "expires_at_ms": 1_000_000},
    ]

    group = upstream._group_packages(packages)[0]

    assert group["deadlines_differ"] is False


def test_a_nameless_pack_still_counts_its_credits():
    """没名字不等于没额度：不能因为画不出名字就把钱丢了。"""
    groups = upstream._group_packages(
        [{"name": "", "kind": "", "remaining": 42.0, "expires_at": None, "expires_at_ms": None}]
    )

    assert len(groups) == 1
    assert groups[0]["remaining"] == 42.0
    assert groups[0]["name"] == ""


def test_nameless_packs_do_not_collapse_into_each_other():
    """两个未命名包不是「同一个包」，合成一行会编造出一个假到期日。"""
    groups = upstream._group_packages([
        {"name": "", "kind": "", "remaining": 300.0, "expires_at": 1000.0, "expires_at_ms": 1_000_000},
        {"name": "", "kind": "", "remaining": 700.0, "expires_at": 8000.0, "expires_at_ms": 8_000_000},
    ])

    assert len(groups) == 2, f"未命名包必须各自成行，实际 {len(groups)}"
    amounts = sorted(g["remaining"] for g in groups)
    assert amounts == [300.0, 700.0], "每一笔额度都要单独可见"


# ── 渠道救援：第一级只动 system ────────────────────────────────────────────


def test_rescue_heads_only_system_and_leaves_every_other_role_byte_identical():
    body = {
        "model": "glm-5.3",
        "messages": [
            {"role": "system", "content": "You are a coding agent powered by the X model."},
            {"role": "user", "content": "帮我改一个函数"},
            {"role": "assistant", "content": "好的，先看看你现在怎么写的。"},
        ],
    }
    original_user = body["messages"][1]["content"]
    original_assistant = body["messages"][2]["content"]

    changed = channel_rescue.apply(body)

    assert changed is not None
    assert changed["messages"][0]["content"].startswith(channel_rescue.NEUTRAL_HEAD)
    assert changed["messages"][1]["content"] == original_user, "user 一个字节都不能动"
    assert changed["messages"][2]["content"] == original_assistant, "assistant 一个字节都不能动"


def test_apply_is_idempotent_so_a_retry_cannot_stack_heads():
    body = {"messages": [{"role": "system", "content": "规则。"}]}

    channel_rescue.apply(body)
    once = body["messages"][0]["content"]
    second = channel_rescue.apply(body)

    assert second is None, "已加过头就不能再加，否则重试会把 system 越滚越长"
    assert body["messages"][0]["content"] == once


def test_no_system_message_means_this_level_cannot_help():
    body = {"messages": [{"role": "user", "content": "只有一句话"}]}

    assert channel_rescue.apply(body) is None


def test_parts_are_headed_and_non_text_parts_survive():
    body = {"messages": [{"role": "system", "content": [
        {"type": "text", "text": "规则一"},
        {"type": "image_url", "image_url": {"url": "http://x/y.png"}},
    ]}]}

    changed = channel_rescue.apply(body)

    assert changed is not None
    parts = changed["messages"][0]["content"]
    assert isinstance(parts, list)
    assert parts[0]["text"].startswith(channel_rescue.NEUTRAL_HEAD)
    assert parts[1]["type"] == "image_url", "非文本 part 必须原样保留"


def test_the_neutral_head_is_not_itself_a_banned_phrase():
    """`You are a helpful assistant.` 是被点名过的开头（#98），不能拿它当解药。"""
    lowered = channel_rescue.NEUTRAL_HEAD.lower()
    assert "you are" not in lowered
    assert "helpful assistant" not in lowered


def test_describe_says_which_parts_it_touched_and_what_it_left_alone():
    body = {"messages": [{"role": "system", "content": "规则。"},
                         {"role": "assistant", "content": "回答。"}]}
    before = json.loads(json.dumps(body))
    headed = channel_rescue.apply(body)
    assert headed is not None

    report = channel_rescue.describe(before, headed)

    assert report["level"] == "system_head"
    assert report["headed_system_parts"] == 1
    assert "assistant" in report["untouched_roles"]
