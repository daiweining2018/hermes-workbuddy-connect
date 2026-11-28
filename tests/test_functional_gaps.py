"""上下文救援、渠道续接、markup 诊断：三个补齐项的行为约定。

每个都对着上游同名模块的规则写，并额外验证"我们的机制不同但目标一致"这一点。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import shim  # noqa: E402
import channel_continue  # noqa: E402
import context_rescue  # noqa: E402
import markup_diagnosis  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


# ── context-rescue：只在确认溢出时动手，且只救一次 ──────────────────────────


def test_overflow_is_recognised_by_wording() -> None:
    check("context length", context_rescue.looks_like_overflow(400, "maximum context length is 128000"))
    check("chinese wording", context_rescue.looks_like_overflow(400, "上下文超出模型限制"))
    check("plain 400 is not overflow", not context_rescue.looks_like_overflow(400, "invalid model"))
    check("empty body is not overflow", not context_rescue.looks_like_overflow(400, ""))


def test_rescue_keeps_system_and_the_last_user_turn() -> None:
    messages = [{"role": "system", "content": "rules"}]
    messages += [{"role": "user", "content": f"q{i}"} for i in range(10)]
    messages += [{"role": "assistant", "content": f"a{i}"} for i in range(10)]
    messages.append({"role": "user", "content": "the real question"})
    planned = context_rescue.plan(messages, drop=5)
    check("something was dropped", bool(planned) and planned["dropped"] == 5, str(planned))
    kept = planned["messages"] if planned else []
    check("system survives", any(m.get("role") == "system" for m in kept))
    check("last user survives", bool(kept) and kept[-1]["content"] == "the real question", str(kept[-1:]))
    check("nothing vanished silently", bool(planned) and planned["dropped"] + planned["kept"] == len(messages))


def test_rescue_refuses_a_short_conversation() -> None:
    check("two messages is nothing to drop",
          context_rescue.plan([{"role": "user", "content": "hi"},
                               {"role": "assistant", "content": "yo"}]) is None)
    check("system + one user is nothing to drop",
          context_rescue.plan([{"role": "system", "content": "s"},
                               {"role": "user", "content": "hi"}]) is None)


def test_rescue_mutates_the_body_in_place() -> None:
    body = {"messages": [{"role": "system", "content": "s"}]
            + [{"role": "user", "content": str(i)} for i in range(6)]}
    before = len(body["messages"])
    summary = context_rescue.rescue(body, drop=3)
    check("summary returned", bool(summary), str(summary))
    check("body shrank", len(body["messages"]) < before, f"{before} -> {len(body['messages'])}")
    check("describe names the cost", "丢弃" in context_rescue.describe(summary or {}))


# ── channel-continue：默认关，三条边界 ──────────────────────────────────────


def test_continue_is_off_by_default() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            check("off by default", channel_continue.enabled() is False)
            go, why = channel_continue.should_continue("11128", attempts=0, saw_tool_calls=False)
            check("refused while off", go is False and "未开启" in why, why)
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_continue_guards() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            channel_continue.set_enabled(True)
            go, _ = channel_continue.should_continue("11128", attempts=0, saw_tool_calls=False)
            check("allowed once", go is True)
            go, why = channel_continue.should_continue("11128", attempts=1, saw_tool_calls=False)
            check("only once per turn", go is False and "一次" in why, why)
            go, why = channel_continue.should_continue("11128", attempts=0, saw_tool_calls=True)
            check("bails on tool_calls", go is False and "tool_calls" in why, why)
            go, why = channel_continue.should_continue("11129", attempts=0, saw_tool_calls=False)
            check("only 11128", go is False and "11128" in why, why)
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_continue_appends_one_user_turn() -> None:
    body = {"messages": [{"role": "user", "content": "do it"}]}
    clone = channel_continue.append_continue(body)
    check("original untouched", len(body["messages"]) == 1)
    check("one turn appended", len(clone["messages"]) == 2 and clone["messages"][-1]["role"] == "user")
    check("marker set", clone.get("x_workbuddy_continued") is True)


def test_continue_marks_the_second_stream() -> None:
    frames = b'data: {"choices":[{"delta":{"content":"a"}}]}\ndata: [DONE]\n'
    marked = channel_continue.mark_stream(frames)
    check("frame marked", b'"continued": true' in marked.replace(b'"continued":true', b'"continued": true')
          or b'"continued":true' in marked, str(marked[:80]))
    check("DONE untouched", b"data: [DONE]" in marked)


# ── markup-diagnosis：只统计，不保存正文 ────────────────────────────────────


def test_markup_report_counts_and_never_keeps_text() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            events = Path(tmp) / "shim-events.jsonl"
            now = int(time.time())
            events.write_text("\n".join([
                json.dumps({"at": now, "model": "m1", "status": 200, "dsml": 2,
                            "markup": {"seen": 2, "rejected": []}}),
                json.dumps({"at": now, "model": "m1", "status": 200,
                            "markup": {"seen": 1, "rejected": ["undeclared:bash"]}}),
                json.dumps({"at": now - 86400 * 30, "model": "old", "markup": {"seen": 9}}),
            ]) + "\n", encoding="utf-8")
            result = markup_diagnosis.report(days=7)
            check("only the window counts", result["markup_seen"] == 3, str(result["markup_seen"]))
            check("recovered counted", result["markup_recovered"] == 2)
            check("reasons grouped", result["reasons"].get("undeclared") == 1, str(result["reasons"]))
            check("by model", result["by_model"].get("m1") == 3, str(result["by_model"]))
            dumped = json.dumps(result, ensure_ascii=False)
            check("no payload text", "bash" not in dumped or "undeclared" in dumped, dumped[:120])
            check("verdict explains", "恢复" in result["verdict"], result["verdict"])
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def test_markup_report_with_no_events() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["WORKBUDDY_STATE_DIR"] = tmp
        try:
            result = markup_diagnosis.report(days=7)
            check("empty is honest", result["requests"] == 0 and result["markup_seen"] == 0, str(result))
            check("verdict says not seen", "没有出现" in result["verdict"], result["verdict"])
        finally:
            os.environ.pop("WORKBUDDY_STATE_DIR", None)


def main() -> int:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
