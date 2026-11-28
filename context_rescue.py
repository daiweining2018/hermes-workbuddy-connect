"""上下文溢出救援（对应上游 `context-rescue.ts`，机制不同）。

## 上游怎么做，我们为什么不能照搬

上游靠**宿主自己的压缩服务**：它只观察"provider 已确认的溢出"，然后用
`compaction/start … compaction/end` 事务、按"每块装得下"的范围折叠历史，
折叠完把剩下的事交回宿主。Hermes 不向插件开放压缩服务，所以这条路径不存在。

## 我们怎么做（等价目标，不同手段）

上游的目标是"别让一次溢出把会话卡死"，我们的手段是：**在 shim 里识别溢出，
丢掉最旧的一批消息，重试一次**，并把这件事明确标出来。三条纪律：

1. **只在 provider 确认溢出时动手**，不按体积估算——估算会把还能跑的会话也砍掉。
2. **一次请求只救一次**：救完还是溢出就把上游的原话交出去，绝不循环。
3. **必须标出来**：`report["rescue"]` 记录丢了多少条、剩下多少，客户端能看见自己
   少了上下文。悄悄截断比报错更糟。

## 什么不丢

system 消息和**最后一条** user 消息永不丢——前者是规则，后者是这次要回答的问题。
"""

from __future__ import annotations

import re
import threading
import time

from typing import Any

#: 上游/网关在"上下文太长"时的措辞。宁可多认几个，也别漏掉真溢出。
OVERFLOW_MARKERS = (
    "context length", "context_length_exceeded", "maximum context",
    "too many tokens", "prompt is too long", "input is too long",
    "exceeds the context window", "context window",
    "上下文", "超出模型上限", "超过了模型上限", "输入过长",
)

#: The upstream's own business code for "the request exceeded the model's context
#: window" (upstream `CONTEXT_TOO_LONG_CODE`). Shape B of that refusal is a
#: localized sentence carrying no numbers, so the code is the only reliable handle.
#: `(?!\d)` matters: a naive substring test also matches `111150` and would send the
#: host into a compaction pass that cannot help.
CONTEXT_TOO_LONG_CODE = re.compile(r'"code"\s*:\s*11115(?!\d)|code\s+11115(?!\d)')

#: 一次救援最多丢多少条（防止把会话砍空）。
MAX_DROP = 40

#: Markers that mean the PAYLOAD is too large, as opposed to the token window. Split out
#: because the two want different fold targets: bytes shrink by dropping bulk, tokens shrink by
#: dropping turns. A refusal that names neither stays on the window ratio, which is the more
#: conservative of the two (it keeps more context).
BYTE_MARKERS = (
    "body too large", "byte ceiling", "byte limit", "payload too large",
    "request entity too large", "request body",
)


def refusal_kind(message: str) -> str:
    """ytes or window, from the refusal text alone.

    Defaults to window: keeping 60% is the safer guess when the cause is unclear, because
    over-dropping loses context that was fine while under-dropping merely retries once.
    """
    text = (message or "").lower()
    for marker in BYTE_MARKERS:
        if marker in text:
            return "bytes"
    return "window"


def keep_ratio_for(message: str) -> float:
    """The fold target that matches this refusal."""
    return KEEP_RATIO_BYTES if refusal_kind(message) == "bytes" else KEEP_RATIO_WINDOW



#: How much of the conversation to KEEP, by the kind of refusal.
#:
#: A byte ceiling is a payload problem: keep 10% of the droppable messages, which puts the body
#: well under the ceiling. A window overflow is a token problem: keep 60%, leaving room for the
#: answer and the next turn. Using one number for both either over-drops (losing context that was
#: fine) or under-drops (retrying into the same refusal).
KEEP_RATIO_BYTES = 0.10
KEEP_RATIO_WINDOW = 0.60




#: Conversations with a rescue in flight. A plain set under a lock: the critical section is
#: two set operations, and the guard must not hold anything while the rescue runs.
_in_flight: set[str] = set()
_in_flight_lock = threading.Lock()

#: How long a claim survives if its owner never releases it (a crashed request). Without an
#: expiry one wedged request would block every later rescue of that conversation forever.
_CLAIM_TTL_SECONDS = 120.0
_claims: dict[str, float] = {}


def claim(conversation_key: str | None) -> bool:
    """Mark this conversation as being rescued; False when one already is.

    Returns True for an empty key: a request with no conversation identity cannot be
    deduplicated, and refusing to rescue it would turn "unknown conversation" into "no
    rescue at all".
    """
    key = str(conversation_key or "").strip()
    if not key:
        return True
    now = time.monotonic()
    with _in_flight_lock:
        held_at = _claims.get(key)
        if held_at is not None and now - held_at < _CLAIM_TTL_SECONDS:
            return False
        _claims[key] = now
        _in_flight.add(key)
        return True


def release(conversation_key: str | None) -> None:
    """Give the claim back. Safe to call when it was never taken."""
    key = str(conversation_key or "").strip()
    if not key:
        return
    with _in_flight_lock:
        _claims.pop(key, None)
        _in_flight.discard(key)


def in_flight() -> set[str]:
    """The conversations currently being rescued. For diagnostics and tests."""
    with _in_flight_lock:
        return set(_in_flight)


def looks_like_overflow(status: int | None, message: str) -> bool:
    """是不是"上下文放不下"。只看措辞与业务码，不看状态码：上游用 400/413/500 都出现过。

    The bare markers this used to carry (`max_tokens`, `exceed`, `too long`) matched
    refusals that have nothing to do with the window — `invalid max_tokens value` and
    `usage exceeds the frequency limit` both came back True, so a rate limit would
    trigger a compaction pass that could not help. Meanwhile the real localized
    `11115` sentence matched nothing. The business code is now the primary handle,
    exactly as upstream does it, and the wording list is the specific phrases only.
    """
    text = (message or "").strip()
    if not text:
        return False
    if CONTEXT_TOO_LONG_CODE.search(text):
        return True
    lowered = text.lower()
    return any(marker.lower() in lowered for marker in OVERFLOW_MARKERS)


def plan(messages: list[Any], *, drop: int | None = None,
         target_ratio: float | None = None) -> dict[str, Any] | None:
    """算出"丢掉最旧几条"之后的 messages；没有可丢的就返回 None。

    system 与最后一条 user 保留，其余按时间从旧到新丢。
    """
    if not isinstance(messages, list) or len(messages) <= 2:
        return None
    system_indexes = {i for i, m in enumerate(messages)
                      if isinstance(m, dict) and m.get("role") == "system"}
    last_user = None
    for i in range(len(messages) - 1, -1, -1):
        if isinstance(messages[i], dict) and messages[i].get("role") == "user":
            last_user = i
            break
    if last_user is None:
        return None

    keep_guard = system_indexes | {last_user}
    droppable = [i for i in range(len(messages)) if i not in keep_guard]
    if not droppable:
        return None
    if drop is not None:
        wanted = drop
    elif target_ratio is not None:
        # Fold to the ratio the refusal implies. A byte ceiling wants the payload under the
        # ceiling, so the upstream targets ~90% of the current size; a window overflow wants
        # room for the answer and the next turn, so it targets 60%. Clamped to at least one
        # message, because a ratio that rounds to zero would rescue nothing and the retry would
        # fail again for the same reason.
        wanted = max(1, int(round(len(droppable) * (1.0 - max(0.0, min(1.0, target_ratio))))))
    else:
        wanted = MAX_DROP
    count = min(wanted, len(droppable))
    # 从最旧的开始丢，但至少留下一条可丢的边界之外的内容给模型参考
    drop_indexes = set(droppable[:count])
    kept = [m for i, m in enumerate(messages) if i not in drop_indexes]
    if len(kept) == len(messages):
        return None
    return {
        "messages": kept,
        "dropped": len(drop_indexes),
        "kept": len(kept),
        "dropped_roles": [str(messages[i].get("role")) for i in sorted(drop_indexes)
                          if isinstance(messages[i], dict)],
    }


def rescue(body: dict[str, Any], *, drop: int | None = None,
           target_ratio: float | None = None) -> dict[str, Any] | None:
    """就地把 body 的 messages 截短；返回救援摘要（给 report / 事件用）。"""
    if not isinstance(body, dict):
        return None
    planned = plan(body.get("messages") or [], drop=drop, target_ratio=target_ratio)
    if planned is None:
        return None
    body["messages"] = planned["messages"]
    return {"dropped": planned["dropped"], "kept": planned["kept"],
            "dropped_roles": planned["dropped_roles"]}


def describe(rescue: dict[str, Any]) -> str:
    """一句话，放进错误信息或事件里。"""
    return (f"上下文超限：已丢弃最旧 {rescue.get('dropped')} 条消息并重试一次"
            f"（剩余 {rescue.get('kept')} 条）")
