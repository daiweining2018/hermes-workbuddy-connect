"""What this request actually sends, in characters per part.

When a bill looks wrong, "it cost more" is not an answer and neither is "the
context was big". The question is always which part grew: the system prompt, the
tool schemas, the tool results, or the conversation. This module answers that
from the body we are about to forward, and compares it with the previous request
of the same conversation so a jump is visible instead of remembered.

Nothing here reads or returns message text — only counts, roles and sizes. A
report that can be pasted into a bug report must not carry the conversation.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

# Roles whose text is usually a tool result. Counted apart because that is the
# part that grows without anyone noticing: one `ls` of a big directory can
# outweigh a week of conversation.
_TOOL_ROLES = {"tool", "function"}


def root() -> Path:
    return Path.home() / ".workbuddy2api"


def state_path() -> Path:
    return root() / "body-sizes.json"


def _chars(value: Any) -> int:
    """Length of a message's content, whatever shape it arrived in."""
    if isinstance(value, str):
        return len(value)
    if isinstance(value, list):
        total = 0
        for part in value:
            if isinstance(part, str):
                total += len(part)
            elif isinstance(part, dict):
                text = part.get("text")
                total += len(text) if isinstance(text, str) else 0
        return total
    if value is None:
        return 0
    return len(str(value))


def composition(body: dict[str, Any]) -> dict[str, Any]:
    """Character counts per part of `body`, plus the largest messages.

    `bytes` is the encoded size of the whole body — the number the upstream's
    "request body too big" refusal is actually about. The rest explains it.
    """
    raw_messages = body.get("messages")
    messages: list[Any] = raw_messages if isinstance(raw_messages, list) else []
    by_role: dict[str, int] = {}
    total_chars = 0
    largest: list[dict[str, Any]] = []

    for index, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "unknown")
        size = _chars(message.get("content"))
        by_role[role] = by_role.get(role, 0) + size
        total_chars += size
        largest.append({"index": index, "role": role, "chars": size})

    raw_tools = body.get("tools")
    tools: list[Any] = raw_tools if isinstance(raw_tools, list) else []
    tool_chars = len(json.dumps(tools, ensure_ascii=False)) if tools else 0

    largest.sort(key=lambda row: row["chars"], reverse=True)

    try:
        encoded = len(json.dumps(body, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        encoded = 0

    return {
        "bytes": encoded,
        "messages": len(messages),
        "chars": total_chars,
        "by_role": by_role,
        "tool_results_chars": sum(
            size for role, size in by_role.items() if role in _TOOL_ROLES
        ),
        "tools": len(tools),
        "tool_schema_chars": tool_chars,
        "largest": largest[:3],
    }


def compact(comp: dict[str, Any]) -> dict[str, Any]:
    """The four numbers worth putting in a log line."""
    return {
        "bytes": comp.get("bytes", 0),
        "msgs": comp.get("messages", 0),
        "chars": comp.get("chars", 0),
        "tools": comp.get("tools", 0),
        "tool_chars": comp.get("tool_schema_chars", 0),
    }


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def growth(comp: dict[str, Any], key: str, *, path: Path | None = None) -> dict[str, Any]:
    """Compare this request with the previous one of the same conversation.

    Returns ``{"delta": n, "previous": n}``; `delta` is positive when the body
    grew. Written for the case where the same turn is sent again and again: the
    per-request size looks normal, the sum does not.
    """
    path = path or state_path()
    store = _load(path)
    previous = store.get(key) if isinstance(store.get(key), dict) else None
    delta = None
    if previous and isinstance(previous.get("bytes"), int):
        delta = comp.get("bytes", 0) - previous["bytes"]

    store[key] = {"bytes": comp.get("bytes", 0), "at": int(time.time())}
    # Keep the store small: this is a diagnostic, not history.
    if len(store) > 200:
        keep = sorted(store.items(), key=lambda kv: kv[1].get("at", 0), reverse=True)[:200]
        store = dict(keep)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        import state_files
        state_files.write_json(path, store, indent=2)
    except OSError:
        pass

    return {"delta": delta, "previous": (previous or {}).get("bytes")}


def describe(comp: dict[str, Any]) -> str:
    """One human line, for a CLI or an error message."""
    parts = [f"{comp.get('bytes', 0):,} 字节"]
    parts.append(f"{comp.get('messages', 0)} 条消息 / {comp.get('chars', 0):,} 字符")
    if comp.get("tool_results_chars"):
        parts.append(f"其中工具结果 {comp['tool_results_chars']:,} 字符")
    if comp.get("tools"):
        parts.append(f"{comp['tools']} 个工具 schema / {comp.get('tool_schema_chars', 0):,} 字符")
    return "，".join(parts)
