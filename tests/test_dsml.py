"""Offline tests for dsml.py — recovering a tool call the model wrote as text.

The four gates are the point of this file, so every rejection path is tested
for the SAME property: the text comes back unchanged. A gate that "cleans up"
on rejection looks identical to a gate that passed, and the user then loses
content they cannot see missing.

No network. Run with ``python tests/test_dsml.py``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import upstream  # noqa: E402
import dsml  # noqa: E402


CALL = (
    '<tool_calls><invoke name="bash">'
    '<parameter name="cmd">pwd</parameter>'
    "</invoke></tool_calls>"
)
PROSE = "先看一下目录。\n"


def frame(delta: dict, finish: str | None = None) -> bytes:
    doc = {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    return b"data: " + json.dumps(doc, ensure_ascii=False).encode() + b"\n\n"


def sse_roundtrip(chunks: list[str], declared: set[str], *, tool_choice=None) -> list[dict]:
    """Push content chunks through the transformer, return the decoded frames."""
    transformer = dsml.SseTransformer(
        dsml.StreamRecoverer(declared, tool_choice=tool_choice)
    )
    raw = b""
    for text in chunks:
        raw += transformer.push(frame({"content": text}))
    raw += transformer.push(frame({}, "stop"))
    raw += transformer.finish()

    out = []
    for line in raw.split(b"\n"):
        line = line.strip()
        if not line.startswith(b"data:"):
            continue
        payload = line[5:].strip()
        if payload == b"[DONE]":
            out.append({"done": True})
            continue
        out.append(json.loads(payload.decode()))
    return out


def test_gate_1_needs_the_closing_tag() -> None:
    truncated = '<tool_calls><invoke name="bash"><parameter name="cmd">pwd</parameter>'
    text, calls, verdict = dsml.recover_calls(truncated, {"bash"})
    assert calls == [], calls
    assert text == truncated, "gate 1: a truncated turn is text, not a call"
    assert verdict == "unparsable", verdict

    recoverer = dsml.StreamRecoverer({"bash"})
    emitted = ""
    for piece in (truncated[:20], truncated[20:]):
        emitted += recoverer.feed(piece)[0]
    assert recoverer.recovered == 0
    emitted += recoverer.flush()
    assert "invoke name" in emitted, "gate 1: held text must come back on flush"


def test_gate_2_name_must_be_declared() -> None:
    text, calls, verdict = dsml.recover_calls(PROSE + CALL, {"read_file"})
    assert calls == [] and text == PROSE + CALL, "gate 2: undeclared name is not a call"
    assert verdict == "undeclared:bash", verdict


def test_gate_3_no_tools_no_recovery() -> None:
    text, calls, verdict = dsml.recover_calls(PROSE + CALL, set())
    assert calls == [] and text == PROSE + CALL
    assert verdict == "no-declared-tools", verdict

    # and the shim must not even build a transformer for such a request
    names = dsml.declared_names([{"type": "function", "function": {"name": " "}}])
    assert names == set(), names


def test_gate_4_doubt_rolls_back() -> None:
    # The ported parser coerces unparsable parameter values into strings, so it
    # rarely hands us broken JSON — but the gate must hold when it does. Patch
    # the parser rather than hunt for a fixture that defeats its own repair.
    original = dsml.parse_tool_calls
    dsml.parse_tool_calls = lambda text, *a, **k: [{
        "id": "call_x",
        "type": "function",
        "function": {"name": "bash", "arguments": "{not json"},
    }]
    try:
        payload = PROSE + CALL
        text, calls, verdict = dsml.recover_calls(payload, {"bash"})
        assert calls == [], verdict
        assert text == payload, "gate 4: unparsable arguments must return the original text"
        assert verdict == "bad-arguments", verdict
    finally:
        dsml.parse_tool_calls = original

    # a pinned tool_choice that contradicts the markup is also doubt
    text, calls, verdict = dsml.recover_calls(
        CALL, {"bash", "read_file"}, tool_choice={"type": "function", "function": {"name": "read_file"}}
    )
    assert calls == [] and text == CALL
    assert verdict == "tool-choice:bash", verdict


def test_recovery_strips_markup_from_prose() -> None:
    text, calls, verdict = dsml.recover_calls(PROSE + CALL, {"bash"})
    assert verdict == "recovered", verdict
    assert len(calls) == 1, calls
    call = calls[0]
    assert call["type"] == "function"
    assert call["function"]["name"] == "bash"
    assert json.loads(call["function"]["arguments"]) == {"cmd": "pwd"}
    assert call["id"].startswith("call_"), call["id"]
    assert "<tool_calls>" not in text, "recovered markup must not reach the user"


def test_stream_splits_across_deltas() -> None:
    payload = PROSE + CALL
    cuts = [payload[:6], payload[6:40], payload[40:75], payload[75:]]
    frames = sse_roundtrip(cuts, {"bash"})

    texts = [f["choices"][0]["delta"].get("content") or "" for f in frames if "choices" in f]
    joined = "".join(texts)
    assert "<tool_calls>" not in joined, f"markup leaked into the stream: {joined!r}"
    assert "先看一下目录。" in joined, joined

    calls = [
        c
        for f in frames
        if "choices" in f
        for c in (f["choices"][0]["delta"].get("tool_calls") or [])
    ]
    assert len(calls) == 1, calls
    assert calls[0]["function"]["name"] == "bash"
    assert calls[0]["index"] == 0

    finishes = [f["choices"][0].get("finish_reason") for f in frames if "choices" in f]
    assert "tool_calls" in finishes, f"finish_reason must not stay 'stop': {finishes}"


def test_stream_passes_through_when_gate_rejects() -> None:
    payload = PROSE + CALL
    frames = sse_roundtrip([payload[:30], payload[30:]], {"read_file"})
    joined = "".join(
        f["choices"][0]["delta"].get("content") or "" for f in frames if "choices" in f
    )
    assert "invoke name" in joined, f"rejected block must reach the user: {joined!r}"
    assert not any(
        f["choices"][0]["delta"].get("tool_calls") for f in frames if "choices" in f
    )


def test_plain_chat_is_byte_identical() -> None:
    """A turn without markup must come out exactly as it went in."""
    transformer = dsml.SseTransformer(dsml.StreamRecoverer({"bash"}))
    original = frame({"content": "你好"}) + frame({"content": "，世界"}) + frame({}, "stop")
    out = transformer.push(original) + transformer.finish()
    assert out == original, "the transformer re-framed a frame it did not change"


def test_heartbeat_and_done_survive() -> None:
    transformer = dsml.SseTransformer(dsml.StreamRecoverer({"bash"}))
    raw = b": heartbeat\n\n" + frame({"content": "ok"}) + b"data: [DONE]\n\n"
    out = transformer.push(raw) + transformer.finish()
    assert b": heartbeat" in out, out
    assert out.rstrip().endswith(b"data: [DONE]"), out



def test_a_closer_spelled_calls_still_recovers() -> None:
    """Some upstream builds open with `tool_calls` and close with `calls`.

    Comparing RAW tag names meant the close was never found: the markup stayed in the
    reply and the recovered call was dropped, so a tool-using turn looked like the model
    had answered without calling anything. Matching now uses the canonical name.
    """
    text = ('<tool_calls><invoke name="bash">'
            '<parameter name="cmd">pwd</parameter></invoke></calls>')
    recoverer = dsml.StreamRecoverer({"bash"})
    kept, calls = recoverer.feed(text)
    tail = recoverer.flush()
    assert calls, "the call must be recovered even though the closer is spelled calls"
    assert calls[0]["function"]["name"] == "bash", calls
    rest = (kept or "") + (tail or "")
    assert "</calls>" not in rest, f"markup leaked into the reply: {rest[:80]}"
    assert "<tool_calls>" not in rest, f"markup leaked into the reply: {rest[:80]}"


def test_matching_closer_is_not_regressed_by_the_canonical_name() -> None:
    """The ordinary shape must keep working: the fix must not break the common case."""
    text = ('<tool_calls><invoke name="bash">'
            '<parameter name="cmd">pwd</parameter></invoke></tool_calls>')
    recoverer = dsml.StreamRecoverer({"bash"})
    kept, calls = recoverer.feed(text)
    tail = recoverer.flush()
    assert calls and calls[0]["function"]["name"] == "bash", calls
    rest = (kept or "") + (tail or "")
    assert "<tool_calls>" not in rest, rest[:80]

def main() -> None:
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_")]
    for test in tests:
        test()
        print(f"  ok  {test.__name__}")
    print(f"--- ok ({len(tests)} tests)")


if __name__ == "__main__":
    main()
