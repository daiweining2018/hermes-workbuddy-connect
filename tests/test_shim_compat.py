"""Offline tests for the three compatibility rewrites in shim.py.

Covers: the stable conversation key (5.24.15), tool-schema surrogate patterns
(5.24.14) and the readable long-session 422 (5.24.16, recognition only).

No upstream request is made: `urllib.request.urlopen` is replaced by a fake that
records the headers the shim built. Run with ``python tests/test_shim_compat.py``.
"""

from __future__ import annotations

import copy
import io
import json
import os
import pytest
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import shim  # noqa: E402
# The sandbox path is applied by `_sandbox_env` below rather than here. Setting it at
# import time outlives this module: pytest collects every file into one process, so the
# first module collected decided where every later test resolved its state — that is how
# `test_card_contract` (which reads the real store on purpose) failed only in a full run.
_SANDBOX = str(ROOT / ".test-state")


@pytest.fixture(autouse=True)
def _sandbox_env(monkeypatch):
    """Point this file's state reads at `.test-state` for the duration of each test.

    Both names, one directory: 15 modules resolve the state root from
    WORKBUDDY_STATE_DIR while `local_store.data_dir` read WORKBUDDY_HOME, so setting
    just one left `pool`/`credentials` pointing at the real account store.
    """
    monkeypatch.setenv("WORKBUDDY_HOME", _SANDBOX)
    monkeypatch.setenv("WORKBUDDY_STATE_DIR", _SANDBOX)


SYSTEM = "You are Hermes, a careful assistant."
MODEL = "deepseek-v4-flash"

# A pattern that mentions the UTF-16 surrogate range as escapes — the shape the
# upstream answers with 400 / 11129.
BAD_PATTERN = "^[\\uD800-\\uDFFF]+$"


def chat_body(user: str = "第一轮问题", *, model: str = MODEL,
              system: str | None = SYSTEM) -> dict:
    messages = []
    if system is not None:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": user})
    return {"model": model, "messages": messages}


def tool_body(parameters: dict, *, key: str = "parameters") -> dict:
    body = chat_body()
    body["tools"] = [{"type": "function",
                      "function": {"name": "lookup", "description": "d", key: parameters}}]
    return body


# ------------------------------------------------------- conversation_key


def test_conversation_key_is_stable_for_the_same_prefix():
    first = shim.conversation_key(chat_body())
    second = shim.conversation_key(chat_body())
    assert first is not None
    assert first == second
    assert len(first) == 32
    assert all(char in "0123456789abcdef" for char in first)


def test_conversation_key_changes_with_the_first_user_message():
    a = shim.conversation_key(chat_body("同一个开场"))
    b = shim.conversation_key(chat_body("另一个开场"))
    assert a != b
    # Same conversation, later turn: the prefix is unchanged, so the key is too.
    longer = chat_body("同一个开场")
    longer["messages"].append({"role": "assistant", "content": "回答"})
    longer["messages"].append({"role": "user", "content": "追问"})
    assert shim.conversation_key(longer) == a


def test_conversation_key_changes_with_model_and_system():
    base = shim.conversation_key(chat_body())
    assert shim.conversation_key(chat_body(model="glm-5.1")) != base
    assert shim.conversation_key(chat_body(system="另一个系统提示")) != base


def test_conversation_key_without_system_stays_absent_not_invented():
    """A missing part means None — an empty string must never be hashed instead."""
    body = chat_body(system=None)
    assert shim.conversation_key(body) is None
    assert shim.conversation_key(body) is None  # deterministic, not random


def test_conversation_key_ignores_injected_user_blocks():
    """The host's tail blocks change every turn; they must not move the key."""
    injected = {"role": "user", "content": "真实问题\n<system-reminder>当前时间 12:01</system-reminder>"}
    plain = {"role": "user", "content": "真实问题"}
    a = {"model": MODEL, "messages": [{"role": "system", "content": SYSTEM}, injected]}
    b = {"model": MODEL, "messages": [{"role": "system", "content": SYSTEM}, plain]}
    assert shim.conversation_key(a) is not None
    assert shim.conversation_key(a) == shim.conversation_key(b)


def test_conversation_key_on_empty_or_broken_body_is_none():
    assert shim.conversation_key({}) is None
    assert shim.conversation_key(None) is None
    assert shim.conversation_key({"model": MODEL}) is None
    assert shim.conversation_key({"model": "", "messages": []}) is None
    assert shim.conversation_key({"model": MODEL, "messages": [{"role": "user", "content": "x"}]}) is None


# --------------------------------------------------- outbound headers


class _FakeResponse:
    headers = {"content-type": "text/event-stream"}

    def read(self, size: int = -1) -> bytes:
        return b""

    def close(self) -> None:
        return None


def _send_once(body: dict, config: dict) -> tuple[dict[str, str], dict]:
    """Drive the real `_forward` with the socket and the network faked out."""
    import urllib.request

    import device
    import upstream

    seen: dict[str, dict] = {}

    def fake_urlopen(request, timeout=None):
        seen["headers"] = {key.lower(): value for key, value in request.header_items()}
        return _FakeResponse()

    handler = object.__new__(shim.ShimHandler)
    setattr(handler, "headers", {})  # a plain dict is enough: only .get is used
    handler.wfile = io.BytesIO()
    handler.close_connection = False
    handler.send_response = lambda *a, **k: None
    handler.send_header = lambda *a, **k: None
    handler.end_headers = lambda *a, **k: None
    handler._json = lambda status, payload: None

    saved = (urllib.request.urlopen, upstream.credential_for_region,
             upstream.active_credential, device.identity_for)
    urllib.request.urlopen = fake_urlopen
    upstream.credential_for_region = lambda region: {"token": "t", "domain": "domestic",
                                                     "uid": "u1"}
    upstream.active_credential = lambda: None
    device.identity_for = lambda credential, config=None: {"headers": {}, "tier": "none"}
    try:
        prepared, report = shim.prepare_chat_body(body, config=config)
        prepared.setdefault("stream", True)
        handler._forward(prepared, report, config)
    finally:
        (urllib.request.urlopen, upstream.credential_for_region,
         upstream.active_credential, device.identity_for) = saved
    return seen["headers"], report


def _config(stable: bool) -> dict:
    return {"channel_rewrite": True, "stable_conversation_id": stable,
            "session_title": {"enabled": False, "model": "wb-lite"}}


THREE_IDS = ("x-conversation-request-id", "x-conversation-message-id", "x-root-request-id")


def test_stable_mode_repeats_only_the_conversation_id():
    first_headers, first_report = _send_once(chat_body("同一段对话"), _config(True))
    second_headers, second_report = _send_once(chat_body("同一段对话"), _config(True))

    assert first_report["conversation_key"] == "stable"
    assert second_report["conversation_key"] == "stable"
    assert first_headers["x-conversation-id"] == second_headers["x-conversation-id"]
    assert len(first_headers["x-conversation-id"]) == 32
    for key in THREE_IDS:
        assert first_headers[key] != second_headers[key], key


def test_stable_mode_switches_key_when_the_prefix_changes():
    first, _ = _send_once(chat_body("开场 A"), _config(True))
    second, _ = _send_once(chat_body("开场 B"), _config(True))
    assert first["x-conversation-id"] != second["x-conversation-id"]


def test_switch_off_restores_the_old_per_request_shape():
    first, first_report = _send_once(chat_body("同一段对话"), _config(False))
    second, second_report = _send_once(chat_body("同一段对话"), _config(False))

    assert first_report["conversation_key"] == "per-request"
    assert second_report["conversation_key"] == "per-request"
    for key in ("x-conversation-id",) + THREE_IDS:
        assert first[key] != second[key], key
        assert len(first[key]) == 36  # uuid4, not a 32-char hash


def test_missing_prefix_sends_a_per_request_id_and_reports_absent():
    body = chat_body(system=None)
    first, report = _send_once(body, _config(True))
    second, _ = _send_once(body, _config(True))
    assert report["conversation_key"] == "absent"
    assert first["x-conversation-id"] != second["x-conversation-id"]


def test_default_setting_is_on():
    assert shim.DEFAULT_SETTINGS["stable_conversation_id"] is True


# ----------------------------------------------- surrogate patterns (11129)


def _schema_with(pattern: str | None) -> dict:
    leaf = {"type": "string"}
    if pattern is not None:
        leaf["pattern"] = pattern
    return {"type": "object", "properties": {"name": leaf}, "required": ["name"]}


def test_surrogate_pattern_is_dropped():
    body = tool_body(_schema_with(BAD_PATTERN))
    assert shim.strip_surrogate_patterns(body) == 1
    leaf = body["tools"][0]["function"]["parameters"]["properties"]["name"]
    assert "pattern" not in leaf
    assert leaf["type"] == "string"  # the rest of the schema survives


def test_surrogate_pattern_is_dropped_case_insensitively_and_per_range_end():
    for pattern in ("^[\\ud800-\\udfff]+$", "^\\uDFFF$", "^\\uDbFf$"):
        body = tool_body(_schema_with(pattern))
        assert shim.strip_surrogate_patterns(body) == 1, pattern


def test_neighbouring_non_surrogate_escapes_are_kept():
    for pattern in ("^[\\uD7FF]+$", "^[\\uE000]+$", "^[\\u00e9]+$"):
        body = tool_body(_schema_with(pattern))
        assert shim.strip_surrogate_patterns(body) == 0, pattern
        assert body["tools"][0]["function"]["parameters"]["properties"]["name"]["pattern"] == pattern


def test_same_literal_outside_pattern_is_untouched():
    """Only `pattern` is refused upstream; description/enum/const/default/format stay."""
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "pattern": BAD_PATTERN,
                     "description": f"matches {BAD_PATTERN}",
                     "enum": [BAD_PATTERN, "x"],
                     "const": BAD_PATTERN,
                     "default": BAD_PATTERN,
                     "format": BAD_PATTERN},
        },
    }
    body = tool_body(parameters)
    assert shim.strip_surrogate_patterns(body) == 1
    leaf = body["tools"][0]["function"]["parameters"]["properties"]["name"]
    assert "pattern" not in leaf
    assert leaf["description"] == f"matches {BAD_PATTERN}"
    assert leaf["enum"] == [BAD_PATTERN, "x"]
    assert leaf["const"] == BAD_PATTERN
    assert leaf["default"] == BAD_PATTERN
    assert leaf["format"] == BAD_PATTERN


def test_clean_schema_is_byte_identical():
    body = tool_body(_schema_with("^[a-z0-9_-]{1,64}$"))
    body["tools"].append({"type": "function", "function": {
        "name": "other", "parameters": {"type": "object", "properties": {}}}})
    before = json.dumps(body, ensure_ascii=False).encode("utf-8")
    assert shim.strip_surrogate_patterns(body) == 0
    after = json.dumps(body, ensure_ascii=False).encode("utf-8")
    assert before == after


def test_nested_patterns_are_found_at_depth():
    parameters = {
        "type": "object",
        "properties": {
            "outer": {
                "type": "object",
                "properties": {
                    "inner": {"type": "object",
                              "properties": {"deep": {"type": "string", "pattern": BAD_PATTERN}}},
                },
            },
        },
        "items": [{"type": "object", "properties": {"x": {"pattern": BAD_PATTERN}}}],
    }
    body = tool_body(parameters)
    assert shim.strip_surrogate_patterns(body) == 2
    serialized = json.dumps(body)
    assert "\\uD800" not in serialized


def test_input_schema_synonym_is_covered():
    body = chat_body()
    body["tools"] = [{"type": "custom", "custom": {"name": "run", "input_schema": {
        "type": "object", "properties": {"x": {"type": "string", "pattern": BAD_PATTERN}}}}}]
    assert shim.strip_surrogate_patterns(body) == 1


def test_prepare_reports_and_leaves_the_caller_payload_alone():
    body = tool_body(_schema_with(BAD_PATTERN))
    original = copy.deepcopy(body)
    prepared, report = shim.prepare_chat_body(body, config=_config(True))
    assert report["surrogate_patterns_removed"] == 1
    assert body == original, "the caller's payload must not be mutated"
    leaf = prepared["tools"][0]["function"]["parameters"]["properties"]["name"]
    assert "pattern" not in leaf


def test_prepare_reports_zero_without_tools():
    _, report = shim.prepare_chat_body(chat_body(), config=_config(True))
    assert report["surrogate_patterns_removed"] == 0


# --------------------------------------------------- long session (422)


def test_three_real_phrasings_are_recognised():
    cases = [
        (422, {"msg": "request body exceeds the byte ceiling"}),
        (422, {"msg": "payload over byte limit: 4.2MB"}),
        (422, {"msg": "silent-direct request refused"}),
        (422, {"msg": "messages too long"}),
        (422, {"msg": "request exceeded allowed size"}),
    ]
    for status, payload in cases:
        detail = shim.describe_failure(status, json.dumps(payload).encode("utf-8"))
        assert detail["long_session"] is True, payload
        assert "会话太长" in detail["friendly"], payload
        assert "压缩/新建会话" in detail["friendly"], payload
        # The advice must not claim we fixed it by folding and resending.
        assert "不会自动折叠" in detail["friendly"], payload


def test_rate_limit_and_ordinary_400_are_not_mistaken_for_it():
    cases = [
        (429, {"code": 6021, "msg": "queue is full", "size": 40}),
        (429, {"code": 11128, "msg": "channel reject"}),
        (400, {"code": 11129, "msg": "invalid tool schema: pattern"}),
        (400, {"msg": "model not found"}),
        (422, {"msg": "invalid field: temperature"}),
    ]
    for status, payload in cases:
        detail = shim.describe_failure(status, json.dumps(payload).encode("utf-8"))
        assert detail["long_session"] is False, payload
        assert detail["friendly"] != shim.LONG_SESSION_ADVICE, payload


def test_queue_code_still_wins_over_the_generic_advice():
    detail = shim.describe_failure(429, json.dumps({"code": 6021, "size": 40}).encode("utf-8"))
    assert "队列已满" in detail["friendly"]


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as exc:
                failures += 1
                print(f"FAIL {name}: {exc}")
    print("---", "ok" if not failures else f"{failures} failure(s)")
    sys.exit(1 if failures else 0)
