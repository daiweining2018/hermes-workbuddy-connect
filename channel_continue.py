"""11128 之后自动"继续"一次（对应上游 `channel-continue.ts`）。

## 上游为什么做，以及它的风险

渠道校验（11128）拒掉一次请求后，会话就停在那里，用户要手动发一句"继续"。
上游把它自动化了。但这件事有**三个必须守住的边界**，否则会毁掉会话：

1. **一旦出现 `tool_calls` 分片就放弃**：调用和它的结果会落进两个不同的请求，
   拼出来的会话是坏的。
2. **一轮最多续一次**：连续续会变成死循环，且每一轮都花钱。
3. **必须留标记**（`continued: true`）：这些轮次事后要能被审计出来。

## 我们默认关闭

上游默认开着；我们默认关。理由：续接会把"用户那一轮"变成两轮，而 Hermes 的
会话记录里没有这个注记——出问题时用户看到的是"我明明只问了一次"。
所以开关是显式的（`plugin-settings.json` 的 `channel_continue`），并保留三条边界。

## 续接怎么实现

不往宿主历史里注入（Hermes 没有这个钩子）。做法是在**发给上游的 body 末尾**追加
一条 user 消息「继续」，再把第二段 SSE 拼到第一段后面。这样上游看到的是完整上下文，
客户端看到的是一段连续输出。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

#: 续接时追加的那句话。短、无歧义、不引入新任务。
CONTINUE_PROMPT = "继续"

#: 触发续接的业务码（渠道校验拒绝）。
CONTINUE_CODES = {"11128"}


def settings_path() -> Path:
    root = os.environ.get("WORKBUDDY_STATE_DIR")
    base = Path(root) if root else Path.home() / ".workbuddy2api"
    return base / "plugin-settings.json"


def enabled() -> bool:
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return bool(data.get("channel_continue")) if isinstance(data, dict) else False


def set_enabled(value: bool) -> dict[str, Any]:
    try:
        data = json.loads(settings_path().read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data["channel_continue"] = bool(value)
    try:
        settings_path().parent.mkdir(parents=True, exist_ok=True)
        import state_files as _sf
        _sf.write_json(settings_path(), data, indent=2)
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "channel_continue": bool(value)}


def should_continue(code: str | None, *, attempts: int, saw_tool_calls: bool) -> tuple[bool, str]:
    """是否续接，以及不续的理由（理由要能直接写进日志）。"""
    if not enabled():
        return False, "channel_continue 未开启"
    if str(code or "") not in CONTINUE_CODES:
        return False, f"不是 11128（{code}）"
    if attempts >= 1:
        return False, "这一轮已经续过一次"
    if saw_tool_calls:
        return False, "出现过 tool_calls 分片：续接会拆散调用与结果"
    return True, "ok"


def append_continue(body: dict[str, Any]) -> dict[str, Any]:
    """在请求体末尾追加一条 user「继续」，返回被改动的副本。"""
    clone = dict(body)
    messages = list(clone.get("messages") or [])
    messages.append({"role": "user", "content": CONTINUE_PROMPT})
    clone["messages"] = messages
    # 续接轮的标记：事后可审计（同时避免上游把两轮当成同一次重试）。
    clone["x_workbuddy_continued"] = True
    return clone


def mark_stream(frames: bytes) -> bytes:
    """给续接出来的第二段加上 `continued` 标记，便于事后审计。

    做法是给每个 `data:` 帧的 JSON 顶层补一个字段——不改内容、不改顺序。
    """
    out = []
    for line in frames.splitlines(keepends=True):
        if not line.startswith(b"data: "):
            out.append(line)
            continue
        body = line[6:].strip()
        if not body or body == b"[DONE]":
            out.append(line)
            continue
        try:
            frame = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            out.append(line)
            continue
        if isinstance(frame, dict):
            frame["continued"] = True
            out.append(b"data: " + json.dumps(frame, ensure_ascii=False).encode("utf-8") + b"\n")
            continue
        out.append(line)
    return b"".join(out)
