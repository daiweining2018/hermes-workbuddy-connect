"""渠道救援，第一级：只给 system 加中性头（对应上游 `forceSystemHead`, 5.31.8）。

## 这一级为什么能单独存在

网关对每条被扫消息做两件事：开头做**前缀**匹配，正文做**精确子串**匹配（#125 实测）。
`11128` 就是「这条消息的开头像另一个客户端」。把受扫内容挪离 offset 0，前缀那一关
自然失配——而这件事**与具体指纹无关**，所以名单增减不影响它。

上游把救援拆成三级：`forceSystemHead`（只 system）→ 两级零宽扰动 →
`forceNeutralHead`（全角色盲补）。本模块**只实现第一级**，理由写在下面「为什么不做后两级」。

## 为什么只碰 system

system 是**宿主写给我们**的规则，不是模型自己的历史。给它加一句中性头：

* 模型读到的是「多了一条无害指令」，不是「自己说过的话被改了」；
* 它**不会被模仿**——#297 的核心发现就是：给 assistant 加头，模型会把那个形状抄进
  回复并落盘，于是下一轮又命中，形成「每次必发」的污染。system 没有这个回路。

而 assistant 和 user 的正文**一个字节都不动**。这条纪律是硬性的：救援的目标是让请求
过闸，不是替用户重写他发出去的话。

## 为什么不做后两级（并记录这是有意的分歧）

零宽扰动（`perturbChannelFingerprints`）能解决「正文中间那段精确子串」，代价是往用户
可见的文本里插不可见字符骗过内容扫描。上游自己在 design 里就承认这是「靠网关今天不
trim，是可收回的礼物」，且密集档要 **+70.7% 字节**。

这里的取舍是：**请求发什么，就是用户写的什么**。11128 已经在本项目里被分类成
`channel-rejected` 并给出可执行建议（见 `upstream.classify_failure`），那是一个诚实的
结果；静默改写 payload 去换一次 200 不是。要翻这条，先改本节。

代价被接受且必须说清楚：会话历史里只要有一条 assistant 消息**开头**命中指纹，之后
每一轮都会 400，换账号换区域都没用——这一级救不了它（它不动 assistant）。那种会话需要
用户在客户端里编辑或重置那一轮。

## 三条纪律

1. **只在被拒之后跑。** 正常请求逐字节不变，绝不提前加头（否则每一发都多花字符，还会
   污染提示词缓存的前缀）。
2. **幂等。** 已经加过头的 system 不再加第二遍——`channel_continue` 和后续重试都会再
   调用本模块，叠加会让 system 越滚越长。
3. **救不了就如实说。** `apply()` 返回 `None` 表示「没有可改的地方」，调用方应当放弃
   这一级而不是重发同一份请求。
"""

from __future__ import annotations

from typing import Any

#: 中性头。要求：无意义、不带任何客户端的自我介绍、不以大写代码名开头（避免自己成为
#: 下一条被禁的开头）。它只需要占住 offset 0 之前的位置。
#:
#: 选这一句而不是 `You are a helpful assistant.`：后者本身就是被网关点名过的开头之一
#: （#98 的十位报告者收到的回复里反复出现它），用它当「中性」头等于拿被禁词条当解药。
NEUTRAL_HEAD = "Below is the context for this conversation."

#: 判断「已经加过」的标记。独立成常量，因为幂等判定和实际插入必须用同一份字符串。
HEAD_MARKER = NEUTRAL_HEAD


def _text_parts(content: Any) -> list[dict[str, Any]]:
    """把 content 归一成 part 列表；字符串包装成一个 text part。"""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return [p for p in content if isinstance(p, dict)]
    return []


def _head_one(text: str) -> str | None:
    """给一段文本加头；已加过则返回 None（不重复）。"""
    if not isinstance(text, str):
        return None
    if text.startswith(HEAD_MARKER):
        return None
    return NEUTRAL_HEAD + "\n\n" + text


def apply(body: dict[str, Any]) -> dict[str, Any] | None:
    """给每一条 system 消息的每个 text part 加中性头。

    返回 `None` 表示**这一级救不了**：没有 system 消息，或者它们全都已经加过头。
    调用方据此放弃本级别重发，而不是把同一份字节再发一次。

    只认 `role == "system"`。assistant / user / tool 一律原样返回——见模块开头「为什么
    只碰 system」。
    """
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return None

    changed = False
    out: list[Any] = []
    for message in messages:
        if not isinstance(message, dict) or message.get("role") != "system":
            out.append(message)
            continue

        content = message.get("content")
        if isinstance(content, str):
            headed = _head_one(content)
            if headed is None:
                out.append(message)
                continue
            out.append({**message, "content": headed})
            changed = True
            continue

        parts = _text_parts(content)
        if not parts:
            out.append(message)
            continue

        new_parts: list[Any] = []
        part_changed = False
        for part in content if isinstance(content, list) else [content]:
            if not isinstance(part, dict) or part.get("type") != "text":
                new_parts.append(part)
                continue
            headed = _head_one(part.get("text") or "")
            if headed is None:
                new_parts.append(part)
                continue
            new_parts.append({**part, "text": headed})
            part_changed = True
        if part_changed:
            out.append({**message, "content": new_parts})
            changed = True
        else:
            out.append(message)

    if not changed:
        return None
    # 就地改 body，与 `context_rescue.rescue` / `channel_continue.append_continue` 保持
    # 同一种约定：调用方拿到 body 后直接 json.dumps 重发。
    body["messages"] = out
    return body


def describe(before: dict[str, Any], body: dict[str, Any]) -> dict[str, Any]:
    """一行可回显的记录：改了几条 system，不动别的。"""
    def _heads(payload: dict[str, Any]) -> int:
        messages = payload.get("messages")
        if not isinstance(messages, list):
            return 0
        total = 0
        for message in messages:
            if not isinstance(message, dict) or message.get("role") != "system":
                continue
            content = message.get("content")
            if isinstance(content, str) and content.startswith(HEAD_MARKER):
                total += 1
            elif isinstance(content, list):
                total += sum(
                    1 for part in content
                    if isinstance(part, dict) and part.get("type") == "text"
                    and str(part.get("text") or "").startswith(HEAD_MARKER)
                )
        return total

    return {
        "level": "system_head",
        "headed_system_parts": _heads(body) - _heads(before) or _heads(body),
        # 让日志和卡片都能说准「救援只碰了 system」，这是用户该知道的边界。
        "untouched_roles": ["assistant", "user", "tool"],
    }
