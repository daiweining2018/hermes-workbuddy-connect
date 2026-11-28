"""Historical reasoning must not be replayed.

A thinking block from a DIFFERENT provider carries no signature, so the request builder cannot
emit it as reasoning — it only emits `reasoning_content` when a signature exists. The block's sole
possible contribution to the wire is the prose some layers manufacture from it, and upstream's
gateway scans every assistant message for that prose and refuses the turn with 11128.

Upstream measured the scene: 14,410 / 4,225 / 5,138 characters of manufactured text, and every
rescue rung failed because the bytes never changed. Dropping is a correctness repair, not a
preference.

The guard against over-reach is the important half: user content that mentions "thinking" is
content, and a message with no reasoning is left untouched.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402
import shim  # noqa: E402


PASSED: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise AssertionError(f"{name}: {detail}")
    PASSED.append(name)


def test_a_thinking_block_is_removed() -> None:
    body = {"messages": [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "secret reasoning"},
            {"type": "text", "text": "the answer"},
        ]},
    ]}
    changed = shim.strip_historical_thinking(body)
    check("one message changed", changed == 1, str(changed))
    content = body["messages"][1]["content"]
    check("the thinking block is gone",
          all(block.get("type") != "thinking" for block in content), str(content))
    check("the answer remains", any(block.get("text") == "the answer" for block in content),
          str(content))


def test_a_reasoning_block_is_removed() -> None:
    body = {"messages": [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": [{"type": "reasoning", "text": "x"}]},
    ]}
    shim.strip_historical_thinking(body)
    check("reasoning type is gone", body["messages"][1]["content"] == [],
          str(body["messages"][1]["content"]))


def test_a_reasoning_content_key_is_removed() -> None:
    body = {"messages": [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "reasoning_content": "thought", "content": "answer"},
    ]}
    changed = shim.strip_historical_thinking(body)
    check("one message changed", changed == 1, str(changed))
    check("the key is gone", "reasoning_content" not in body["messages"][1],
          str(body["messages"][1]))
    check("the content survives", body["messages"][1]["content"] == "answer",
          str(body["messages"][1]["content"]))


def test_a_user_message_is_never_touched() -> None:
    """Words are content; only an assistant turn's reasoning is history to drop."""
    body = {"messages": [
        {"role": "user", "content": "I was thinking about thinking"},
        {"role": "assistant", "content": "reply"},
    ]}
    changed = shim.strip_historical_thinking(body)
    check("nothing changed", changed == 0, str(changed))
    check("the user text survives",
          body["messages"][0]["content"] == "I was thinking about thinking",
          str(body["messages"][0]["content"]))


def test_a_clean_transcript_is_unchanged() -> None:
    body = {"messages": [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "again"},
    ]}
    check("nothing to strip", shim.strip_historical_thinking(body) == 0)
    check("content intact", body["messages"][1]["content"] == "hello")


def test_a_single_message_is_left_alone() -> None:
    body = {"messages": [{"role": "assistant", "reasoning_content": "x", "content": "y"}]}
    check("a lone turn is not stripped", shim.strip_historical_thinking(body) == 0,
          str(body["messages"]))
    check("it kept its reasoning", "reasoning_content" in body["messages"][0])


def test_malformed_input_does_not_raise() -> None:
    for body in ({}, {"messages": None}, {"messages": "not a list"}, {"messages": [None, 1]}):
        try:
            shim.strip_historical_thinking(body)
        except Exception as exc:  # noqa: BLE001
            raise AssertionError(f"raised for {body!r}: {exc}") from exc
    check("junk is tolerated", True)


def test_the_request_path_applies_it() -> None:
    """Guards the wiring: a stripper nobody calls changes nothing."""
    body = {"model": "m", "messages": [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "x"}]},
    ]}
    out, report = shim.prepare_chat_body(body, config={})
    check("the report records it", report.get("thinking_stripped") == 1,
          str(report.get("thinking_stripped")))
    check("the block is gone from the outgoing body",
          all(block.get("type") != "thinking"
              for message in out["messages"] if isinstance(message.get("content"), list)
              for block in message["content"]),
          str(out["messages"]))


def main() -> int:
    tests = [value for name, value in sorted(globals().items())
             if name.startswith("test_") and callable(value)]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(PASSED)} assertions, {len(tests)} tests)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
